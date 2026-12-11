import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

@Suite(": Free-Positioned Dock Accessory Lifecycle", .serialized) @MainActor
struct DockLifecycleTests {
    private func makeTestEnv() throws -> (FleetEnv, URL) {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("bug05-test-\(UUID().uuidString)")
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

    @Test func candidateSelectionKeepsDockDetailOpen() throws {
        let (env, root) = try makeTestEnv()
        defer { try? FileManager.default.removeItem(at: root) }
        let name = "candidate-dock-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let drawer = MemberDrawer(env: env, feed: FleetFeed(env: env), preferences: DisplayPreferences(defaults))
        defer { drawer.teardown() }
        let editor = NSTextView()
        let panel = ModulePanel(view: editor)
        drawer.dock(to: panel)
        var dismissed = 0
        drawer.dockAction = { action, _ in if action == "dismiss" { dismissed += 1 } }
        try #require(panel.makeFirstResponder(editor))
        editor.setMarkedText("候", selectedRange: NSRange(location: 1, length: 0),
                             replacementRange: NSRange(location: NSNotFound, length: 0))
        drawer.dismissDockIfPossible()
        #expect(dismissed == 0)
        editor.unmarkText()
        drawer.dismissDockIfPossible()
        #expect(dismissed == 1)
    }

    @Test("Free-positioned DockedMemberBar hides consistently when composer tucks or collapses to orb")
    func freePositionedMembersBarHidesWhenComposerTucked() throws {
        let (env, root) = try makeTestEnv()
        defer { try? FileManager.default.removeItem(at: root) }

        let domain = "bug05-prefs-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)

        // Save a free position far from composer (>55pt away).
        defaults.set(["members": NSStringFromPoint(CGPoint(x: 900, y: 700))], forKey: MemberDrawer.positionsKey)

        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: prefs)
        defer { drawer.teardown() }

        let composer = ModulePanel(view: NSView(frame: CGRect(x: 0, y: 0, width: 520, height: 120)))
        composer.moduleID = "composer"
        composer.setFrame(CGRect(x: 200, y: 200, width: 520, height: 120), display: false)
        composer.orderFrontRegardless()

        var tucked = false
        drawer.isComposerTucked = { tucked }
        drawer.dock(to: composer)
        #expect(drawer.isFreeFloatingMembers)

        drawer.renderDock()
        #expect(drawer.isVisible)

        // When composer collapses to orb or tucks to edge, free-positioned dock accessories must hide too.
        tucked = true
        drawer.renderDock()
        #expect(!drawer.isVisible)

        // When composer wakes/expands again, the free-positioned dock restores cleanly.
        tucked = false
        drawer.renderDock()
        #expect(drawer.isVisible)
        #expect(drawer.isFreeFloatingMembers)
    }

    @Test(": DemoPill snaps cleanly to nearby floating modules and screen edges")
    func demoPillSnapsToModulesAndScreenEdges() {
        let screens = [
            RailDisplay(
                frame: CGRect(x: 0, y: 0, width: 1440, height: 900),
                visible: CGRect(x: 0, y: 40, width: 1440, height: 835),
                id: "main"
            )
        ]
        let composerFrame = CGRect(x: 420, y: 300, width: 520, height: 120)
        // Drop DemoPill 6pt above composer -> should snap flush (with module gap) onto composer's top edge.
        let nearTop = CGRect(x: 425, y: composerFrame.maxY + 6, width: 244, height: 36)
        let snapped = DemoPill.snappedFrame(nearTop, against: ["composer": composerFrame], screens: screens)
        #expect(abs(snapped.minX - composerFrame.minX) < 1)
        #expect(abs(snapped.minY - (composerFrame.maxY + ModuleAppearance.length("gap"))) < 1)

        // Drop DemoPill partially off-screen -> clamped inside visible screen bounds.
        let offscreen = CGRect(x: 1380, y: 860, width: 244, height: 36)
        let clamped = DemoPill.snappedFrame(offscreen, against: [:], screens: screens)
        #expect(screens[0].visible.contains(clamped))
    }
}
