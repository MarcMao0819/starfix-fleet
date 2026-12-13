import AppKit
import Foundation
import Testing
import WebKit
import Darwin
import FleetCore
@testable import FleetApp

/// 假脚本报到后阻塞在本用例的文件锁上，等测试检查了中间状态才放行。
@MainActor
struct PeerScriptGate {
    private let file: FileHandle
    private let waiting: URL

    static let wait = """
    import fcntl, os, pathlib
    root = pathlib.Path(os.environ["FLEET_HOME"])
    with (root / "gate").open() as gate:
        (root / "waiting").touch()
        fcntl.flock(gate, fcntl.LOCK_SH)
    """

    init(_ root: URL) throws {
        waiting = root.appendingPathComponent("waiting")
        let path = root.appendingPathComponent("gate")
        try Data().write(to: path)
        file = try FileHandle(forWritingTo: path)
        try #require(flock(file.fileDescriptor, LOCK_EX | LOCK_NB) == 0)
    }

    func release(after check: () throws -> Void) async throws {
        defer { try? file.close() }
        try #require(try await AppTestWait.until { FileManager.default.fileExists(atPath: waiting.path) })
        try check()
    }
}

@Suite @MainActor
struct RemotePeersTests {
    /// A clock and timer the test moves by hand.
    @MainActor final class FakeTimer {
        var now = Date(timeIntervalSince1970: 915_235_200) // 1999-01-02
        var delays: [TimeInterval] = []
        var actions: [@MainActor () -> Void] = []
        var cancelled = 0

        func reconnector() -> PeerReconnector {
            PeerReconnector(now: { [unowned self] in self.now }, schedule: { [unowned self] delay, action in
                self.delays.append(delay)
                self.actions.append(action)
                return { [unowned self] in self.cancelled += 1 }
            })
        }
    }

    private func temporaryRoot() throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("peer-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    @Test func backoffDoublesFromFifteenSecondsToFiveMinutesAndResets() {
        var backoff = ReconnectBackoff()
        let delays = (0..<8).map { _ in backoff.nextDelay() }
        #expect(delays == [15, 30, 60, 120, 240, 300, 300, 300])
        backoff.reset()
        #expect(backoff.nextDelay() == 15)
    }

    @Test func reconnectorUsesInjectedClockAndRestartsAfterConnect() {
        let timer = FakeTimer()
        let reconnector = timer.reconnector()
        var retried = 0
        #expect(reconnector.failed("h") { retried += 1 } == 15)
        #expect(reconnector.retry("h")?.seconds == 15 && reconnector.retry("h")?.attempt == 1)
        timer.now.addTimeInterval(10)
        #expect(reconnector.retry("h")?.seconds == 5)
        timer.actions.last?()
        #expect(retried == 1 && !reconnector.isWaiting("h"))
        #expect(reconnector.failed("h") { retried += 1 } == 30)
        #expect(reconnector.failed("h") { retried += 1 } == 60)
        #expect(timer.cancelled == 1, "a new failure replaces the pending timer")
        reconnector.connected("h")
        #expect(timer.cancelled == 2 && reconnector.retry("h") == nil)
        #expect(reconnector.failed("h") { retried += 1 } == 15)
        reconnector.forget("h")
        #expect(!reconnector.isWaiting("h"))
        #expect(timer.delays == [15, 30, 60, 15])
    }

