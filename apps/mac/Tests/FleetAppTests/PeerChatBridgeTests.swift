import Foundation
import Testing
import WebKit
import FleetCore
@testable import FleetApp

/// The owner's `peerSay` from the page: checked here, then `fleet-peer.py say … --from owner --request-id` with the text on stdin.
/// The helper is a stand-in script that records what it was given and returns a simulated delivery result.
@Suite @MainActor
struct PeerChatBridgeTests {
    static let id = "0123456789abcdef0123456789abcdef"

    private func fixture() throws -> (root: URL, env: FleetEnv) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("peer-say-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root.appendingPathComponent("scripts"), withIntermediateDirectories: true)
        try """
        import json, os, sys, time
        home = os.environ["FLEET_HOME"]
        text = sys.stdin.read()
        with open(os.path.join(home, "seen.json"), "w") as out:
            json.dump({"argv": sys.argv[1:], "stdin": text, "home": home, "pid": os.getpid(),
                       "room": "FLEET_ROOM" in os.environ}, out, ensure_ascii=False)
        if os.path.exists(os.path.join(home, "hang")):
            time.sleep(30)
        code, status = open(os.path.join(home, "answer.txt")).read().split("|")
        print("opening tunnel")
        print(code)
        sys.exit(int(status))
        """.write(to: root.appendingPathComponent("scripts/fleet-peer.py"), atomically: true, encoding: .utf8)
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.appendingPathComponent("scripts").path,
                                     "FLEET_TMUX": "/bin/sh"])
        return (root, env)
    }

    private func seen(_ root: URL) throws -> [String: Any] {
        try #require(JSONSerialization.jsonObject(with: Data(contentsOf: root.appendingPathComponent("seen.json"))) as? [String: Any])
    }

    @Test func peerDeliveryDoesNotInheritRoomFlag() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        try "ok|0".write(to: root.appendingPathComponent("answer.txt"), atomically: true, encoding: .utf8)
        let old = ProcessInfo.processInfo.environment["FLEET_ROOM"]
        defer {
            if let old { setenv("FLEET_ROOM", old, 1) } else { unsetenv("FLEET_ROOM") }
        }
        try #require(setenv("FLEET_ROOM", "1", 1) == 0)
        let result = await PeerCommand.exchange(script: env.scriptsDir.appendingPathComponent("fleet-peer.py"),
                                                arguments: [], input: nil, fleetHome: root)
        #expect(result.status == 0)
        let recorded = try seen(root)
        #expect(recorded["home"] as? String == root.path)
        #expect(recorded["room"] as? Bool == false)
    }

    @Test func sayRunsTheOwnerCommandWithTextOnStdinAndKeepsCodeAndExit() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        let request = try #require(PeerSayRequest(["id": Self.id, "peer": "desk-2", "text": "今晚的进度请看一下\n第二行"]))
        for (answer, code, exit) in [("QUEUED_OFFLINE 对方不在线，上线后自动送到|0", "QUEUED_OFFLINE", 0),
                                     ("OFF 对方没开远程来话|3", "OFF", 3),
                                     ("UNCONFIRMED 没确认|4", "UNCONFIRMED", 4),
                                     ("REVOKED 对方已撤销|1", "REVOKED", 1)] {
            try answer.write(to: root.appendingPathComponent("answer.txt"), atomically: true, encoding: .utf8)
            let reply = await PeerChatBridge.say(request, env: env)
            #expect(reply == PeerSayReply(id: Self.id, code: code, exit: exit))
        }
        let record = try seen(root)
        #expect(record["argv"] as? [String] == ["say", "desk-2", "-", "--from", "owner", "--request-id", Self.id])
        #expect(record["stdin"] as? String == "今晚的进度请看一下\n第二行")
        #expect(record["home"] as? String == env.fleetHome.path)
    }

    @Test func noAnswerInTimeStopsTheHelperAndAnswersTimeoutFour() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        try Data().write(to: root.appendingPathComponent("hang"))
        let request = try #require(PeerSayRequest(["id": Self.id, "peer": "up-0123456789abcdef", "text": "hello"]))
        let reply = await PeerChatBridge.say(request, env: env, timeout: 1)
        #expect(reply == PeerSayReply(id: Self.id, code: "TIMEOUT", exit: 4))
        let pid = try #require(try seen(root)["pid"] as? Int)
        let limit = Date().addingTimeInterval(3)
        while kill(pid_t(pid), 0) == 0 && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        #expect(kill(pid_t(pid), 0) != 0, "the helper is stopped at the time limit")
    }

    @Test func malformedRequestsAnswerInvalidWithoutStartingAProcess() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        let good: [String: Any] = ["id": Self.id, "peer": "desk", "text": "hi"]
        let bad: [[String: Any]] = [
            good.merging(["id": Self.id.uppercased()]) { $1 }, good.merging(["id": String(Self.id.dropLast())]) { $1 },
            good.merging(["id": 7]) { $1 }, good.merging(["peer": "a/b"]) { $1 }, good.merging(["peer": ""]) { $1 },
            good.merging(["peer": String(repeating: "p", count: 65)]) { $1 }, good.merging(["text": ""]) { $1 },
            good.merging(["text": String(repeating: "汉", count: 1334)]) { $1 },
            good.filter { $0.key != "text" }, good.filter { $0.key != "peer" },
        ]
        var replies: [PeerSayReply] = []
        for body in bad {
            PeerChatBridge.handle(body, env: env) { replies.append($0) }
        }
        #expect(replies.count == bad.count, "refusals answer at once")
        #expect(replies.allSatisfy { $0.code == "INVALID" && $0.exit == 1 })
        #expect(replies[0].id == Self.id.uppercased() && replies[2].id == "")
        try await Task.sleep(for: .milliseconds(300))
        #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("seen.json").path), "no process was started")
        #expect(PeerSayRequest(good.merging(["text": String(repeating: "汉", count: 1333) + "a"]) { $1 }) != nil, "4000 bytes is allowed")
        #expect(PeerSayRequest(good.merging(["peer": String(repeating: "p", count: 64)]) { $1 }) != nil)
    }

    @Test func replyScriptPassesStringsAsJSONLiterals() {
        let reply = PeerSayReply(id: "a\"b</script>\\", code: "QUEUED", exit: 0)
        #expect(reply.script == #"window.Fleet && window.Fleet.receivePeerSay({id: "a\"b<\/script>\\", code: "QUEUED", exit: 0});"#)
    }

    /// The page posts `peerSay`; the bridge answers through `Fleet.receivePeerSay`.
    @Test func pageMessageIsAnsweredThroughReceivePeerSay() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        try "DELIVERED 已送到|0".write(to: root.appendingPathComponent("answer.txt"), atomically: true, encoding: .utf8)
        let bridge = WebBridge(env: env)
        let web = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 600, height: 400))
        var loaded = false
        bridge.onPageLoaded = { loaded = true }
        bridge.loadPage(named: "client.html")
        // The full suite loads many pages at once; a page can take well over ten seconds there.
        var limit = Date().addingTimeInterval(30)
        while !loaded && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        try #require(loaded)
        _ = try await web.evaluateJavaScript("""
          window.peerReplies = [];
          Fleet.receivePeerSay = reply => peerReplies.push(reply);
          window.webkit.messageHandlers.fleet.postMessage({type: 'peerSay', id: '\(Self.id)', peer: 'desk', text: '你好'});
          window.webkit.messageHandlers.fleet.postMessage({type: 'peerSay', id: 'bad', peer: 'desk', text: '你好'});
          true
          """)
        limit = Date().addingTimeInterval(10)
        while try await web.evaluateJavaScript("peerReplies.length") as? Int ?? 0 < 2 && Date() < limit {
            try await Task.sleep(for: .milliseconds(20))
        }
        let replies = try #require(try await web.evaluateJavaScript("peerReplies") as? [[String: Any]])
        let byID = Dictionary(replies.compactMap { row in (row["id"] as? String).map { ($0, row) } }, uniquingKeysWith: { a, _ in a })
        #expect(byID["bad"]?["code"] as? String == "INVALID" && byID["bad"]?["exit"] as? Int == 1)
        #expect(byID[Self.id]?["code"] as? String == "DELIVERED" && byID[Self.id]?["exit"] as? Int == 0)
        #expect(try seen(root)["stdin"] as? String == "你好")
    }

    @Test func pageAsksForPeerSettingsThroughOpenPeerSettings() async throws {
        let (root, env) = try fixture()
        defer { try? FileManager.default.removeItem(at: root) }
        let bridge = WebBridge(env: env)
        let web = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 600, height: 400))
        var loaded = false, opened = 0
        bridge.onPageLoaded = { loaded = true }
        bridge.onOpenPeerSettings = { opened += 1 }
        bridge.loadPage(named: "client.html")
        // The full suite loads many pages at once; a page can take well over ten seconds there.
        var limit = Date().addingTimeInterval(30)
        while !loaded && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        try #require(loaded)
        _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage({type: 'openPeerSettings'}); true")
        limit = Date().addingTimeInterval(5)
        while opened == 0 && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        #expect(opened == 1)
    }
}
