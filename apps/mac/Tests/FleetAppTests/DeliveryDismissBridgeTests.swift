import CryptoKit
import Darwin
import Foundation
import Testing
import WebKit
@testable import FleetApp
@testable import FleetCore

private final class DismissTransport: URLProtocol, @unchecked Sendable {
    static let lock = NSLock()
    nonisolated(unsafe) static var identity = Data()
    nonisolated(unsafe) static var result = (403, "{}")
    nonisolated(unsafe) static var dismissRequests = 0
    nonisolated(unsafe) static var dismissTimeout: TimeInterval = 0
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url else { return }
        let (code, data) = Self.lock.withLock { () -> (Int, Data) in
            if url.path == "/api/identity" { return (200, Self.identity) }
            guard url.path == "/api/delivery-dismiss", request.httpMethod == "POST",
                  request.value(forHTTPHeaderField: "X-Starfix-Owner") != nil else { return (403, Data()) }
            Self.dismissTimeout = request.timeoutInterval
            Self.dismissRequests += 1
            return (Self.result.0, Data(Self.result.1.utf8))
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@MainActor
struct DeliveryDismissBridgeTests {
    @Test func clientAppendsServerTextOnlyForFirstConfirmedDismissal() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).resolvingSymlinksInPath()
        try FileManager.default.createDirectory(at: home.appendingPathComponent("fleet-board"), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        // The stand-in board is this app's own: it takes the owner token on standard input.
        let stub = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Fixtures/owned-board.py")
        try FileManager.default.copyItem(at: stub, to: home.appendingPathComponent("fleet-board/server.py"))
        let port = 8031
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": home.path,
                                     "FLEET_BOARD_PORT": String(port), "FLEET_TMUX": "/usr/bin/false"])
        try Data(#"{"pilot":{"role":"captain","name":"Sample","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let canonical = try #require(realpath(home.path, nil))
        defer { free(canonical) }
        let digest = SHA256.hash(data: Data(bytes: canonical, count: strlen(canonical))).map { String(format:"%02x", $0) }.joined()
        DismissTransport.lock.withLock { DismissTransport.identity = Data() }
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [DismissTransport.self]
        let server = BoardServer(env, configuration: cfg)
        defer { server.stop() }
        let starting = Task { try await server.ensureRunning() }
        let discovery = home.appendingPathComponent(".fleet-board.json")
        let published = ContinuousClock.now + .seconds(8)
        var record: [String: Any] = [:]
        while record.isEmpty, ContinuousClock.now < published {
            record = (try? JSONSerialization.jsonObject(with: Data(contentsOf: discovery)) as? [String: Any]) ?? [:]
            if record.isEmpty { try await Task.sleep(for: .milliseconds(20)) }
        }
        let identity = try JSONSerialization.data(withJSONObject: ["service":"fleet-board-v1", "instance":try #require(record["instance"]),
                                                                    "pid":try #require(record["pid"]), "home":digest])
        DismissTransport.lock.withLock { DismissTransport.identity = identity }
        let base = try await starting.value
        let bridge = WebBridge(env: env)
        bridge.managementServer = server
        let view = bridge.makeWebView(frame: .zero)
        bridge.setBoardURL(base)
        bridge.loadPage(named: "client.html")
        defer { bridge.stopPolling(); view.stopLoading() }
        let deadline = ContinuousClock.now + .seconds(8)
        while !bridge.pageLoaded && ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(30)) }
        try #require(bridge.pageLoaded)
        func send(_ status: Int, _ json: String, body: [String: String] = ["id":"old","key":"pilot"]) async throws -> Int {
            DismissTransport.lock.withLock { DismissTransport.result = (status, json) }
            let reply = try await view.callAsyncJavaScript("""
                const r = await BoardRequest.fetch(url, {method:'POST',body:JSON.stringify(body)});
                return r.status;
                """, arguments:["url":base.appendingPathComponent("api/delivery-dismiss").absoluteString, "body":body],
                in:nil, contentWorld:.page)
            return try #require(reply as? Int)
        }
        func clickDismiss(id: String) async throws -> [String] {
            let result = try await view.callAsyncJavaScript("""
            Fleet.setLang('zh');
            Fleet.state.boardUrl = url;
            const transcript = document.createElement('section');
            document.body.append(transcript);
            try {
                FleetChat.syncPending(transcript, [{id, text:'fixture', status:'untracked'}],
                                      'zh', [], () => {}, 'pilot');
                const dismiss = [...transcript.querySelectorAll('button')].find(b => b.textContent === '不要了');
                dismiss.click();
                const end = Date.now() + 3000;
                const tag = transcript.querySelector('.delivery-tag');
                while (!tag.querySelector('[role=status]')?.textContent && tag.dataset.deliveryStatus === 'untracked' &&
                       Date.now() < end) await new Promise(r => setTimeout(r, 30));
                return [tag.querySelector('[role=status]')?.textContent || tag.textContent, tag.dataset.deliveryStatus];
            } finally { transcript.remove(); }
            """, arguments: ["url":base.appendingPathComponent("api/board").absoluteString, "id":id], in:nil, contentWorld:.page)
            return try #require(result as? [String])
        }
        let before = DismissTransport.lock.withLock { DismissTransport.dismissRequests }
        for invalid in [["id":"old"], ["key":"pilot"], ["id":"","key":"pilot"]] {
            #expect(try await send(200, "{}", body: invalid) == 400)
        }
        #expect(DismissTransport.lock.withLock { DismissTransport.dismissRequests } == before)
        for code in [403,404,400,409] {
            #expect(try await send(code, #"{"error":"not_untracked","status":"queued"}"#) == code)
            #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))
        }
        DismissTransport.lock.withLock { DismissTransport.result = (503, #"{"error":"busy"}"#) }
        #expect(try await clickDismiss(id: "old") == ["看板正忙，请稍后再点。", "untracked"])
        #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))
        // The board may wait twelve seconds for the sender lock before returning 503.
        #expect(DismissTransport.lock.withLock { DismissTransport.dismissTimeout } > 12)
        let success = #"{"id":"old","status":"recalled","text":"first\nsecond"}"#
        #expect(try await send(200, "{}") != 200)
        #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))
        DismissTransport.lock.withLock { DismissTransport.result = (200, success) }
        #expect(try await clickDismiss(id: "old") == ["已撤回，没发出去", "recalled"])
        #expect(try await send(409, #"{"error":"not_untracked","status":"recalled"}"#) == 409)
        let beforeDemo = DismissTransport.lock.withLock { DismissTransport.dismissRequests }
        try Data(DemoMarker.contents.utf8).write(to: home.appendingPathComponent(DemoMarker.fileName))
        #expect(try await send(200, success) == 403)
        #expect(try await clickDismiss(id: "demo-old") == ["演示模式只读，不能更改投递状态。", "untracked"])
        #expect(DismissTransport.lock.withLock { DismissTransport.dismissRequests } == beforeDemo)
        let lines = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n")
        try #require(lines.count == 1)
        let row = try #require(JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String:String])
        #expect(row["text"] == "（已撤回，没发出去）first\nsecond")
        #expect(row["to"] == "Sample")
        #expect(row["deliveryId"] == "old")
        #expect(row["recipientKey"] == "pilot")
    }
}
