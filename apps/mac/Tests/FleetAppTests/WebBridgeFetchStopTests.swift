import AppKit
import Darwin
import Foundation
import FleetCore
import Testing
import WebKit
@testable import FleetApp

/// 只在本机回环上应答取数请求，记下被请求过几次。
/// 用真 socket 是因为 `fetchSession` 是 `WebBridge` 私有的临时会话，桩不进去；
/// 计数是「有没有真的发出请求」唯一可观测的证据。
private final class LoopbackBoard: @unchecked Sendable {
    private let listenFD: Int32
    private let lock = NSLock()
    private var requests = 0
    private var stopped = false
    let port: Int

    init?(body: String = #"{"members":[]}"#) {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        // accept 每 200 毫秒返回一次，这样 stop() 之后循环一定收得住，不会留下挂死的线程。
        var timeout = timeval(tv_sec: 0, tv_usec: 200_000)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))

        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = 0
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let bound = withUnsafePointer(to: &address) { raw in
            raw.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bound == 0, Darwin.listen(fd, 8) == 0 else { close(fd); return nil }
        var assigned = sockaddr_in()
        var size = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &assigned) { raw in
            raw.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &size) }
        }
        listenFD = fd
        port = Int(UInt16(bigEndian: assigned.sin_port))
        DispatchQueue.global().async { [self] in serve(body: body) }
    }

    var hits: Int { lock.withLock { requests } }

    func stop() {
        lock.withLock { stopped = true }
        shutdown(listenFD, SHUT_RDWR)
        close(listenFD)
    }

    private func serve(body: String) {
        let response = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + "Content-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n" + body
        while true {
            let client = accept(listenFD, nil, nil)
            if client < 0 {
                if lock.withLock({ stopped }) { return }
                continue
            }
            lock.withLock { requests += 1 }
            var buffer = [UInt8](repeating: 0, count: 4096)
            _ = read(client, &buffer, buffer.count)
            response.withCString { pointer in _ = write(client, pointer, strlen(pointer)) }
            close(client)
        }
    }
}

private struct FetchStopTimeout: Error, CustomStringConvertible {
    let what: String
    var description: String { "等不到：\(what)" }
}

/// 停止轮询以后，网页晚到的取数消息不能再去碰已作废的会话。
/// 旧代码在这里会抛 `NSGenericException`（Task created in a session that has been invalidated），
/// 直接 abort 整个测试进程，Swift 的 do/catch 接不住。
@MainActor
struct WebBridgeFetchStopTests {
    @Test("stopPolling 之后的取数消息被丢下，不在已作废的会话上建任务")
    func stoppedBridgeDropsFetchMessages() async throws {
        _ = NSApplication.shared
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": home.path,
                                     "FLEET_TMUX": "/usr/bin/false"])
        let board = try #require(LoopbackBoard())
        defer { board.stop() }
        let bridge = WebBridge(env: env)
        let view = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 640, height: 480))
        defer { view.stopLoading() }
        try await loadBlankPage(view)
        bridge.stopPolling()

        var ready = 0
        bridge.onReady = { _, _ in ready += 1 }
        try await post(view, ["type": "fetchBoard", "url": "http://127.0.0.1:\(board.port)/api/board"])
        // 后面这条 ready 走同一个 handler、按到达顺序处理：它到了，就说明上面那条取数已经处理过。
        try await post(view, ["type": "ready", "members": 0, "questions": 0])
        try await waitUntil("原生消息处理完") { ready == 1 }
        #expect(board.hits == 0)
        let alive = try await view.evaluateJavaScript("1 + 1")
        #expect((alive as? Int) == 2)
    }

    @Test("没调 stopPolling 时取数照常发出去，请求回灌网页不拦")
    func runningBridgeStillFetches() async throws {
        _ = NSApplication.shared
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": home.path,
                                     "FLEET_TMUX": "/usr/bin/false"])
        let board = try #require(LoopbackBoard())
        defer { board.stop() }
        let bridge = WebBridge(env: env)
        let view = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 640, height: 480))
        defer { bridge.stopPolling(); view.stopLoading() }
        try await loadBlankPage(view)

        try await post(view, ["type": "fetchBoard", "url": "http://127.0.0.1:\(board.port)/api/board"])
        try await waitUntil("看板取数到了本机回环") { board.hits == 1 }
    }

    private func makeHome() throws -> URL {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).resolvingSymlinksInPath()
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        return home
    }

    private func loadBlankPage(_ view: WKWebView) async throws {
        view.loadHTMLString("<!doctype html><html><body>fetch-stop</body></html>", baseURL: nil)
        try await waitUntil("空白页加载完") {
            ((try? await view.evaluateJavaScript("document.readyState === 'complete'")) as? Bool) == true
        }
    }

    /// 照现有测试的办法发原生消息：网页里 `window.webkit.messageHandlers.fleet`。
    private func post(_ view: WKWebView, _ body: [String: Any]) async throws {
        let json = try JSONSerialization.data(withJSONObject: body)
        let literal = try #require(String(data: json, encoding: .utf8))
        _ = try await view.evaluateJavaScript(
            "window.webkit.messageHandlers.fleet.postMessage(\(literal)); 0")
    }

    private func waitUntil(_ what: String, timeout: Duration = .seconds(8),
                           _ condition: @escaping @MainActor () async -> Bool) async throws {
        let deadline = ContinuousClock.now + timeout
        while ContinuousClock.now < deadline {
            if await condition() { return }
            try await Task.sleep(for: .milliseconds(20))
        }
        throw FetchStopTimeout(what: what)
    }
}
