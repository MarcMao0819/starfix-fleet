import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

@Suite(": Transparent Passthrough", .serialized) @MainActor
struct TransparentPassthroughTests {
    private func makeTestEnv() throws -> (FleetEnv, URL) {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("passthrough-test-\(UUID().uuidString)")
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

    @Test("MemberDrawer RailCanvas passes through transparent band outside rail strip")
    func memberDrawerRailCanvasPassesThroughTransparentBand() throws {
        let (env, root) = try makeTestEnv()
        defer { try? FileManager.default.removeItem(at: root) }

        let feed = FleetFeed(env: env)
        let engine = RailEngine(side: .right)
        engine.setMembers([
            RailMember(key: "cap-1", name: "舰长", isCaptain: true, status: .working),
            RailMember(key: "crew-1", name: "舰员", isCaptain: false, status: .idle),
        ])
        let canvas = RailCanvas(engine: engine, feed: feed)
        canvas.frame = CGRect(x: 0, y: 0, width: 464, height: 600)
        canvas.sync()

        // Closed without visible handle: transparent everywhere.
        #expect(canvas.hitTest(CGPoint(x: 50, y: 300)) == nil)
        #expect(canvas.hitTest(CGPoint(x: 420, y: 300)) == nil)

        // Open on right side: left 270pt transparent band must pass through; right rail hits.
        engine.openImmediately()
        canvas.sync()
        #expect(canvas.hitTest(CGPoint(x: 50, y: 300)) == nil)
        #expect(canvas.hitTest(CGPoint(x: 200, y: 300)) == nil)
        #expect(canvas.hitTest(CGPoint(x: 440, y: 300)) === canvas)

        // Open on left side: right transparent band must pass through; left rail hits.
        let leftEngine = RailEngine(side: .left)
        leftEngine.setMembers([
            RailMember(key: "cap-1", name: "舰长", isCaptain: true, status: .working),
            RailMember(key: "crew-1", name: "舰员", isCaptain: false, status: .idle),
        ])
        let leftCanvas = RailCanvas(engine: leftEngine, feed: feed)
        leftCanvas.frame = CGRect(x: 0, y: 0, width: 464, height: 600)
        leftEngine.openImmediately()
        leftCanvas.sync()
        #expect(leftCanvas.hitTest(CGPoint(x: 400, y: 300)) == nil)
        #expect(leftCanvas.hitTest(CGPoint(x: 30, y: 300)) === leftCanvas)
    }

    @Test("IslandPanel passes through mouse and scroll outside visible island shape")
    func islandPanelPassesThroughTransparentArea() throws {
        let (env, root) = try makeTestEnv()
        defer { try? FileManager.default.removeItem(at: root) }

        let feed = FleetFeed(env: env)
        let panel = IslandPanel(env: env, feed: feed)
        defer { panel.teardown() }

        let panelRect = CGRect(x: 500, y: 300, width: 440, height: 600)
        panel.setFrame(panelRect, display: false)
        panel.model.screenFrame = CGRect(x: 0, y: 0, width: 1440, height: 900)
        panel.model.panelFrame = panelRect
        panel.model.active = true
        panel.model.placement = IslandPlacement(hasNotch: false, notchWidth: 0, notchHeight: 0, notchMidX: 720, minWidth: 140)
        panel.model.isCustomPosition = true

        // Idle mode: empty interactive rect and ignores mouse events everywhere.
        #expect(panel.model.mode == .idle)
        #expect(panel.model.interactiveScreenRect.isEmpty)
        panel.updateMousePassthrough(at: CGPoint(x: 720, y: 880))
        #expect(panel.ignoresMouseEvents)

        // Move mode / compact top pill hits, transparent area below (y=500) passes through.
        panel.model.moveMode = true
        let topPillPoint = CGPoint(x: 720, y: 880)
        let belowTransparentPoint = CGPoint(x: 720, y: 500)
        #expect(panel.model.interactiveScreenRect.contains(topPillPoint))
        #expect(!panel.model.interactiveScreenRect.contains(belowTransparentPoint))

        let localBelow = panel.convertPoint(fromScreen: belowTransparentPoint)
        #expect(panel.contentView?.hitTest(localBelow) == nil)
    }
}
