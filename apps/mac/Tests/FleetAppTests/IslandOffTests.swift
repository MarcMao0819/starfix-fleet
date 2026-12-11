import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite("设置 Dock 答题时灵动岛静音与切回恢复", .serialized)
@MainActor
struct IslandOffTests {
    private func views(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(views)
    }

    private func makeFixture() throws -> (root: URL, env: FleetEnv) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("island-off-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
        ])
        let table = #"""
        {
          "cap": {"name": "主舰长", "role": "captain", "main": true, "backend": "isolated"},
          "crew-a": {"name": "舰员甲", "role": "crew", "captain": "cap", "backend": "isolated"},
          "crew-b": {"name": "舰员乙", "role": "crew", "captain": "cap", "backend": "isolated"}
        }
        """#
        try Data(table.utf8).write(to: env.fleetTable)
        return (root, env)
    }

    private func boardPayload(
        questions: [[String: Any]] = [],
        alerts: [[String: Any]] = [],
        exchanges: [[String: Any]] = []
    ) throws -> Data {
        let stamp = Date().formatted(.iso8601.year().month().day().time(includingFractionalSeconds: true).timeZone(separator: .colon))
        let matterQuestions: [[String: Any]] = questions.compactMap { row in
            guard row["source"] as? String == "matter", let qid = row["qid"] as? String else { return nil }
            let id = String(qid.dropFirst("matter:".count))
            return ["member": row["asker_key"] as? String ?? "cap", "id": id, "at": stamp, "title": row["question"] as? String ?? ""]
        }
        return try JSONSerialization.data(withJSONObject: [
            "members": [
                ["key": "cap", "role": "captain", "name": "主舰长", "live": "busy"],
                ["key": "crew-a", "role": "crew", "name": "舰员甲", "live": "busy"],
                ["key": "crew-b", "role": "crew", "name": "舰员乙", "live": "busy"],
            ],
            "crew": [
                ["role": "舰员甲", "status": "施工中", "task_title": "查刘海占用", "note": "正在核对"],
                ["role": "舰员乙", "status": "施工中", "task_title": "补单测", "note": "正在写用例"],
            ],
            "questions": questions,
            "matters": ["questions": matterQuestions, "alerts": alerts],
            "exchanges": exchanges,
        ])
    }

    private func selectMode(_ mode: IslandSetting, in settings: SettingsController) throws {
        let content = try #require(settings.window.contentView)
        let popup = try #require(views(content).compactMap { $0 as? NSPopUpButton }.first {
            $0.itemArray.contains { ($0.representedObject as? DisplayChoice) == .island(mode) }
        })
        let index = try #require(popup.itemArray.firstIndex { ($0.representedObject as? DisplayChoice) == .island(mode) })
        popup.menu?.performActionForItem(at: index)
    }

    @Test("设置为 Dock 答题时新题、新提醒都不让灵动岛出现")
    func dockModeKeepsIslandHiddenForNewQuestionsAndReminders() throws {
        let (root, env) = try makeFixture()
        defer { try? FileManager.default.removeItem(at: root) }

        let prefs = DisplayEnvironment.preferences
        let domain = DisplayEnvironment.suite
        let savedDomain = domain.flatMap { prefs.defaults.persistentDomain(forName: $0) }
        defer {
            if let domain {
                if let savedDomain { prefs.defaults.setPersistentDomain(savedDomain, forName: domain) }
                else { prefs.defaults.removePersistentDomain(forName: domain) }
            }
        }

        fleetFeatures.island.set(true, in: prefs.defaults)
        fleetFeatures.notifications.set(true, in: prefs.defaults)
        prefs.setVisible(true)
        prefs.setIsland(.on)

        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        let island = IslandPanel(env: env, feed: feed)
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: root.path)
        settings.onDisplayChoice = { choice in
            choice.apply(to: prefs, among: DisplayEnvironment.screens.map(\.display))
            drawer.refreshPreferences()
            island.refreshPreferences()
            drawer.syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode)
            island.syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode)
        }
        defer {
            settings.window.orderOut(nil)
            island.teardown()
            drawer.teardown()
            feed.stop()
        }

        drawer.show()
        island.show()

        let q1: [String: Any] = [
            "qid": "Q-1", "who": "cap", "question": "先查哪条路径？A=先查灵动岛 B=先查状态条", "unanswered": true,
        ]
        feed.receiveBoard(try boardPayload(questions: [q1]))
        #expect(island.isVisible)
        #expect(island.model.active)
        #expect(island.model.mode == .compact)
        #expect(feed.islandDraws)

        // 切到「在成员栏（Dock）答题」（不重启）
        try selectMode(.off, in: settings)
        #expect(prefs.island == .off)
        #expect(!island.isVisible)
        #expect(!island.model.active)
        #expect(island.model.mode == .idle)
        #expect(!feed.islandDraws)

        // 来新题、新事项题、新提醒、新回执，都不让灵动岛出现，全部去成员栏
        let stamp = Date().formatted(.iso8601.year().month().day().time(includingFractionalSeconds: true).timeZone(separator: .colon))
        let q2: [String: Any] = [
            "qid": "Q-2", "who": "cap", "question": "新来的待定题？A=选甲 B=选乙", "unanswered": true,
        ]
        let qMatter: [String: Any] = [
            "qid": "matter:cap/review", "asker_key": "cap", "source": "matter",
            "question": "确认样稿", "options": ["通过", "修改"], "unanswered": true,
        ]
        let alert: [String: Any] = [
            "member": "crew-a", "id": "crew-a/ping", "at": stamp, "title": "新提醒消息",
        ]
        let receipt: [String: Any] = [
            "kind": "receipt", "id": "rcpt-1", "ref": "T-1", "who": "crew-a", "at": Date().timeIntervalSince1970,
        ]
        feed.receiveBoard(try boardPayload(questions: [q1, q2, qMatter], alerts: [alert], exchanges: [receipt]))
        // 直接派发文件交付事件也不得让灵动岛出 toast 或现身
        let delivered = root.appendingPathComponent("reply.md")
        try Data("ok".utf8).write(to: delivered)
        island.model.enqueue([.file(key: "crew-a", path: delivered.path, vendor: "claude")])

        // 即使有外部窗口排序调用或移动模式切换，灵动岛仍不出现
        island.makeKeyAndOrderFront(nil)
        #expect(!island.isVisible)
        island.orderFront(nil)
        #expect(!island.isVisible)
        island.orderFrontRegardless()
        #expect(!island.isVisible)
        island.order(.above, relativeTo: 0)
        #expect(!island.isVisible)
        island.orderBack(nil)
        #expect(!island.isVisible)
        island.show()
        #expect(!island.isVisible)
        island.syncMoveMode(true)
        #expect(!island.isVisible)
        island.syncMoveMode(false)
        #expect(!island.isVisible)

        #expect(!island.isVisible)
        #expect(!island.model.active)
        #expect(island.model.mode == .idle)
        #expect(island.model.toast == nil)
        let cards = NSApp.windows.compactMap { $0 as? RailEventCard }.filter(\.isVisible)
        #expect(!cards.isEmpty)

        // 模拟重启（同一份已持久化 .off 偏好）：新实例启动、来新题新提醒同样不让灵动岛出现
        settings.window.orderOut(nil)
        island.teardown()
        drawer.teardown()
        feed.stop()

        let feed2 = FleetFeed(env: env)
        let drawer2 = MemberDrawer(env: env, feed: feed2)
        let island2 = IslandPanel(env: env, feed: feed2)
        defer {
            island2.teardown()
            drawer2.teardown()
            feed2.stop()
        }
        drawer2.show()
        island2.show()
        feed2.receiveBoard(try boardPayload(questions: [q1]))
        let q3: [String: Any] = [
            "qid": "Q-3", "who": "cap", "question": "重启后的新题？A=行 B=不行", "unanswered": true,
        ]
        let alert2: [String: Any] = [
            "member": "crew-b", "id": "crew-b/ping2", "at": stamp, "title": "重启后的新提醒",
        ]
        feed2.receiveBoard(try boardPayload(questions: [q1, q3], alerts: [alert2]))
        island2.makeKeyAndOrderFront(nil)
        #expect(!island2.isVisible)
        #expect(!island2.model.active)
        #expect(island2.model.mode == .idle)
        #expect(island2.model.toast == nil)
        #expect(!feed2.islandDraws)
        let cards2 = NSApp.windows.compactMap { $0 as? RailEventCard }.filter(\.isVisible)
        #expect(!cards2.isEmpty)
    }

    @Test("切回灵动岛立即恢复")
    func switchingBackToIslandRestoresImmediatelyWithoutRestart() throws {
        let (root, env) = try makeFixture()
        defer { try? FileManager.default.removeItem(at: root) }

        let prefs = DisplayEnvironment.preferences
        let domain = DisplayEnvironment.suite
        let savedDomain = domain.flatMap { prefs.defaults.persistentDomain(forName: $0) }
        defer {
            if let domain {
                if let savedDomain { prefs.defaults.setPersistentDomain(savedDomain, forName: domain) }
                else { prefs.defaults.removePersistentDomain(forName: domain) }
            }
        }

        // 先处于 Dock 答题，且包含用户之前顺手把「灵动岛」功能勾选也关掉的场景
        fleetFeatures.island.set(false, in: prefs.defaults)
        fleetFeatures.notifications.set(true, in: prefs.defaults)
        prefs.setVisible(true)
        prefs.setIsland(.off)

        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        let island = IslandPanel(env: env, feed: feed)
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: root.path)
        settings.onDisplayChoice = { choice in
            choice.apply(to: prefs, among: DisplayEnvironment.screens.map(\.display))
            drawer.refreshPreferences()
            island.refreshPreferences()
            drawer.syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode)
            island.syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode)
        }
        defer {
            settings.window.orderOut(nil)
            island.teardown()
            drawer.teardown()
            feed.stop()
        }

        drawer.show()
        island.show()

        let q1: [String: Any] = [
            "qid": "Q-1", "who": "cap", "question": "已有题目？A=甲 B=乙", "unanswered": true,
        ]
        feed.receiveBoard(try boardPayload(questions: [q1]))
        let qDock: [String: Any] = [
            "qid": "Q-dock", "who": "cap", "question": "Dock 下的新题？A=选甲 B=选乙", "unanswered": true,
        ]
        feed.receiveBoard(try boardPayload(questions: [q1, qDock]))
        #expect(!island.isVisible)
        #expect(!island.model.active)
        #expect(island.model.mode == .idle)
        #expect(!feed.islandDraws)
        let dockCards = NSApp.windows.compactMap { $0 as? RailEventCard }.filter(\.isVisible)
        #expect(!dockCards.isEmpty)

        // 不重启，直接从设置里切回「在灵动岛答题」
        try selectMode(.on, in: settings)
        #expect(prefs.island == .on)
        #expect(fleetFeatures.island.enabled)
        #expect(island.isVisible)
        #expect(island.model.active)
        #expect(feed.islandDraws)
        #expect(island.model.mode == .compact)
        let remainingDockCards = NSApp.windows.compactMap { $0 as? RailEventCard }.filter(\.isVisible)
        #expect(remainingDockCards.isEmpty)

        // 切回后新题和新提醒立即在灵动岛弹出，成员栏不再冒卡
        let stamp = Date().formatted(.iso8601.year().month().day().time(includingFractionalSeconds: true).timeZone(separator: .colon))
        let q2: [String: Any] = [
            "qid": "Q-2", "who": "cap", "question": "切回后的新题？A=好 B=不好", "unanswered": true,
        ]
        let alert: [String: Any] = [
            "member": "crew-a", "id": "crew-a/back", "at": stamp, "title": "切回后的提醒",
        ]
        feed.receiveBoard(try boardPayload(questions: [q1, qDock, q2], alerts: [alert]))
        #expect(island.isVisible)
        #expect(island.model.mode == .toast)
        #expect(island.model.toast != nil)
        let cards = NSApp.windows.compactMap { $0 as? RailEventCard }.filter(\.isVisible)
        #expect(cards.isEmpty)
    }
}
