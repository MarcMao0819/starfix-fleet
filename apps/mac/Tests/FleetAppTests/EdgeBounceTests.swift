import AppKit
import FleetCore
import Testing

@testable import FleetApp

/// Bottom-edge drawer with the system Dock occupying the obscured band.
@Suite(.serialized) @MainActor
struct EdgeBounceTests {
    private final class Pointer { var point = CGPoint.zero }

    private let full = CGRect(x: 0, y: 0, width: 1440, height: 900)
    private var visible: CGRect { CGRect(x: 0, y: 78, width: 1440, height: 798) }
    private var dock: CGRect { CGRect(x: 0, y: 0, width: 1440, height: 78) }

    @Test func bottomDockHoverPopsOnceAcrossHandleSeamAndPanel() async throws {
        let rig = try await tuckedBottom()
        defer { rig.owner.teardown(); rig.prefs.removePersistentDomain(forName: rig.domain) }
        let handle = try #require(rig.edge.handle).frame
        #expect(handle.minX >= visible.minX && handle.maxX <= visible.maxX)
        #expect(handle.minY >= visible.minY && handle.maxY <= visible.maxY)
        #expect(!dock.intersects(handle))
        #expect(rig.panel.frame.maxY <= full.minY + 0.5)
        #expect(!dock.intersects(rig.panel.frame))

        let onHandle = CGPoint(x: handle.midX, y: handle.midY)
        let seam = CGPoint(x: handle.midX, y: visible.minY - 1)
        let moves = [
            onHandle,
            CGPoint(x: handle.midX, y: handle.minY - 1),
            seam,
            CGPoint(x: handle.midX, y: visible.minY + 2),
            CGPoint(x: rig.open.midX, y: rig.open.midY),
            CGPoint(x: handle.maxX - 2, y: handle.midY),
            seam,
            onHandle,
        ]
        var pops = 0
        var collapsed = false
        var opened = false
        for point in moves {
            rig.pointer.point = point
            let start = CACurrentMediaTime()
            while CACurrentMediaTime() - start < 0.55 {
                let wasTucked = rig.edge.tucked
                rig.edge.activity()
                if wasTucked && !rig.edge.tucked {
                    pops += 1
                    opened = true
                }
                if opened && !wasTucked && rig.edge.tucked { collapsed = true }
                try await Task.sleep(for: .milliseconds(40))
            }
        }
        #expect(pops == 1)
        #expect(!collapsed)
        #expect(!rig.edge.tucked)
        #expect(rig.panel.alphaValue > 0.9)
    }

