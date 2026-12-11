import CryptoKit
import Darwin
import Foundation
import Testing
@testable import FleetCore

// An in-memory transport models the endpoint changing at one URL. No socket is opened.
private final class BoardReviewProtocol: URLProtocol, @unchecked Sendable {
    struct State {
        var identity = Data()
        var identityReads = 0
        var authorizedRequests = 0
        var totalRequests = 0
        var response = Data("{}".utf8)
        var declaredSize: Int?
    }
    static let lock = NSLock()
    nonisolated(unsafe) static var state = State()

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let url = request.url else { return }
        let (data, size) = Self.lock.withLock { () -> (Data, Int?) in
            if request.value(forHTTPHeaderField: "X-Starfix-Owner") != nil { Self.state.authorizedRequests += 1 }
            if url.path == "/api/identity" {
                Self.state.identityReads += 1
                return (Self.state.identity, nil)
            }
            Self.state.totalRequests += 1
            return (Self.state.response, Self.state.declaredSize)
        }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil,
                                       headerFields: size.map { ["Content-Length": String($0)] })!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

extension BoardOwnerTests {
    @Test func literalPrivateFieldsAtAnyDepth() throws {
        let marker = "example"
        let cases: [[String: Any]] = [
            ["note": marker + "\u{0301}"], ["note": marker + "\u{fe0f}"],
            ["note": marker.uppercased()], ["OWNER_TOKEN": true], ["Owner_Token": true],
            ["prefix" + marker + "\u{0301}": true], ["rows": [["item", marker.uppercased()]]]
        ]
        for (index, object) in cases.enumerated() {
            let reply = BoardManagementReply(status: 200, data: try JSONSerialization.data(withJSONObject: object), proof: marker)
            let cleared = reply.json == Data("{}".utf8)
            #expect(cleared, "Case \(index)")
        }
    }

