import FleetCore
import Foundation
import Testing
@testable import FleetApp

@Suite(": Custom Board Answer & Island Scroll", .serialized) @MainActor
struct QuestionAnswerAndIslandScrollTests {
    private func makeTestEnv() throws -> (FleetEnv, URL) {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("bug15-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let scripts = root.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        let env = FleetEnv(
            fleetHome: root,
            scriptsDir: scripts,
            askInbox: root.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: root.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: root.appendingPathComponent("fleet-table.json"),
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil,
            boardDemo: true
        )
        return (env, root)
    }

    @Test("Board question 'other' option writes custom user input to AskInbox instead of literal 'other'")
    func customOtherAnswerPersistsUserText() async throws {
        let (env, root) = try makeTestEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        defer { TerminalAnswerInput.prompt = nil }

        let boardPayload: [String: Any] = [
            "members": [],
            "questions": [
                [
                    "qid": "ask-42",
                    "source": "matter",
                    "asker_key": "cap-1",
                    "question": "发布节奏怎么定？",
                    "unanswered": true,
                    "options": ["今天发", "明天发"],
                ],
            ],
        ]
        let boardData = try JSONSerialization.data(withJSONObject: boardPayload)
        let feed = FleetFeed(env: env)
        feed.receiveBoard(boardData)
        let question = try #require(feed.state.questions.first { $0.qid == "ask-42" })
        let otherOption = try #require(question.options.first { $0.value == "other" })

        TerminalAnswerInput.prompt = { _, _ in nil }
        let cancelled = await feed.answer(question, option: otherOption)
        #expect(cancelled == .cancelled)
        #expect(!FileManager.default.fileExists(atPath: env.askInbox.path))

        TerminalAnswerInput.prompt = { _, _ in "改到明早十点发" }
        let outcome = await feed.answer(question, option: otherOption)
        #expect(outcome == .answered)

        let raw = try String(contentsOf: env.askInbox, encoding: .utf8)
        #expect(raw.contains("改到明早十点发"))
        #expect(!raw.contains("\"answer\":\"other\""))
    }

    @Test("Island expanded body height stays within the 620pt cap so bottom controls scroll instead of clipping")
    func islandExpandedHeightCapsWithinWindow() {
        #expect(IslandView.maxExpandedBodyHeight(panelHeight: 652, topInset: 32) == 600)
        #expect(IslandView.maxExpandedBodyHeight(panelHeight: 420, topInset: 32) == 376)
        #expect(IslandView.maxExpandedBodyHeight(panelHeight: 0, topInset: 10) == 600)
    }
}