    @Test func mirrorIsOwnerOnlyAndCarriesNoKeyContents() throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let key = root.appendingPathComponent("id_test")
        try "PRIVATE-KEY-BODY-SHOULD-NOT-LEAK".write(to: key, atomically: true, encoding: .utf8)
        let entries = [
            PeerMirrorEntry(id: "a", alias: "旁边那台", address: "peer@desk", port: 9140, keyPath: key.path,
                            peerSecretary: PeerSecretary(key: "sec", name: "同事书记"), registeredAt: "1999-01-02T10:00:00+08:00"),
            PeerMirrorEntry(id: "b", alias: "b", address: "b", port: 9141, keyPath: key.path, peerSecretary: nil, registeredAt: nil),
        ]
        try PeersMirror.write(entries, fleetHome: root)
        let file = PeersMirror.url(fleetHome: root)
        let mode = try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int
        #expect(mode == 0o600)
        let text = try String(contentsOf: file, encoding: .utf8)
        #expect(!text.contains("PRIVATE-KEY-BODY"))
        let rows = try #require(try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [[String: Any]])
        #expect(rows.count == 2)
        #expect(Set(rows[0].keys) == ["id", "alias", "address", "port", "ssh_port", "key_path", "peer_secretary", "registered_at"])
        #expect((rows[0]["peer_secretary"] as? [String: String]) == ["key": "sec", "name": "同事书记"])
        #expect(rows[1]["peer_secretary"] is NSNull && rows[1]["registered_at"] is NSNull)
        #expect(rows[0]["key_path"] as? String == key.path && rows[0]["port"] as? Int == 9140)
        let leftovers = try FileManager.default.contentsOfDirectory(atPath: root.path).filter { $0.hasSuffix(".tmp") }
        #expect(leftovers.isEmpty)
        #expect(PeersMirror.timestamp(Date()).range(of: #"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$"#,
                                                     options: .regularExpression) != nil)
    }

    @Test func registeringReadsOldProfilesAndMirrorsEverySave() async throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let suite = "starfix-peer-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let preference = "remoteBoards:" + env.fleetHome.standardizedFileURL.path
        // Saved before peer_secretary existed; the second host also predates aliases.
        let old = #"[{"id":"h1","address":"peer@desk","key":"/k/id_one","port":9140,"alias":"旁边那台"},{"id":"h2","address":"desk2","key":"/k/id_two","port":9141}]"#
        defaults.set(Data(old.utf8), forKey: preference)
        let reader = try PeerScriptGate(root)
        try PeerScriptGate.wait.write(to: root.appendingPathComponent("remote-board.py"), atomically: true, encoding: .utf8)
        let timer = FakeTimer()
        let boards = RemoteBoards(env: env, bridge: WebBridge(env: env), defaults: defaults,
                                  releaseManifest: root.appendingPathComponent("latest.json"), reconnector: timer.reconnector())
        defer { boards.stopAll() }
        func mirror() throws -> [[String: Any]] {
            let data = try Data(contentsOf: PeersMirror.url(fleetHome: root))
            return try #require(try JSONSerialization.jsonObject(with: data) as? [[String: Any]])
        }
        boards.snapshot("h1", [["key": "sec", "name": "同事书记", "role": "secretary"], ["key": "crew", "name": "舰员"]])
        boards.handle("remotePeerRegister", ["host": "h1", "member": "ghost"])
        #expect(!FileManager.default.fileExists(atPath: PeersMirror.url(fleetHome: root).path), "a key outside the roster is ignored")
        boards.handle("remotePeerRegister", ["host": "h1", "member": "crew"])
        #expect(!FileManager.default.fileExists(atPath: PeersMirror.url(fleetHome: root).path), "a member who is not a secretary is refused")
        boards.snapshot("h1", [["key": "norole", "name": "没写角色的成员"]])
        boards.handle("remotePeerRegister", ["host": "h1", "member": "norole"])
        #expect(!FileManager.default.fileExists(atPath: PeersMirror.url(fleetHome: root).path), "a roster row without a role is refused")
        #expect(timer.delays.isEmpty, "a refused registration starts no automatic connection")
        boards.snapshot("h1", [["key": "sec", "name": "同事书记", "role": "secretary"], ["key": "crew", "name": "舰员"]])
        boards.handle("remotePeerRegister", ["host": "h1", "member": "sec"])
        var rows = try mirror()
        #expect(rows.map { $0["id"] as? String } == ["h1", "h2"])
        #expect((rows[0]["peer_secretary"] as? [String: String]) == ["key": "sec", "name": "同事书记"])
        #expect(rows[0]["registered_at"] is String && rows[0]["alias"] as? String == "旁边那台")
        #expect(rows.allSatisfy { $0["ssh_port"] as? Int == 22 })
        #expect(rows[1]["peer_secretary"] is NSNull && rows[1]["alias"] as? String == "desk2")
        let mode = try FileManager.default.attributesOfItem(atPath: PeersMirror.url(fleetHome: root).path)[.posixPermissions] as? Int
        #expect(mode == 0o600)
        let stored = try #require(defaults.data(forKey: preference))
        let profiles = try #require(try JSONSerialization.jsonObject(with: stored) as? [[String: Any]])
        #expect((profiles[0]["peer_secretary"] as? [String: String])?["key"] == "sec")
        #expect(profiles[1]["peer_secretary"] == nil, "unregistered hosts keep the old shape")

        // The first list after registering connects the registered host by itself; when that reader
        // ends, the injected timer receives the first 15-second retry instead of the test waiting.
        try await reader.release { #expect(timer.delays.isEmpty) }
        try #require(try await AppTestWait.until { !timer.delays.isEmpty })
        #expect(timer.delays == [15])

        boards.handle("remotePeerUnregister", ["host": "h1"])
        rows = try mirror()
        #expect(rows[0]["peer_secretary"] is NSNull && rows[0]["registered_at"] is NSNull)
        boards.handle("remoteRemove", ["host": "h2"])
        rows = try mirror()
        #expect(rows.map { $0["id"] as? String } == ["h1"])
    }

    @Test func pushUsesTheReleaseFromTheSelectedFleetHome() async throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let suite = "starfix-peer-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let hosts = #"[{"id":"desk","address":"desk","port":9140,"key":"demo","peer_secretary":{"key":"sec","name":"Secretary"}}]"#
        defaults.set(Data(hosts.utf8), forKey: "remoteBoards:" + env.fleetHome.standardizedFileURL.path)
        let script = root.appendingPathComponent("fleet-peer.py")
        let push = try PeerScriptGate(root)
        try """
        import sys
        \(PeerScriptGate.wait)
        pending = root / "command.tmp"
        pending.write_text(" ".join(sys.argv[1:]))
        pending.replace(root / "command")
        print("prompted")
        """.write(to: script, atomically: true, encoding: .utf8)
        let release = root.appendingPathComponent("release")
        try FileManager.default.createDirectory(at: release, withIntermediateDirectories: true)
        try #"{"build":1076}"#.write(to: release.appendingPathComponent("latest.json"), atomically: true, encoding: .utf8)
        let bridge = WebBridge(env: env)
        // The push action is exercised whether or not this build offers pushing.
        let boards = RemoteBoards(env: env, bridge: bridge, defaults: defaults, pushUpdates: true)
        boards.handle("remotePeerPush", ["host": "desk"])
        let command = root.appendingPathComponent("command")
        try await push.release { #expect(!FileManager.default.fileExists(atPath: command.path)) }
        try #require(try await AppTestWait.until { FileManager.default.fileExists(atPath: command.path) })
        #expect(try String(contentsOf: command, encoding: .utf8) == "push-update desk")
    }

    @Test func onlyPushUpdateGetsTheUploadBudget() {
        #expect(PeerCommand.timeLimit(for: ["push-update", "desk"]) == 190)
        #expect(PeerCommand.timeLimit(for: ["say", "push-update"]) == 60)
        #expect(PeerCommand.timeLimit(for: ["report", "desk"]) == 60)
        #expect(PeerCommand.timeLimit(for: ["probe", "desk"]) == 60)
        #expect(PeerCommand.timeout == 60)
    }

    @Test func commandReadsLastLineAndTimesOutAsUnconfirmed() async throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let script = root.appendingPathComponent("fleet-peer.py")
        try """
        import os, sys, time
        args = sys.argv[1:]
        if args[0] == "sleep":
            time.sleep(5)
        body = sys.stdin.read()
        open(os.path.join(os.environ["FLEET_HOME"], "seen.txt"), "w").write(" ".join(args) + "|" + body)
        print("opening tunnel")
        print("DELIVERED 已送到同事书记")
        """.write(to: script, atomically: true, encoding: .utf8)
        let said = await PeerCommand.run(script: script, arguments: ["say", "h1", "-"], input: "你好", fleetHome: root)
        #expect(said == PeerCommandResult(code: "DELIVERED", reason: "已送到同事书记"))
        #expect(try String(contentsOf: root.appendingPathComponent("seen.txt"), encoding: .utf8) == "say h1 -|你好")
        let slow = await PeerCommand.run(script: script, arguments: ["sleep"], input: nil, fleetHome: root, timeout: 0.5)
        #expect(slow == .unconfirmed)
        let missing = await PeerCommand.run(script: root.appendingPathComponent("none.py"), arguments: [], input: nil, fleetHome: root)
        #expect(missing == .notInstalled)
        #expect(PeerCommandResult.parse("x\nfailed:sha256 校验不对\n") == PeerCommandResult(code: "failed:sha256", reason: "校验不对"))
        #expect(PeerCommandResult.parse("prompted") == PeerCommandResult(code: "prompted", reason: ""))
        #expect(PeerCommandResult.parse("\n\n") == .unconfirmed)
        #expect(PeerCommandResult.parse("Traceback (most recent call last):") == .unconfirmed)
    }

    @Test func logKeepsTwentyNewestRowsWithoutIdsOrFingerprints() throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let file = PeerLog.url(fleetHome: root)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        var lines: [String] = []
        for index in 0..<25 {
            let row: [String: Any] = ["ts": "1999-01-02T10:\(String(format: "%02d", index)):00+08:00", "dir": index % 2 == 0 ? "out" : "report_in",
                                      "peer_id": "h1", "alias": "旁边那台", "fp8": "abcdef12", "request_id": "r\(index)",
                                      "code": "DELIVERED", "preview": "第 \(index) 条"]
            lines.append(String(decoding: try JSONSerialization.data(withJSONObject: row), as: UTF8.self))
        }
        lines.append(#"{"ts":"x","dir":"out","peer_id":"h2","code":"QUEUED","preview":"别的主机"}"#)
        lines.append(#"{"ts":"x","dir":"sideways","peer_id":"h1","code":"QUEUED","preview":"不认识的方向"}"#)
        lines.append("not json")
        try (lines.joined(separator: "\n") + "\n").write(to: file, atomically: true, encoding: .utf8)
        let rows = PeerLog.recent(peerID: "h1", fleetHome: root)
        #expect(rows.count == 20)
        #expect(rows.first?["preview"] == "第 24 条" && rows.last?["preview"] == "第 5 条")
        #expect(rows.allSatisfy { Set($0.keys) == ["ts", "dir", "code", "preview"] })
        #expect(PeerLog.recent(peerID: "h2", fleetHome: root).count == 1)
        #expect(PeerLog.recent(peerID: "h1", fleetHome: root.appendingPathComponent("none")).isEmpty)
    }

    @Test func releaseBuildReadsNumberOrDigitsOnly() throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let file = root.appendingPathComponent("latest.json")
        #expect(ReleaseBuild.read(file) == nil)
        try #"{"build":1076,"zip":"x.zip"}"#.write(to: file, atomically: true, encoding: .utf8)
        #expect(ReleaseBuild.read(file)?.build == "1076")
        try #"{"build":"1080"}"#.write(to: file, atomically: true, encoding: .utf8)
        #expect(ReleaseBuild.read(file)?.build == "1080")
        #expect(ReleaseBuild.read(file)?.version == nil)
        try #"{"build":1081,"version":"3.4.5"}"#.write(to: file, atomically: true, encoding: .utf8)
        #expect(ReleaseBuild.read(file)?.build == "1081")
        #expect(ReleaseBuild.read(file)?.version == "3.4.5")
        try #"{"build":"next"}"#.write(to: file, atomically: true, encoding: .utf8)
        #expect(ReleaseBuild.read(file) == nil)
    }

    /// The factory setting reaches both the remote host card and the upstream's Settings row.
    @Test func shippedBuildOffersPushingUpdates() async throws {
        let root = try temporaryRoot()
        defer { try? FileManager.default.removeItem(at: root) }
        let suite = "starfix-peer-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let hosts = #"[{"id":"desk","address":"desk","port":9140,"key":"demo","peer_secretary":{"key":"sec","name":"Secretary"}}]"#
        defaults.set(Data(hosts.utf8), forKey: "remoteBoards:" + env.fleetHome.standardizedFileURL.path)
        // A registered secretary and a published build allow the default switch to enable pushing.
        let release = root.appendingPathComponent("release")
        try FileManager.default.createDirectory(at: release, withIntermediateDirectories: true)
        try #"{"build":1076}"#.write(to: release.appendingPathComponent("latest.json"), atomically: true, encoding: .utf8)
        for language in ["zh", "en"] {
            let bridge = WebBridge(env: env)
            let web = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 1090, height: 900))
            var loaded = false
            bridge.onPageLoaded = { loaded = true }
            bridge.loadPage(named: "client.html")
            try #require(try await AppTestWait.until { loaded })
            _ = try await web.evaluateJavaScript("""
              Fleet.setLang('\(language)', true);
              window.peerPush = [];
              const update = FleetRemote.update;
              FleetRemote.update = arg => { if (arg.data.peer) peerPush.push(arg.data.peer.push); update(arg); };
              FleetRemote.list([{id: 'desk', address: 'desk'}]);
              FleetRemote.update({host: 'desk', data: {members: [{key: 'sec', name: 'Secretary', live: 'idle', role: 'secretary'}], version: 1070}});
              true
              """)
            let boards = RemoteBoards(env: env, bridge: bridge, defaults: defaults)
            boards.snapshot("desk", [["key": "sec", "name": "Secretary", "live": "idle", "role": "secretary"]])
            try #require(try await AppTestWait.until {
                (try await web.evaluateJavaScript("peerPush.length") as? Int ?? 0) > 0
            })
            let card = try #require(try await web.evaluateJavaScript("""
              (() => {
                const card = document.querySelector('#remoteControls .peer-card');
                return {push: peerPush, say: card ? card.querySelectorAll('.peer-say').length : -1,
                        button: card ? card.querySelectorAll('.peer-push').length : -1};
              })()
              """) as? [String: Any])
            #expect(card["push"] as? [Bool] == [true], "the snapshot tells the page this build can push")
            #expect(card["say"] as? Int == 1 && card["button"] as? Int == 1, "the card offers both messaging and pushing")
            if ProcessInfo.processInfo.environment["PEER_SEC_SHOTS"]?.isEmpty == false {
                let frame = try #require(try await web.evaluateJavaScript("""
                  (() => {
                    const box = document.querySelector('#remoteControls .peer-card').closest('details');
                    box.scrollIntoView();
                    const r = box.getBoundingClientRect();
                    return [r.x, r.y, r.width, r.height];
                  })()
                  """) as? [Double])
                let shot = WKSnapshotConfiguration()
                shot.rect = CGRect(x: frame[0], y: frame[1], width: frame[2], height: frame[3])
                let image = try await web.takeSnapshot(configuration: shot)
                let png = image.tiffRepresentation.flatMap(NSBitmapImageRep.init(data:))?.representation(using: .png, properties: [:])
                OffscreenShot.write(png, name: "remote-card-shipped-\(language)")
            }

            let settings = PeerHostSettings(language: language, autoInstall: PeerAutoInstall(home: root, defaults: defaults)) { _ in
                HostSendStatus(enabled: true, paired: [.init(alias: "Desk", fingerprint: "SHA256:Ab12Cd34Ef56Gh78", at: nil)])
            }
            await settings.run(.status)
            #expect(settings.pairedButtons.count == 1)
            #expect(settings.pairedButtons.allSatisfy { $0.auto.superview != nil && $0.revoke.superview != nil && $0.auto.state == .off },
                    "automatic install is available and off by default")
            let text = settings.visibleText().joined(separator: "\n")
            #expect(text.contains(language == "zh" ? "推送" : "push"), "Settings explains pushed updates")
        }
    }
}