    @Test func discoveryMustHaveOnlyOneLink() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let file = root.appendingPathComponent("record")
        try Data("{}".utf8).write(to: file)
        try #require(chmod(file.path, 0o600) == 0)
        try FileManager.default.linkItem(at: file, to: root.appendingPathComponent("other"))
        var diagnostics: [String] = []
        let rejected = BoardInstance.read(file, diagnose: { diagnostics.append($0) }) == nil
        #expect(rejected)
        #expect(diagnostics == ["凭据文件不合格"])
    }

    /// A board this app only attached to: the test started the process, not the app.
    /// Once that process has really exited, a management request stops at the PID recheck, before anything is sent.
    private func attachedBoardExitStopsAtPIDRecheck() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).resolvingSymlinksInPath()
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let port = 8031
        // The scripts folder holds no board, so this app can only attach.
        let env = try FleetEnv.load(["FLEET_HOME":home.path, "FLEET_SCRIPTS_DIR":home.path,
                                     "FLEET_BOARD_PORT":String(port), "FLEET_TMUX":"/usr/bin/false"])
        try Data(#"{"captain":{"backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let resolved = try #require(realpath(home.path, nil))
        defer { free(resolved) }
        let digest = SHA256.hash(data: Data(String(cString: resolved).utf8)).map { String(format:"%02x",$0) }.joined()
        // A harmless process supplies liveness independently of the mocked HTTP identity.
        let process = try Process.run(URL(fileURLWithPath: "/bin/sleep"), arguments: ["60"])
        defer {
            if process.isRunning { process.terminate() }
            process.waitUntilExit()
        }
        let pid = process.processIdentifier
        let file = home.appendingPathComponent(".fleet-board.json")
        try JSONSerialization.data(withJSONObject: ["port":port, "instance":"sample", "pid":pid] as [String:Any]).write(to:file)
        try #require(chmod(file.path, 0o600) == 0)
        let identity = try JSONSerialization.data(withJSONObject: ["service":"fleet-board-v1", "instance":"sample", "pid":pid, "home":digest] as [String:Any])
        let transport = BoardReviewProtocol.self
        transport.lock.withLock { transport.state = .init(identity:identity) }
        defer { transport.lock.withLock { transport.state = .init() } }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [transport]
        let server = BoardServer(env, configuration:config)
        defer { server.stop() }
        let base = try await server.ensureRunning()
        let target = base.appendingPathComponent("api/reseat")
        func send() async throws -> BoardManagementReply {
            try await server.managementRequest(method:"POST", url:target, body:Data("{}".utf8))
        }
        let attached = try await send()
        #expect(attached.status == 200)
        #expect(transport.lock.withLock { transport.state.totalRequests } == 1)
        // This app did not start the board, so it holds no token for it.
        #expect(transport.lock.withLock { transport.state.authorizedRequests } == 0)

        process.terminate()
        process.waitUntilExit()
        let gone = kill(pid, 0) == -1 && errno == ESRCH
        #expect(gone, "The stand-in must have exited before the check")
        let (readsBefore, sentBefore) = transport.lock.withLock { (transport.state.identityReads, transport.state.totalRequests) }
        var refusal: URLError.Code?
        do {
            let reply = try await send()
            Issue.record("A management request went out after the board process exited: status \(reply.status)")
        } catch let error as URLError {
            refusal = error.code
        }
        // The PID check comes before the identity probe: neither the probe nor the request went out.
        #expect(refusal == .userAuthenticationRequired)
        #expect(transport.lock.withLock { transport.state.identityReads } == readsBefore)
        #expect(transport.lock.withLock { transport.state.totalRequests } == sentBefore)
    }

    @Test func ownerTransportRechecksIdentityDemoAndResponseLimit() async throws {
        // Runs first and alone on the shared in-memory transport.
        try await attachedBoardExitStopsAtPIDRecheck()
        // The stand-in board is this app's own: it took the owner token on standard input.
        let fixture = try OwnedBoardFixture(port: 8031)
        defer { fixture.remove() }
        let env = fixture.env
        let resolved = try #require(realpath(env.fleetHome.path, nil))
        defer { free(resolved) }
        let canonical = String(cString: resolved)
        let digest = SHA256.hash(data: Data(canonical.utf8)).map { String(format:"%02x",$0) }.joined()
        let transport = BoardReviewProtocol.self
        transport.lock.withLock { transport.state = .init() }
        defer { transport.lock.withLock { transport.state = .init() } }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [transport]
        let server = BoardServer(env, configuration:config)
        defer { server.stop() }
        let starting = Task { try await server.ensureRunning() }
        let board = try await fixture.published()
        let identity = try JSONSerialization.data(withJSONObject: ["service":"fleet-board-v1", "instance":board.instance,
                                                                    "pid":board.pid, "home":digest] as [String:Any])
        transport.lock.withLock { transport.state.identity = identity }
        let base = try await starting.value
        let target = base.appendingPathComponent("api/reseat")
        func send() async throws -> Int {
            try await server.managementRequest(method:"POST", url:target, body:Data("{}".utf8)).status
        }
        let first = try await send()
        #expect(first == 200)
        #expect(transport.lock.withLock { transport.state.authorizedRequests } == 1)
        #expect(transport.lock.withLock { transport.state.identityReads } >= 2)

        // Same port and stale discovery record, but the responding service has changed.
        transport.lock.withLock { transport.state.identity = Data("{}".utf8) }
        let replaced = try? await send()
        #expect(replaced != 200)
        #expect(transport.lock.withLock { transport.state.authorizedRequests } == 1)
        #expect(transport.lock.withLock { transport.state.totalRequests } == 1)

        transport.lock.withLock { transport.state.identity = identity }
        let recovered = try await send()
        #expect(recovered == 200)
        #expect(transport.lock.withLock { transport.state.authorizedRequests } == 2)
        let marker = env.fleetHome.appendingPathComponent(DemoMarker.fileName)
        try Data(DemoMarker.contents.utf8).write(to:marker)
        #expect(!env.boardDemo)
        _ = try await server.ensureRunning()
        let beforeDemo = transport.lock.withLock { transport.state.authorizedRequests }
        _ = try? await send()
        #expect(transport.lock.withLock { transport.state.authorizedRequests } == beforeDemo)

        let cap = 8 * 1024 * 1024
        func oversizedFailed() async -> Bool {
            do {
                let reply = try await server.managementRequest(method:"GET", url:base.appendingPathComponent("api/board"), body:nil)
                return reply.status >= 400 && reply.json == Data("{}".utf8)
            } catch { return true }
        }
        transport.lock.withLock { transport.state.declaredSize = cap + 1 }
        #expect(await oversizedFailed())
        var large = Data("[\"".utf8)
        large.append(Data(repeating: 97, count:cap))
        large.append(contentsOf:"\"]".utf8)
        transport.lock.withLock {
            transport.state.declaredSize = nil
            transport.state.response = large
        }
        #expect(await oversizedFailed())
        large.removeSubrange(2..<6)
        #expect(large.count == cap)
        transport.lock.withLock { transport.state.response = large }
        let boundary = try await server.managementRequest(method: "GET", url: base.appendingPathComponent("api/board"), body: nil)
        #expect(boundary.status == 200)
        let acceptedSize = boundary.json.count
        #expect(acceptedSize == cap)

        try FileManager.default.removeItem(at: marker)
        kill(board.pid, SIGTERM)
        let reaped = ContinuousClock.now + .seconds(5)
        while kill(board.pid, 0) == 0, ContinuousClock.now < reaped { try await Task.sleep(for: .milliseconds(20)) }
        let exitedInTime = kill(board.pid, 0) == -1 && errno == ESRCH
        #expect(exitedInTime, "The board must have exited before the check")
        let beforeExitCheck = transport.lock.withLock { transport.state.totalRequests }
        let exited = try? await send()
        #expect(exited != 200)
        #expect(transport.lock.withLock { transport.state.totalRequests } == beforeExitCheck)
    }
}
