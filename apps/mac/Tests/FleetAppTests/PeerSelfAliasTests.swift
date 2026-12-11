import Foundation
import Testing
import FleetCore
@testable import FleetApp

/// 本机对外称呼 (addendum 2): `peers/self.json`, what goes out as the sender, and that a host card's name never does.
@Suite @MainActor
struct PeerSelfAliasTests {
    private func temporaryHome() throws -> URL {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("self-alias-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        return home
    }

    @Test func checkCountsLikeTheScriptsAndRefusesTheThreeKinds() {
        #expect(PeerSelfAlias.check("  楼下那台 ") == .success("楼下那台"))
        #expect(PeerSelfAlias.check(" \n ") == .failure(.empty))
        #expect(PeerSelfAlias.check(String(repeating: "x", count: 40)) == .success(String(repeating: "x", count: 40)))
        #expect(PeerSelfAlias.check(String(repeating: "x", count: 41)) == .failure(.tooLong))
        // Counted in code points, as the board scripts count: a thumb with a skin tone is two.
        #expect(PeerSelfAlias.check(String(repeating: "👍🏽", count: 20)) == .success(String(repeating: "👍🏽", count: 20)))
        #expect(PeerSelfAlias.check(String(repeating: "👍🏽", count: 21)) == .failure(.tooLong))
        for control in ["\u{00}", "\u{1F}", "\u{7F}", "\u{80}", "\u{9F}"] {
            #expect(PeerSelfAlias.check("a" + control + "b") == .failure(.control))
        }
        #expect(PeerSelfAlias.check("【x") == .failure(.brackets) && PeerSelfAlias.check("x】") == .failure(.brackets))
    }

    @Test func outgoingUsesColleagueForMissingOrInvalidFileWithoutLookingUpComputerName() throws {
        let home = try temporaryHome()
        defer { try? FileManager.default.removeItem(at: home) }
        var lookups = 0
        func outgoing() -> String {
            PeerSelfAlias.$computerName.withValue({
                lookups += 1
                return "Fixture Mac"
            }) { PeerSelfAlias.outgoing(home: home) }
        }
        #expect(outgoing() == "同事")
        try FileManager.default.createDirectory(at: home.appendingPathComponent("peers"), withIntermediateDirectories: true)
        for invalid in ["not json", #"{"alias":"【x】"}"#] {
            try invalid.write(to: PeerSelfAlias.file(home: home), atomically: true, encoding: .utf8)
            #expect(PeerSelfAlias.read(home: home) == nil)
            #expect(outgoing() == "同事")
        }
        try PeerSelfAlias.write("楼下那台", home: home)
        #expect(outgoing() == "楼下那台")
        #expect(lookups == 0)
    }

    @Test func computerNameIsWhatScutilPrints() throws {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/scutil")
        process.arguments = ["--get", "ComputerName"]
        let out = Pipe()
        process.standardOutput = out
        process.standardError = FileHandle.nullDevice
        try process.run()
        let printed = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
            .trimmingCharacters(in: .newlines)
        process.waitUntilExit()
        let expected: String? = process.terminationStatus == 0 && !printed.isEmpty ? printed : nil
        // Compared without printing either value: the machine's name stays out of the log.
        let same = PeerSelfAlias.computerName() == expected
        #expect(same)
    }

    @Test(arguments: [false, true])
    func announceAndSendCarrySavedAliasOrColleague(hasSavedAlias: Bool) async throws {
        let home = try temporaryHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let suite = "starfix-self-alias-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": home.path, "FLEET_TMUX": "/bin/sh"])
        let hosts = #"[{"id":"desk","address":"desk","port":9140,"key":"demo","alias":"卡片上的叫法"}]"#
        defaults.set(Data(hosts.utf8), forKey: "remoteBoards:" + env.fleetHome.standardizedFileURL.path)
        // A stand-in remote-board.py that keeps every line it is given.
        try """
        import os, sys
        out = os.path.join(os.environ["FLEET_HOME"], "sent.jsonl")
        for line in sys.stdin:
            with open(out, "a") as f:
                f.write(line)
        """.write(to: home.appendingPathComponent("remote-board.py"), atomically: true, encoding: .utf8)
        if hasSavedAlias { try PeerSelfAlias.write("楼下那台", home: home) }
        let expected = hasSavedAlias ? "楼下那台" : "同事"
        let boards = RemoteBoards(env: env, bridge: WebBridge(env: env), defaults: defaults)
        defer { boards.stopAll() }
        boards.handle("remoteConnect", ["host": "desk"])
        var lookups = 0
        PeerSelfAlias.$computerName.withValue({
            lookups += 1
            return "Fixture Mac"
        }) {
            boards.handle("remoteAnnounce", ["host": "desk"])
            boards.handle("remoteSay", ["host": "desk", "member": "crew", "text": "你好", "request": "r1"])
        }
        #expect(lookups == 0)
        let sent = home.appendingPathComponent("sent.jsonl")
        var lines: [[String: Any]] = []
        let limit = Date().addingTimeInterval(10)
        while lines.count < 2 && Date() < limit {
            try await Task.sleep(for: .milliseconds(20))
            lines = ((try? String(contentsOf: sent, encoding: .utf8)) ?? "").split(separator: "\n")
                .compactMap { try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any] }
        }
        try #require(lines.count == 2)
        let announcedExpected = (lines[0]["announce"] as? [String: Any])?["alias"] as? String == expected
        #expect(announcedExpected)
        let send = try #require(lines[1]["send"] as? [String: Any])
        let sentExpected = send["alias"] as? String == expected
        #expect(sentExpected)
        #expect(send["member"] as? String == "crew" && send["text"] as? String == "你好")
        let raw = try String(contentsOf: sent, encoding: .utf8)
        #expect(!raw.contains("卡片上的叫法"), "the card's name never goes out")
    }
}
