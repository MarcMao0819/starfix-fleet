import AppKit
import Testing
import FleetCore
@testable import FleetApp

@Suite(.serialized) @MainActor
struct MatterPeekTests {
    private let questionID = "matter:lead/artwork"

    private func environment() throws -> FleetEnv {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        try Data(#"{"lead":{"name":"产品舰长","role":"captain","backend":"tmux"},"crew":{"name":"设计","role":"crew","captain":"lead","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        return env
    }

    private func board(asked: Bool = true, alert: Bool = false, actor: String = "lead", posted: Date = .now) throws -> Data {
        let stamp = posted.formatted(.iso8601.year().month().day().time(includingFractionalSeconds: true).timeZone(separator: .colon))
        let id = actor + "/artwork"
        let row = ["member": actor, "id": id, "at": stamp, "title": "确认样稿"]
        let q: [String: Any] = ["qid": "matter:" + id, "asker_key": actor, "source": "matter",
                                "question": "确认样稿", "options": ["定稿", "初稿"], "unanswered": true]
        return try JSONSerialization.data(withJSONObject: [
            "questions": asked ? [q] : [], "matters": ["questions": [row], "alerts": alert ? [row] : []]
        ])
    }

    @Test(arguments: [0, 59, 180])
    func newQuestionUsesOneSurface(notchWidth: Int) throws {
        let env = try environment()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let feed = FleetFeed(env: env)
        let placement = IslandPlacement(hasNotch: notchWidth > 0, notchWidth: CGFloat(notchWidth),
                                        notchHeight: 40, notchMidX: 700, minWidth: 120)
        let island = IslandModel(feed: feed, placement: placement, style: .wings)
        let drawer = MemberDrawer(env: env, feed: feed)
        defer { drawer.teardown() }
        drawer.show()
        feed.islandDraws = IslandLayout.draws(setting: .auto, placement: placement)
        feed.onEvents = island.enqueue
        feed.onIslandSnapshot = island.reconcile
        feed.receiveBoard(try board(asked: false))
        let data = try board()
        feed.receiveBoard(data)
        let card = NSApp.windows.compactMap { $0 as? RailEventCard }.first(where: \.isVisible)
        if notchWidth == 180 {
            #expect(card == nil)
            #expect(island.toast?.matterID == questionID)
            island.tap()
            #expect(island.question?.qid == questionID)
            let option = try #require(island.question?.options.first)
            island.select(option)
            #expect(island.step == .armed)
        } else {
            #expect(island.toast == nil)
            #expect(card?.question?.qid == questionID)
            let option = try #require(card?.question?.options.first)
            card?.choose(option)
            #expect(card?.selection == option)
        }
        // An answer on the owner page removes even an armed card.
        feed.receiveBoard(try board(asked: false))
        #expect(card?.isVisible != true && island.toast == nil && !island.isOpen)
        feed.receiveBoard(data)
        #expect(card?.isVisible != true && island.toast == nil)
    }

    @Test func hiddenDrawerPresentsCrewQuestionAndReminderWhileRemainingHidden() throws {
        let env = try environment()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let feed = FleetFeed(env: env)
        feed.islandDraws = false
        let drawer = MemberDrawer(env: env, feed: feed)
        defer { drawer.teardown() }
        drawer.show()
        drawer.orderOut(nil)
        feed.receiveBoard(try board(asked: false))
        let data = try board(alert: true, actor: "crew")
        feed.receiveBoard(data)
        let visible = NSApp.windows.compactMap { $0 as? RailEventCard }.first(where: \.isVisible)
        let card = try #require(visible)
        #expect(!drawer.isVisible && card.question?.askerKey == "crew")
        feed.receiveBoard(data)
        card.closeCard()
        #expect(card.question == nil && card.event == .reminder(key: "crew", id: "crew/artwork", text: "确认样稿"))
        card.closeCard()
        feed.receiveBoard(data)
        #expect(!card.isVisible && !drawer.isVisible)
    }

    @Test func islandOpensTheAnnouncedQuestionWhenAnOlderOneIsPending() throws {
        let env = try environment()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let feed = FleetFeed(env: env)
        let placement = IslandPlacement(hasNotch: true, notchWidth: 180, notchHeight: 40, notchMidX: 700, minWidth: 180)
        let island = IslandModel(feed: feed, placement: placement, style: .wings)
        feed.onEvents = island.enqueue
        feed.onIslandSnapshot = island.reconcile
        let history = try board(actor: "crew", posted: .distantPast)
        feed.receiveBoard(history)
        let oldQuestion = try #require((JSONSerialization.jsonObject(with: history) as? [String: Any])?["questions"] as? [[String: Any]])
        let fresh = try board(alert: true)
        var combined = try #require(JSONSerialization.jsonObject(with: fresh) as? [String: Any])
        let newQuestion = try #require(combined["questions"] as? [[String: Any]])
        combined["questions"] = oldQuestion + newQuestion
        feed.receiveBoard(try JSONSerialization.data(withJSONObject: combined))
        #expect(island.toast?.matterID == questionID)
        island.tap()
        #expect(island.question?.qid == questionID)
        island.select(try #require(island.question?.options.first))
        island.back()
        #expect(island.question?.qid == questionID)
        island.close()
        #expect(island.toast?.matterID == "alert:lead/artwork")
        island.tap()
        #expect(!island.isOpen && island.toast == nil)
    }

    @Test func firstPollIncludesNewArrivalsAndSkipsHistory() throws {
        let env = try environment()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        for recent in [false, true] {
            let feed = FleetFeed(env: env)
            var events: [IslandEvent] = []
            feed.onEvents = { events += $0 }
            let data = try board(alert: true, posted: Date().addingTimeInterval(recent ? 1 : -60))
            feed.receiveBoard(data)
            feed.receiveBoard(data)
            #expect(events.compactMap(\.matterID) == (recent ? [questionID, "alert:lead/artwork"] : []))
        }
    }
}
