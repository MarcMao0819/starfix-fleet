import Foundation
import Testing
@testable import FleetCore

private func repoRootForBoardTests() -> URL {
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
}

private func findFreeLoopbackPort() throws -> Int {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else {
        throw POSIXError(.EIO)
    }
    defer { close(fd) }

    var addr = sockaddr_in()
    addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = 0
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")

    let bindRes = withUnsafePointer(to: &addr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
            Darwin.bind(fd, sockPtr, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    guard bindRes == 0 else {
        throw POSIXError(.EADDRINUSE)
    }

    var boundAddr = sockaddr_in()
    var len = socklen_t(MemoryLayout<sockaddr_in>.size)
    let nameRes = withUnsafeMutablePointer(to: &boundAddr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
            getsockname(fd, sockPtr, &len)
        }
    }
    guard nameRes == 0 else {
        throw POSIXError(.EIO)
    }
    return Int(UInt16(bigEndian: boundAddr.sin_port))
}

private func makeEphemeralSession() -> URLSession {
    let cfg = URLSessionConfiguration.ephemeral
    cfg.connectionProxyDictionary = [:]
    cfg.timeoutIntervalForRequest = 2.0
    cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
    return URLSession(configuration: cfg)
}

// Intercept the exact reserved URL without opening a socket on the host's service.
private final class Reserved401: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { request.url?.port == 8765 }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Issue.record("Contacted the reserved 401 service")
        let response = HTTPURLResponse(url: request.url!, statusCode: 401, httpVersion: "HTTP/1.1", headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@Suite("BoardServer 看板服务起停测试")
struct BoardServerTests {
    @Test("清单里的 captain 如果是舰员，仍缺舰长")
    func rejectsTableWithoutCaptain() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRootForBoardTests().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
        ])
        try #"{ "captain": { "role": "crew", "backend": "tmux" } }"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        await #expect(throws: BoardServerError.missingCaptain) {
            _ = try await BoardServer(env).ensureRunning()
        }
    }

    @Test("只有书记也能把看板拉起来")
    func secretaryAloneCanStartBoard() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let port = try findFreeLoopbackPort()
        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRootForBoardTests().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
            "FLEET_BOARD_PORT": String(port),
        ])
        try #"{ "clerk": { "name": "书记", "role": "secretary", "backend": "iterm", "cmd": "claude" } }"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let server = BoardServer(env)
        defer { server.stop() }
        let url = try await server.ensureRunning()
        #expect(url.port == port)
    }

    @Test("端口被非看板服务占用时自动顺延并启动看板")
    func skipsNonBoardServicePort() async throws {
        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("bs-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let fakeScript = """
        import sys
        from http.server import BaseHTTPRequestHandler, HTTPServer
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"error":"x"}'
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        srv = HTTPServer(('127.0.0.1', 0), H)
        print(srv.server_address[1], flush=True)
        srv.serve_forever()
        """

        let fakeProc = Process()
        fakeProc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        fakeProc.arguments = ["-c", fakeScript]
        let outPipe = Pipe()
        fakeProc.standardOutput = outPipe
        fakeProc.standardError = Pipe()
        try fakeProc.run()
        defer {
            if fakeProc.isRunning { fakeProc.terminate() }
            fakeProc.waitUntilExit()
        }

        var lineBytes = Data()
        while let ch = try outPipe.fileHandleForReading.read(upToCount: 1), !ch.isEmpty {
            if ch[0] == 0x0A { break }
            lineBytes.append(ch)
        }
        let portStr = (String(data: lineBytes, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let fakePort = try #require(Int(portStr))
        let stale = #"{"port":PORT,"instance":"stale","pid":1}"#.replacingOccurrences(of: "PORT", with: portStr)
        try stale.write(to: dir.appendingPathComponent(".fleet-board.json"), atomically: true, encoding: .utf8)

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRootForBoardTests().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
            "FLEET_BOARD_PORT": "\(fakePort)",
            "FLEET_BOARD_DEMO": "1",
        ])

        try #"{ "lead": { "role": "captain", "backend": "tmux" } }"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let board = BoardServer(env)
        defer { board.stop() }

        let runningURL = try await board.ensureRunning()
        #expect(runningURL.port != fakePort)

        let session = makeEphemeralSession()
        let (data, resp) = try await session.data(from: runningURL.appendingPathComponent("api/board"))
        let http = try #require(resp as? HTTPURLResponse)
        #expect(http.statusCode == 200)
        let rawObj = try JSONSerialization.jsonObject(with: data)
        let obj = try #require(rawObj as? [String: Any])
        #expect(obj.keys.contains("captain"))
    }

    @Test("并发启动共享同一个进程，另一舰队即使复制运行文件也不能接入")
    func concurrentStartupAndHomeIdentity() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let source = repoRootForBoardTests().appendingPathComponent("scripts/fleet-board")
        let scripts = root.appendingPathComponent("scripts")
        let wrapper = scripts.appendingPathComponent("fleet-board")
        try FileManager.default.createDirectory(at: wrapper, withIntermediateDirectories: true)
        try FileManager.default.createSymbolicLink(at: wrapper.appendingPathComponent("original"), withDestinationURL: source)
        try FileManager.default.copyItem(at: source.appendingPathComponent("default-port"),
                                         to: wrapper.appendingPathComponent("default-port"))
        let script = """
        import os, sys
        from pathlib import Path
        with (Path(os.environ["FLEET_HOME"]) / "starts").open("a") as log:
            print(os.getpid(), file=log)
        real = str((Path(__file__).parent / "original/server.py").resolve())
        os.execv(sys.executable, [sys.executable, real, *sys.argv[1:]])
        """
        try script.write(to: wrapper.appendingPathComponent("server.py"), atomically: true, encoding: .utf8)
        func environment(_ name: String) throws -> FleetEnv {
            let home = root.appendingPathComponent(name)
            try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
            let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": scripts.path,
                                         "FLEET_BOARD_DEMO": "1", "FLEET_TMUX": "/bin/sh"])
            try #"{"captain":{"backend":"tmux"}}"#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
            return env
        }
        let first = try environment("first"), second = try environment("second")
        let runtime = ".fleet-board.json"
        let firstRecord = first.fleetHome.appendingPathComponent(runtime)
        try #"{"port":8765,"pid":1,"instance":"stale"}"#.write(to: firstRecord, atomically: true, encoding: .utf8)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Reserved401.self]
        let a = BoardServer(first, configuration: config), b = BoardServer(second)
        defer { a.stop(); b.stop() }
        let urls = try await withThrowingTaskGroup(of: URL.self) { group in
            for _ in 0..<16 { group.addTask { try await a.ensureRunning() } }
            var urls = Set<URL>()
            for try await url in group { urls.insert(url) }
            return urls
        }
        let starts = try String(contentsOf: first.fleetHome.appendingPathComponent("starts"), encoding: .utf8)
        #expect(starts.split(separator: "\n").count == 1)
        #expect(urls.count == 1)
        let url = try #require(urls.first)
        #expect((first.boardPort..<(first.boardPort + 20)).contains(url.port ?? 0))
        try FileManager.default.copyItem(at: firstRecord, to: second.fleetHome.appendingPathComponent(runtime))
        let other = try await b.ensureRunning()
        #expect(other != url)
        b.stop()
        #expect(try await a.ensureRunning() == url)
    }

    @Test("启动尚未就绪时 stop 也能收掉进程并取消等待者")
    func stopDuringLaunch() async throws {
        let fm = FileManager.default
        let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let scripts = dir.appendingPathComponent("fleet-board")
        try fm.createDirectory(at: scripts, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: dir) }
        let script = """
        import os, time
        from pathlib import Path
        Path(os.environ["FLEET_HOME"], "pid").write_text(str(os.getpid()))
        time.sleep(60)
        """
        try script.write(to: scripts.appendingPathComponent("server.py"), atomically: true, encoding: .utf8)
        let env = try FleetEnv.load(["FLEET_HOME": dir.path, "FLEET_SCRIPTS_DIR": dir.path,
                                     "FLEET_BOARD_PORT": "0", "FLEET_TMUX": "/bin/sh"])
        try #"{"captain":{"backend":"tmux"}}"#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let server = BoardServer(env)
        defer { server.stop() }
        let pending = Task { try await server.ensureRunning() }
        let file = dir.appendingPathComponent("pid")
        let deadline = ContinuousClock.now.advanced(by: .seconds(4))
        while !fm.fileExists(atPath: file.path), ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(20))
        }
        let pid = try #require(Int32(try String(contentsOf: file, encoding: .utf8)))
        server.stop()
        await #expect(throws: CancellationError.self) { try await pending.value }
        #expect(kill(pid, 0) == -1 && errno == ESRCH)
    }

    @Test("复用已有看板不误杀，自起看板 stop 后关闭端口")
    func reusesExternalAndStopsOwned() async throws {
        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("bs2-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let initialPort = try findFreeLoopbackPort()
        let scriptsPath = repoRootForBoardTests().appendingPathComponent("scripts").path

        let env1 = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": scriptsPath,
            "FLEET_TMUX": "/bin/sh",
            "FLEET_BOARD_PORT": "\(initialPort)",
            "FLEET_BOARD_DEMO": "1",
        ])

        try #"{ "captain": { "backend": "tmux" } }"#
            .write(to: env1.fleetTable, atomically: true, encoding: .utf8)
        let ownerServer = BoardServer(env1)
        defer { ownerServer.stop() }
        let url1 = try await ownerServer.ensureRunning()
        let activePort = try #require(url1.port)

        let env2 = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": scriptsPath,
            "FLEET_TMUX": "/bin/sh",
            "FLEET_BOARD_PORT": "\(activePort)",
            "FLEET_BOARD_DEMO": "1",
        ])
        let attachingServer = BoardServer(env2)
        let url2 = try await attachingServer.ensureRunning()
        #expect(url2.port == activePort)

        // attachingServer.stop() 不应关掉已有看板
        attachingServer.stop()
        let session = makeEphemeralSession()
        let (dataAfterAttachStop, _) = try await session.data(from: url1.appendingPathComponent("api/board"))
        let rawAfter = try JSONSerialization.jsonObject(with: dataAfterAttachStop)
        let obj = try #require(rawAfter as? [String: Any])
        #expect(obj.keys.contains("captain"))

        // ownerServer.stop() 应关掉自己起的看板
        ownerServer.stop()
        try await Task.sleep(nanoseconds: 250_000_000)

        var failedAfterStop = false
        do {
            _ = try await session.data(from: url1.appendingPathComponent("api/board"))
        } catch {
            failedAfterStop = true
        }
        #expect(failedAfterStop)
    }
}
