import AppKit
import Foundation
import Testing
import WebKit
import FleetCore
@testable import FleetApp

@Suite(.serialized) @MainActor
struct MatterAnswerReliabilityTests {
    private static let sampleTitle = "入口先走哪一条路？"
    private static let sampleOptions = [
        "先试方案甲，不抢屏幕",
        "先试方案乙，最快能用",
        "两条都试",
    ]

    private static func jsonLiteral(_ value: Any) throws -> String {
        let data = try JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed])
        return String(decoding: data, as: UTF8.self)
    }

    private static func makeIsolatedEnv(vendor: String = "Claude") throws -> (URL, FleetEnv, URL) {
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("fleet-reliability-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root.appendingPathComponent("matters"), withIntermediateDirectories: true)
        let scriptsDir = root.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scriptsDir, withIntermediateDirectories: true)
        let sendScript = """
        #!/bin/bash
        printf '%s\\n' "$@" >> "$FLEET_HOME/sent.log"
        if test -f "$FLEET_HOME/send.result"; then
          cat "$FLEET_HOME/send.result"
        else
          echo DELIVERED
        fi
        """
        let sendPath = scriptsDir.appendingPathComponent("send-to-tmux.sh")
        try Data(sendScript.utf8).write(to: sendPath)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: sendPath.path)
        let roster: [String: Any] = [
            "lead": ["name": "路线舰长", "role": "captain", "main": true, "backend": "tmux", "vendor": vendor],
            "sec": ["name": "书记", "role": "secretary", "backend": "tmux", "vendor": "Claude"],
        ]
        try JSONSerialization.data(withJSONObject: roster).write(to: root.appendingPathComponent("fleet-table.json"))
        let askRow: [String: Any] = [
            "kind": "ask",
            "id": "route-choice",
            "title": sampleTitle,
            "options": sampleOptions,
            "detail": "先确认主线再继续。",
            "recommend": "推荐先试方案甲",
            "at": ISO8601DateFormatter().string(from: Date()),
        ]
        var line = try JSONSerialization.data(withJSONObject: askRow)
        line.append(10)
        try line.write(to: root.appendingPathComponent("matters/lead.jsonl"))
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": scriptsDir.path,
            "FLEET_TMUX": "/bin/sh",
        ])
        return (root, env, repo.appendingPathComponent("scripts"))
    }

    private static func readOwnerRows(_ root: URL) -> [[String: Any]] {
        let path = root.appendingPathComponent("matters/owner.jsonl")
        guard let data = try? Data(contentsOf: path) else { return [] }
        return data.split(separator: 10).compactMap { try? JSONSerialization.jsonObject(with: Data($0)) as? [String: Any] }
    }

    private static func boardJSON(root: URL, repoScripts: URL) throws -> Data {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [
            "-c",
            """
            import json, sys, time
            sys.path.insert(0, sys.argv[1])
            import board
            root = sys.argv[2]
            payload = board.build_board(root, root + '/task-activator.json', root + '/fleet-snapshot.txt', root + '/steward/data/status.json', now=time.time(), demo=False)
            print(json.dumps(payload, ensure_ascii=False))
            """,
            repoScripts.appendingPathComponent("fleet-board").path,
            root.path,
        ]
        let pipe = Pipe()
        proc.standardOutput = pipe
        try proc.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        return data
    }

    @Test func matterJournalPreservesSaveFailureNoticeAndRejectsInvalidInput() async throws {
        let (root, env, _) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        try Data("{\"kind\":\"ack\"".utf8).write(to: root.appendingPathComponent("matters/owner.jsonl"))

        var notices: [String] = []
        let outcome: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterAnswer", "id": "lead/route-choice", "member": "lead",
                 "text": Self.sampleOptions[0], "message": "【负责人答】" + Self.sampleTitle + " → " + Self.sampleOptions[0]],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { notices.append($0) }
            )
        }
        #expect(outcome == .saveFailed)
        #expect(notices.last == "没答上，请再试")

        var badNotices: [String] = []
        let badOutcome: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterAnswer", "id": "", "member": "lead", "text": "a", "message": "b"],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { badNotices.append($0) }
            )
        }
        #expect(badOutcome == .saveFailed)
        #expect(badNotices.last == "没答上，请再试")
    }

    @Test func matterDismissRecordsClosedByOwnerHandlesFailureAndAllowsLaterAnswer() async throws {
        let (root, env, _) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }

        // 1. Write failure reports "没关上，请再试" and does not wipe the notice.
        let ownerPath = root.appendingPathComponent("matters/owner.jsonl")
        try Data("{broken".utf8).write(to: ownerPath)
        var failNotices: [String] = []
        let failed: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterDismiss", "id": "lead/route-choice"],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { failNotices.append($0) }
            )
        }
        #expect(failed == .saveFailed)
        #expect(failNotices.last == "没关上，请再试")

        // 2. Clean journal records kind=dismiss and repeats idempotently.
        try FileManager.default.removeItem(at: ownerPath)
        var okNotices: [String] = []
        let dismissed: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterDismiss", "id": "lead/route-choice"],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { okNotices.append($0) }
            )
        }
        #expect(dismissed == .answered)
        #expect(okNotices.last == "")
        let rows = Self.readOwnerRows(root)
        #expect(rows.count == 1)
        #expect(rows[0]["kind"] as? String == "dismiss")
        #expect(rows[0]["id"] as? String == "lead/route-choice")
        #expect(rows[0]["text"] as? String == MatterJournal.dismissedText)
        let dismissToken = try #require(rows[0]["token"] as? String)

        let repeatDismiss: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterDismiss", "id": "lead/route-choice"],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { _ in }
            )
        }
        #expect(repeatDismiss == .answered)
        #expect(Self.readOwnerRows(root).count == 1)

        // 3. Re-answering after dismiss via previous token records a normal answer.
        let answered: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterAnswer", "id": "lead/route-choice", "member": "lead",
                 "text": Self.sampleOptions[0], "message": "【负责人改答案】" + Self.sampleTitle + " → " + Self.sampleOptions[0],
                 "previous": dismissToken],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { _ in }
            )
        }
        #expect(answered == .answered)
        #expect(Self.readOwnerRows(root).contains { $0["kind"] as? String == "answer" && $0["text"] as? String == Self.sampleOptions[0] })

        // 4. Already-delivered answer cannot be overwritten by a stale dismiss.
        var staleNotices: [String] = []
        let staleDismiss: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterDismiss", "id": "lead/route-choice"],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { staleNotices.append($0) }
            )
        }
        #expect(staleDismiss == .unconfirmed)
        #expect(staleNotices.last == "答复已更新，请刷新事项")
    }

    @Test func matterDismissClosesFailedDeliveryQuestion() async throws {
        let (root, env, _) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        try Data("FAILED\n".utf8).write(to: root.appendingPathComponent("send.result"))

        let first: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterAnswer", "id": "lead/route-choice", "member": "lead",
                 "text": Self.sampleOptions[0], "message": "【负责人答】" + Self.sampleTitle + " → " + Self.sampleOptions[0]],
                env: env,
                copyToSecretary: false,
                onOutcome: { done.resume(returning: $0) },
                refresh: { _ in }
            )
        }
        #expect(first == .unconfirmed)
        let answerToken = try #require(Self.readOwnerRows(root).first?["token"] as? String)

        let dismissed: MatterJournal.Outcome = await withCheckedContinuation { done in
            MatterJournal.perform(
                ["type": "matterDismiss", "id": "lead/route-choice", "previous": answerToken],
                env: env,
                onOutcome: { done.resume(returning: $0) },
                refresh: { _ in }
            )
        }
        #expect(dismissed == .answered)
        #expect(Self.readOwnerRows(root).last?["kind"] as? String == "dismiss")
    }

    @Test func codexQueuedWaitSupplementPersistsToOwnerJournalAndReportsWriteFailure() async throws {
        let (root, env, repoScripts) = try Self.makeIsolatedEnv(vendor: "Codex")
        defer { try? FileManager.default.removeItem(at: root) }
        try Data("QUEUED\n".utf8).write(to: root.appendingPathComponent("send.result"))
        let suite = "reliability-codex-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        client.modules.drawer = drawer
        defer { drawer.teardown(); feed.stop(); client.modules.load(reset: true); client.teardown() }

        let boardData = try Self.boardJSON(root: root, repoScripts: repoScripts)
        feed.receiveBoard(boardData)
        var loaded = false
        client.onPageLoaded = { loaded = true }
        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)
        for _ in 0..<100 where !loaded { try await Task.sleep(for: .milliseconds(50)) }

        client.bridge.supplementQuestion = { id, key in
            guard feed.dockQuestionRows().contains(where: {
                $0["id"] as? String == id && $0["member"] as? String == key && $0["unavailable"] as? String == ""
            }) else { return nil }
            return feed.state.questions.first { $0.qid == id }
        }
        var dismissedIDs: [String] = []
        client.bridge.onSupplementAnswered = { dismissedIDs.append($0) }

        let boardStr = try #require(String(data: boardData, encoding: .utf8))
        _ = try await web.evaluateJavaScript("Fleet.receiveBoard(\(boardStr)); true")
        _ = try await web.evaluateJavaScript("FleetClient.dockQuestionRows(\(try Self.jsonLiteral(feed.dockQuestionRows()))); true")
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'lead',name:'路线舰长'}); true")

        // First: corrupt owner.jsonl -> must report answer-save-failed without delivering or dismissing.
        let ownerPath = root.appendingPathComponent("matters/owner.jsonl")
        try Data("{corrupt".utf8).write(to: ownerPath)
        let qid = "matter:lead/route-choice"
        let rawAnswer = "先试方案甲"
        let quoted = "关于你提的『\(Self.sampleTitle)』（\(qid)）：\(rawAnswer)"
        _ = try await web.evaluateJavaScript("""
            window.__testResults = [];
            const orig = window.__onFleetDeliveryResult;
            window.__onFleetDeliveryResult = function(id, status, qf) {
              window.__testResults.push({id, status, qf});
              return orig.apply(this, arguments);
            };
            window.webkit.messageHandlers.fleet.postMessage({
              type: 'say', id: 'say-codex-fail', to: 'lead',
              text: \(try Self.jsonLiteral(quoted)),
              plainText: \(try Self.jsonLiteral(quoted)),
              questionID: \(try Self.jsonLiteral(qid)),
              answerText: \(try Self.jsonLiteral(rawAnswer))
            });
            true
            """)
        for _ in 0..<80 {
            if (try await web.evaluateJavaScript("window.__testResults.length") as? Int ?? 0) >= 1 { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let firstStatus = try await web.evaluateJavaScript("window.__testResults[0]?.status") as? String
        #expect(firstStatus == "answer-save-failed")
        #expect(dismissedIDs.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("sent.log").path))

        // Second: clean owner.jsonl -> Codex QUEUED returns queued-wait AND persists targets.lead == "queued".
        try FileManager.default.removeItem(at: ownerPath)
        _ = try await web.evaluateJavaScript("""
            window.webkit.messageHandlers.fleet.postMessage({
              type: 'say', id: 'say-codex-ok', to: 'lead',
              text: \(try Self.jsonLiteral(quoted)),
              plainText: \(try Self.jsonLiteral(quoted)),
              questionID: \(try Self.jsonLiteral(qid)),
              answerText: \(try Self.jsonLiteral(rawAnswer))
            });
            true
            """)
        for _ in 0..<80 {
            if (try await web.evaluateJavaScript("window.__testResults.length") as? Int ?? 0) >= 2 { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let secondStatus = try await web.evaluateJavaScript("window.__testResults[1]?.status") as? String
        #expect(secondStatus == "queued-wait")
        #expect(dismissedIDs == [qid])
        let saved = try #require(Self.readOwnerRows(root).first { $0["kind"] as? String == "answer" })
        #expect(saved["text"] as? String == rawAnswer)
        #expect((saved["targets"] as? [String: String])?["lead"] == "queued")
    }

    @Test func customAnswerModalProtectsOrbAndFeedReportsSaveFailureAndDismiss() async throws {
        let (root, env, repoScripts) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        defer { TerminalAnswerInput.prompt = nil }

        let feed = FleetFeed(env: env)
        let boardData = try Self.boardJSON(root: root, repoScripts: repoScripts)
        feed.receiveBoard(boardData)
        let question = try #require(feed.state.questions.first { $0.qid == "matter:lead/route-choice" })
        let other = try #require(question.options.first { $0.value == "other" })

        var sawModalActive = false
        TerminalAnswerInput.prompt = { _, _ in
            sawModalActive = TerminalAnswerInput.modalActive
            return "自定义回答"
        }
        let customOutcome = await feed.answer(question, option: other)
        #expect(sawModalActive)
        #expect(!TerminalAnswerInput.modalActive)
        #expect(customOutcome == .answered)
        #expect(Self.readOwnerRows(root).first?["text"] as? String == "自定义回答")

        // Corrupt journal -> Feed.answer and Feed.dismissMatter return .saveFailed.
        try Data("{bad".utf8).write(to: root.appendingPathComponent("matters/owner.jsonl"))
        let firstOpt = try #require(question.options.first)
        #expect(await feed.answer(question, option: firstOpt) == .saveFailed)
        #expect(await feed.dismissMatter(question) == .saveFailed)
    }

    @Test func railEventCardShowsSaveFailureAndSupportsMatterDismiss() async throws {
        let (root, env, repoScripts) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }

        let feed = FleetFeed(env: env)
        feed.islandDraws = false
        let drawer = MemberDrawer(env: env, feed: feed)
        defer { drawer.teardown(); feed.stop() }
        drawer.show()
        feed.receiveBoard(try JSONSerialization.data(withJSONObject: ["questions": [], "matters": ["questions": [], "alerts": []]]))
        feed.receiveBoard(try Self.boardJSON(root: root, repoScripts: repoScripts))
        let visible = NSApp.windows.compactMap { $0 as? RailEventCard }.first(where: \.isVisible)
        let card = try #require(visible)
        let option = try #require(card.question?.options.first)

        // Write failure shows "没答上，请再试".
        let ownerPath = root.appendingPathComponent("matters/owner.jsonl")
        try Data("{bad".utf8).write(to: ownerPath)
        card.choose(option)
        card.confirm()
        for _ in 0..<60 where card.phase != .failed { try await Task.sleep(for: .milliseconds(25)) }
        #expect(card.phase == .failed)
        #expect(card.failureReason == "没答上，请再试")

        // Fresh feed with clean journal: dismiss from RailEventCard writes kind=dismiss and clears feed.
        try FileManager.default.removeItem(at: ownerPath)
        let feed2 = FleetFeed(env: env)
        feed2.islandDraws = false
        let drawer2 = MemberDrawer(env: env, feed: feed2)
        defer { drawer2.teardown(); feed2.stop() }
        drawer2.show()
        feed2.receiveBoard(try JSONSerialization.data(withJSONObject: ["questions": [], "matters": ["questions": [], "alerts": []]]))
        feed2.receiveBoard(try Self.boardJSON(root: root, repoScripts: repoScripts))
        let nextVisible = NSApp.windows.compactMap { $0 as? RailEventCard }.first(where: { $0 !== card && $0.isVisible })
        let dismissCard = try #require(nextVisible)
        dismissCard.dismissMatter()
        for _ in 0..<60 where dismissCard.phase != .answered { try await Task.sleep(for: .milliseconds(25)) }
        #expect(dismissCard.phase == .answered)
        #expect(dismissCard.doneText == MatterJournal.dismissedText)
        #expect(Self.readOwnerRows(root).last?["kind"] as? String == "dismiss")
        #expect(feed2.state.questions.isEmpty)
    }

    @Test func pulseAskingOpensMattersWhenDockedAndMatterDismissSettles() async throws {
        let (root, env, repoScripts) = try Self.makeIsolatedEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        let suite = "reliability-pulse-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        client.modules.drawer = drawer
        defer { drawer.teardown(); feed.stop(); client.modules.load(reset: true); client.teardown() }

        let boardData = try Self.boardJSON(root: root, repoScripts: repoScripts)
        feed.receiveBoard(boardData)
        var settled: [String] = []
        client.bridge.onMatterSettled = { settled.append($0) }
        var loaded = false
        client.onPageLoaded = { loaded = true }
        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)
        for _ in 0..<100 where !loaded { try await Task.sleep(for: .milliseconds(50)) }

        let boardStr = try #require(String(data: boardData, encoding: .utf8))
        _ = try await web.evaluateJavaScript("Fleet.receiveBoard(\(boardStr)); true")
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'sec',name:'书记'}); true")
        _ = try await web.evaluateJavaScript("document.querySelector('#pulse [data-jump=\"asking\"]')?.click(); true")
        let matterVisible = try await web.evaluateJavaScript("!document.getElementById('matterPane').hidden") as? Bool
        #expect(matterVisible == true)

        _ = try await web.evaluateJavaScript("document.querySelector('#matterPage [data-question=\"lead/route-choice\"] .matter-dismiss')?.click(); true")
        for _ in 0..<80 {
            if !settled.isEmpty { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        #expect(settled == ["matter:lead/route-choice"])
        #expect(Self.readOwnerRows(root).last?["kind"] as? String == "dismiss")
    }
}
