import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite @MainActor
struct AnswerCopyTests {
    @MainActor private struct Journal {
        let env: FleetEnv
        var home: URL { env.fleetHome }
        var folder: URL { home.appendingPathComponent("captain-secretary/inbox-cc") }

        init() throws {
            let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
            env = try FleetEnv.load(["FLEET_HOME":home.path, "FLEET_SCRIPTS_DIR":home.path, "FLEET_TMUX":"/bin/sh"])
            let roster = #"""
            {
              "lead":{"name":"库存舰长","backend":"tmux"},
              "sec":{"name":"书记","role":"secretary","backend":"tmux"},
              "parent":{"role":"captain","backend":"tmux"},
              "worker":{"role":"crew","captain":"parent","backend":"tmux"},
              "alone":{"role":"crew","backend":"tmux"},
              "lost":{"role":"crew","captain":"gone","backend":"tmux"},
              "peer":{"role":"crew","captain":"worker","backend":"tmux"}
            }
            """#
            try Data(roster.utf8).write(to: env.fleetTable)
            let script = """
            echo "$2" >> "$FLEET_HOME/windows"
            if test -f "$FLEET_HOME/$2.result"; then cat "$FLEET_HOME/$2.result"; else echo DELIVERED; fi
            """
            try Data(script.utf8).write(to: home.appendingPathComponent("send-to-tmux.sh"))
        }
        func cleanup() { try? FileManager.default.removeItem(at: home) }
        func windows() throws -> [String] {
            try String(contentsOf: home.appendingPathComponent("windows"), encoding: .utf8)
                .components(separatedBy: .newlines).filter { !$0.isEmpty }
        }
        func rows() throws -> [[String: Any]] {
            let data = try Data(contentsOf: home.appendingPathComponent("matters/owner.jsonl"))
            return try data.split(separator: 10).map { try #require(JSONSerialization.jsonObject(with: $0) as? [String: Any]) }
        }
        func answer(_ key: String, previous: String = "", copy: Bool = true) async -> Bool {
            let body: [String: Any] = ["id":"stock", "member":key, "text":"第一批", "message":"【负责人答】先核哪批？ → 第一批",
                                       "previous":previous, "retry":!previous.isEmpty]
            return await withCheckedContinuation { continuation in
                MatterJournal.perform(body, env: env, copyToSecretary: copy, completed: { continuation.resume(returning: $0) }, refresh: { _ in })
            }
        }
    }

    @Test func existingCrewQuestionSendsOnlyToCaptain() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        #expect(await j.answer("worker"))
        #expect(try j.windows() == ["parent"])
        let rows = try j.rows()
        #expect(rows.first?["asker"] as? String == "worker")
        #expect(rows.first?["targets"] as? [String:String] == ["parent":"unconfirmed"])
        #expect(rows.last?["target"] as? String == "parent")
        #expect(rows.last?["status"] as? String == "delivered")
        #expect(!FileManager.default.fileExists(atPath: j.folder.path))
    }

    @Test(arguments: ["alone", "lost", "peer"])
    func crewWithoutRegisteredLeadKeepsAnswerInJournal(key: String) async throws {
        let j = try Journal()
        defer { j.cleanup() }
        #expect(await j.answer(key))
        let rows = try j.rows()
        #expect(rows.count == 1)
        #expect(rows.first?["text"] as? String == "第一批")
        #expect(rows.first?["targets"] as? [String:String] == [:])
        #expect(!FileManager.default.fileExists(atPath: j.home.appendingPathComponent("windows").path))
        #expect(!FileManager.default.fileExists(atPath: j.folder.path))
    }

    @Test func retryOldCrewReceiptNeverSendsToCrewOrFallsBackToSecretary() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        let folder = j.home.appendingPathComponent("matters")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let old = #"{"kind":"answer","id":"stock","asker":"worker","text":"第一批","token":"old","targets":{"worker":"failed"}}"#
        try Data((old + "\n").utf8).write(to: folder.appendingPathComponent("owner.jsonl"))
        try Data("FAILED".utf8).write(to: j.home.appendingPathComponent("parent.result"))
        #expect(await !j.answer("worker", previous: "old"))
        #expect(try j.windows() == ["parent"])
        let token = try #require(j.rows().last?["token"] as? String)
        try Data("DELIVERED".utf8).write(to: j.home.appendingPathComponent("parent.result"))
        #expect(await j.answer("worker", previous: token))
        #expect(try j.windows() == ["parent", "parent"])
        #expect(!FileManager.default.fileExists(atPath: j.folder.path))
    }

    @Test(arguments: ["worker", "alone"])
    func crewSupplementUsesTheSameDestinationAsTheJournal(key: String) async throws {
        let j = try Journal()
        defer { j.cleanup() }
        let body = ["id":"stock", "member":key, "text":"第一批", "message":"【负责人答】核哪批 → 第一批"]
        var sent: [String] = []
        let saved: Bool = await withCheckedContinuation { done in
            MatterJournal.perform(body, env: j.env, deliverSupplement: { recipient in
                sent.append(recipient)
                return "queued"
            }, completed: { done.resume(returning: $0) }, refresh: { _ in })
        }
        #expect(saved)
        #expect(sent == (key == "worker" ? ["parent"] : []))
        let rows = try j.rows()
        #expect(rows.count == 1)
        #expect(rows.first?["targets"] as? [String:String] == (key == "worker" ? ["parent":"queued"] : [:]))
        #expect(!FileManager.default.fileExists(atPath: j.home.appendingPathComponent("windows").path))
    }

    @Test(arguments:["starfix/sf-win-addr","report/win-host","terminal-test"]) func supplementRecordsDeliveredTextOnce(id:String) async throws {
        let j = try Journal()
        defer { j.cleanup() }
        let raw = "  补上记录\n请保留空格  "
        let message = "【负责人答】核对哪项？ → " + raw
        let body: [String:Any] = ["id":id,"member":"lead","text":raw,"message":message,"question":"核对哪项？"]
        var deliveries = 0
        func submit(_ status:String) async -> Bool {
            await withCheckedContinuation { done in
                MatterJournal.perform(body,env:j.env,deliverSupplement:{ _ in
                    deliveries += 1
                    return status
                },completed:{done.resume(returning:$0)},refresh:{ _ in })
            }
        }
        #expect(await !submit("failed"))
        #expect(try j.rows().isEmpty)
        #expect(await submit("queued"))
        #expect(await !submit("queued"))
        let answers = try j.rows().filter { $0["kind"] as? String == "answer" }
        #expect(deliveries == 2 && answers.count == 1)
        #expect(answers.first?["text"] as? String == raw && answers.first?["message"] as? String == message)
        #expect((answers.first?["targets"] as? [String:String])?["lead"] == "queued")
    }

    @Test func secretaryAsks() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        #expect(await j.answer("sec"))
        #expect(try j.windows() == ["sec"])
        #expect(!FileManager.default.fileExists(atPath: j.folder.path))
    }

    @Test(arguments: ["DELIVERED", "QUEUED", "UNCONFIRMED", "FAILED"])
    func memberAsks(result: String) async throws {
        let j = try Journal()
        defer { j.cleanup() }
        try Data(result.utf8).write(to: j.home.appendingPathComponent("lead.result"))
        let success = result == "DELIVERED" || result == "QUEUED"
        #expect(await j.answer("lead") == success)
        let windows = try j.windows()
        #expect(windows == (result == "FAILED" ? ["lead", "sec"] : ["lead"]))
        let rows = try j.rows()
        #expect(rows.contains { $0["target"] as? String == AnswerCopy.target && $0["status"] as? String == "filed" })
        let file = try #require(FileManager.default.contentsOfDirectory(at: j.folder, includingPropertiesForKeys: nil).first)
        let content = try String(contentsOf: file, encoding: .utf8)
        let label = ["DELIVERED":"送到", "QUEUED":"排队", "FAILED":"失败", "UNCONFIRMED":"送达未确认"][result]!
        #expect(content.contains("库存舰长（lead）· 先核哪批？ → 第一批 · " + label))
        let token = try #require(rows.first?["token"] as? String)
        try Data("DELIVERED".utf8).write(to: j.home.appendingPathComponent("lead.result"))
        #expect(await j.answer("lead", previous: token) == !success)
        #expect(try j.windows() == windows + (success ? [] : ["lead"]))
        #expect(try String(contentsOf: file, encoding: .utf8) == content)
    }

    @Test func disabledCopySendsOnlyToAskerAndKeepsThatChoiceOnRetry() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        try Data("FAILED".utf8).write(to: j.home.appendingPathComponent("lead.result"))
        #expect(await !j.answer("lead", copy: false))
        #expect(try j.windows() == ["lead"])
        let token = try #require(j.rows().first?["token"] as? String)
        try Data("DELIVERED".utf8).write(to: j.home.appendingPathComponent("lead.result"))
        #expect(await j.answer("lead", previous: token, copy: true))
        #expect(try j.windows() == ["lead", "lead"])
        #expect(!FileManager.default.fileExists(atPath: j.folder.path))
    }

    @Test func retryOnlyMissingFile() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        let obstacle = j.folder.deletingLastPathComponent()
        try Data().write(to: obstacle)
        #expect(await !j.answer("lead"))
        let token = try #require(j.rows().first?["token"] as? String)
        try FileManager.default.removeItem(at: obstacle)
        #expect(await j.answer("lead", previous: token))
        #expect(try j.windows() == ["lead"])
    }

    @Test func oldPendingSecretaryCopyUsesFileAfterRosterChange() async throws {
        let j = try Journal()
        defer { j.cleanup() }
        let directory = j.home.appendingPathComponent("matters")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let old: [String: Any] = ["kind":"answer", "id":"stock", "token":"old", "text":"第一批",
                                  "targets":["lead":"delivered", "former-secretary":"unconfirmed"]]
        var row = try JSONSerialization.data(withJSONObject: old)
        row.append(10)
        try row.write(to: directory.appendingPathComponent("owner.jsonl"))
        #expect(await j.answer("lead", previous: "old"))
        #expect(!FileManager.default.fileExists(atPath: j.home.appendingPathComponent("windows").path))
        #expect(try j.rows().last?["status"] as? String == "filed")
    }

    @Test func singaporeMidnightAppendAndReplay() throws {
        let j = try Journal()
        defer { j.cleanup() }
        let id = UUID()
        func append(_ seconds: TimeInterval, _ key: UUID, retry: Bool = false) throws {
            try AnswerCopy.append(home: j.home, at: Date(timeIntervalSinceReferenceDate: seconds), copyID: key, retry: retry,
                                  name: "舰长", key: "lead", question: "先核\n哪批？", answer: "第一\r\n批", outcome: "queued")
        }
        let midnight = 16.0 * 3600
        try append(midnight - 60, id)
        try append(midnight - 60, id, retry: true)
        try append(midnight - 1, UUID())
        try append(midnight, UUID())
        let day1 = try String(contentsOf: j.folder.appendingPathComponent("FLEET-ANSWERS-0101.md"), encoding: .utf8)
        let day2 = try String(contentsOf: j.folder.appendingPathComponent("FLEET-ANSWERS-0102.md"), encoding: .utf8)
        #expect(day1.split(separator: "\n").count == 3)
        #expect(day1.components(separatedBy: "- 23:59").count == 3)
        #expect(day2.split(separator: "\n").count == 2)
        #expect(day2.contains("00:00 · 舰长（lead）· 先核 哪批？ → 第一 批 · 排队"))
    }
}