    @Test func drawerStaysAcrossTheSeamAndRetractsOnlyAfterARealExit() async throws {
        let rig = try await tuckedBottom()
        defer { rig.owner.teardown(); rig.prefs.removePersistentDomain(forName: rig.domain) }
        let handle = try #require(rig.edge.handle).frame
        rig.pointer.point = CGPoint(x: handle.midX, y: handle.midY)
        rig.edge.activity()
        #expect(await waitUntil { !rig.edge.tucked && !rig.edge.inTransition && rig.panel.alphaValue > 0.9 })

        // The pixel just outside the visible edge is in the Dock. Holding it there must not retract.
        var collapsed = false
        rig.pointer.point = CGPoint(x: handle.midX, y: visible.minY - 1)
        let seamStart = CACurrentMediaTime()
        while CACurrentMediaTime() - seamStart < 0.5 {
            rig.edge.activity()
            if rig.edge.tucked { collapsed = true }
            try await Task.sleep(for: .milliseconds(30))
        }
        #expect(!collapsed)

        // Step away and come back before the retract delay. Still open.
        rig.pointer.point = CGPoint(x: visible.midX, y: visible.maxY - 20)
        let away = CACurrentMediaTime()
        while CACurrentMediaTime() - away < 0.08 {
            rig.edge.activity()
            if rig.edge.tucked { collapsed = true }
            try await Task.sleep(for: .milliseconds(20))
        }
        rig.pointer.point = CGPoint(x: rig.open.midX, y: rig.open.minY + 8)
        let back = CACurrentMediaTime()
        while CACurrentMediaTime() - back < 0.45 {
            rig.edge.activity()
            if rig.edge.tucked { collapsed = true }
            try await Task.sleep(for: .milliseconds(30))
        }
        #expect(!collapsed)

        rig.pointer.point = CGPoint(x: visible.midX, y: visible.maxY - 20)
        let left = CACurrentMediaTime()
        while CACurrentMediaTime() - left < 0.09 {
            rig.edge.activity()
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(!rig.edge.tucked)
        #expect(await waitUntil { rig.edge.tucked && rig.panel.alphaValue < 0.05 })
    }

    @Test func tuckedGroupClearsTheDockAndTheHandleStaysInTheVisibleArea() {
        let full = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let menu: CGFloat = 24
        let dock: CGFloat = 78
        let setups: [(String, CGRect, SeamDetector.Edge)] = [
            ("底边，坞在底", CGRect(x: 0, y: dock, width: 1440, height: 900 - dock - menu), .bottom),
            ("底边，坞自动隐藏", CGRect(x: 0, y: 0, width: 1440, height: 900 - menu), .bottom),
            ("底边，坞在左", CGRect(x: dock, y: 0, width: 1440 - dock, height: 900 - menu), .bottom),
            ("左边，坞在左", CGRect(x: dock, y: 0, width: 1440 - dock, height: 900 - menu), .left),
            ("左边，坞在底", CGRect(x: 0, y: dock, width: 1440, height: 900 - dock - menu), .left),
            ("右边，坞在底", CGRect(x: 0, y: dock, width: 1440, height: 900 - dock - menu), .right),
            ("上边，坞在底", CGRect(x: 0, y: dock, width: 1440, height: 900 - dock - menu), .top),
        ]
        for (name, visible, edge) in setups {
            let open = parked(CGSize(width: 420, height: 140), on: edge, visible: visible)
            let shift = ComposerScreenEdge.offscreenShift(for: open, on: edge, screen: full)
            let hidden = open.offsetBy(dx: shift.x, dy: shift.y)
            let handle = ComposerScreenEdge.handleFrames(["composer": open], edge: edge, screen: visible)["composer"]
            guard let handle else {
                Issue.record("\(name) 没有把手")
                continue
            }
            let band = obscured(edge, full: full, visible: visible)
            if let band, hidden.intersects(band) || handle.intersects(band) {
                Issue.record("\(name) 藏起 \(hidden) 或把手 \(handle) 压到遮挡带 \(band)")
            }
            switch edge {
            case .bottom: #expect(hidden.maxY <= full.minY)
            case .top: #expect(hidden.minY >= full.maxY)
            case .left: #expect(hidden.maxX <= full.minX)
            case .right: #expect(hidden.minX >= full.maxX)
            }
            #expect(handle.minX >= visible.minX && handle.maxX <= visible.maxX)
            #expect(handle.minY >= visible.minY && handle.maxY <= visible.maxY)
        }
    }

    @Test func hoverCoversTheHandleThePanelAndTheGapBetweenThem() {
        let panel = CGRect(x: 400, y: 220, width: 420, height: 140)
        let handle = CGRect(x: 572, y: 80, width: 76, height: 4)
        let gap = CGPoint(x: handle.midX, y: (handle.maxY + panel.minY) / 2)
        #expect(ComposerScreenEdge.covers(gap, panels: [panel], handle: handle))
        #expect(ComposerScreenEdge.covers(CGPoint(x: handle.midX, y: handle.midY), panels: [panel], handle: handle))
        #expect(ComposerScreenEdge.covers(CGPoint(x: panel.midX, y: panel.midY), panels: [panel], handle: handle))
        #expect(ComposerScreenEdge.covers(CGPoint(x: handle.midX, y: handle.minY - 1), panels: [panel], handle: handle))
        let gone = CGPoint(x: handle.midX, y: handle.minY - ComposerScreenEdge.leaveMargin - 8)
        #expect(!ComposerScreenEdge.covers(gone, panels: [panel], handle: handle))

        let flush = CGRect(x: 510, y: 78, width: 420, height: 140)
        let visible = CGRect(x: 0, y: 78, width: 1440, height: 798)
        let tab = ComposerScreenEdge.handleFrames(["composer": flush], edge: .bottom, screen: visible)["composer"]
        let seam = CGPoint(x: flush.midX, y: visible.minY - 1)
        #expect(ComposerScreenEdge.covers(seam, panels: [flush], handle: tab))
        #expect(!ComposerScreenEdge.covers(CGPoint(x: flush.midX, y: 20), panels: [flush], handle: tab))
    }

    private func obscured(_ edge: SeamDetector.Edge, full: CGRect, visible: CGRect) -> CGRect? {
        switch edge {
        case .bottom where visible.minY > full.minY + 0.5:
            return CGRect(x: full.minX, y: full.minY, width: full.width, height: visible.minY - full.minY)
        case .top where visible.maxY < full.maxY - 0.5:
            return CGRect(x: full.minX, y: visible.maxY, width: full.width, height: full.maxY - visible.maxY)
        case .left where visible.minX > full.minX + 0.5:
            return CGRect(x: full.minX, y: full.minY, width: visible.minX - full.minX, height: full.height)
        case .right where visible.maxX < full.maxX - 0.5:
            return CGRect(x: visible.maxX, y: full.minY, width: full.maxX - visible.maxX, height: full.height)
        default:
            return nil
        }
    }

    private struct Rig {
        let owner: ModuleWindows
        let edge: ComposerScreenEdge
        let panel: ModulePanel
        let pointer: Pointer
        let prefs: UserDefaults
        let domain: String
        let open: CGRect
    }

    private func parked(_ size: CGSize, on edge: SeamDetector.Edge, visible: CGRect) -> CGRect {
        switch edge {
        case .bottom:
            return CGRect(x: visible.midX - size.width / 2, y: visible.minY, width: size.width, height: size.height)
        case .top:
            return CGRect(x: visible.midX - size.width / 2, y: visible.maxY - size.height, width: size.width, height: size.height)
        case .left:
            return CGRect(x: visible.minX, y: visible.midY - size.height / 2, width: size.width, height: size.height)
        case .right:
            return CGRect(x: visible.maxX - size.width, y: visible.midY - size.height / 2, width: size.width, height: size.height)
        }
    }

    private func tuckedBottom() async throws -> Rig {
        let pointer = Pointer()
        pointer.point = CGPoint(x: visible.midX, y: visible.midY)
        let domain = "edge-bounce-" + UUID().uuidString
        let prefs = try #require(UserDefaults(suiteName: domain))
        let screen = RailDisplay(frame: full, visible: visible, id: "main")
        let owner = ModuleWindows(defaults: prefs, displays: { [screen] }, pointer: { pointer.point })
        owner.load()
        let open = CGRect(x: visible.midX - 210, y: visible.minY, width: 420, height: 140)
        let panel = ModulePanel(view: NSView())
        owner.install(panel, id: "tokens", frame: open, name: "tokens")
        panel.setFrame(open, display: true)
        let edge = owner.edgeController(for: "tokens")
        edge.landed()
        try #require(edge.edge == .bottom)
        edge.escape()
        var last = panel.frame
        for _ in 0..<80 {
            try await Task.sleep(for: .milliseconds(30))
            if edge.tucked, panel.alphaValue < 0.05, panel.frame == last { break }
            last = panel.frame
        }
        try #require(edge.tucked && panel.alphaValue < 0.05)
        return Rig(owner: owner, edge: edge, panel: panel, pointer: pointer, prefs: prefs, domain: domain, open: open)
    }

    private func waitUntil(_ ok: @escaping @MainActor () -> Bool, seconds: Double = 1.5) async -> Bool {
        let start = CACurrentMediaTime()
        while !ok() && CACurrentMediaTime() - start < seconds {
            try? await Task.sleep(for: .milliseconds(20))
        }
        return ok()
    }
}
