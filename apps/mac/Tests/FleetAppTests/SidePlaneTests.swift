import AppKit
import FleetCore
import Testing
import SwiftUI
import WebKit
@testable import FleetApp

@MainActor
@Suite(.serialized) struct SidePlaneTests {
    private func fixture() throws -> FleetEnv {
        let parent = ProcessInfo.processInfo.environment["FLEET_HOME"].map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.temporaryDirectory
        let root = parent.appendingPathComponent("side-plane-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path])
    }

    @Test(arguments: [DrawerSide.left, .right])
    func edgeAvatar(side: DrawerSide) async throws {
        let env = try fixture()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let engine = RailEngine(side: side)
        let canvas = RailCanvas(engine: engine, feed: FleetFeed(env: env))
        let window = NSPanel(contentRect: CGRect(x: 120, y: 100, width: 480, height: 240),
                             styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        window.contentView = canvas
        defer { window.orderOut(nil); engine.cancelHover() }
        engine.setMembers([
            RailMember(key: "cap", name: "Captain", isCaptain: true, isMain: true),
            RailMember(key: "dep", name: "Deputy", isCaptain: true, isDeputy: true, captainKey: "cap"),
            RailMember(key: "crew", name: "Crew", isCaptain: false, captainKey: "dep")
        ])
        engine.windowFrame = window.frame
        engine.fakeMouse = CGPoint(x: side == .left ? window.frame.minX + 50 : window.frame.maxX - 50,
                                   y: window.frame.maxY - 90)
        for visible in [["cap", "dep", "crew"], ["cap", "dep"], ["cap"]] {
            let hierarchy: [[String: Any]] = [
                ["key": "cap", "group": "cap", "lead": true, "open": visible.contains("dep"), "visible": true],
                ["key": "dep", "group": "dep", "parent": "cap", "lead": true, "open": visible.contains("crew"), "visible": visible.contains("dep")],
                ["key": "crew", "group": "dep", "parent": "cap", "visible": visible.contains("crew")]
            ]
            engine.syncSidebar(hierarchy)
            canvas.sync()
            window.displayIfNeeded()
            let row = try #require(engine.rows.last)
            let spot = try #require(canvas.openForLanding(on: "crew"))
            let layout = DockLayout.compute(tops: engine.rows.map(\.top), heights: engine.rows.map(\.height),
                                            gap: RailEngine.gap, pitch: engine.pitch,
                                            pointer: 90 - RailEngine.padV,
                                            amp: NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 1)
            let index = engine.rows.count - 1, scale = layout.scales[index]
            let inset = 4 + RailPillLayout(row.member).avatar / 2 + (row.disclosure == nil ? 0 : 22)
            let distance = RailEngine.edgeMargin + row.indent + inset * scale
            let x = side == .left ? window.frame.minX + distance : window.frame.maxX - distance
            let y = window.frame.maxY - RailEngine.padV - row.top - layout.offsets[index] - row.height * scale / 2
            let error = hypot(spot.midX - x, spot.midY - y)
            #expect(error <= 4)
            // Independently sample the drawn hosting layer after the hover spring settles.
            let link = canvas.displayLink(target: engine, selector: #selector(RailEngine.step(_:)))
            for _ in 0..<25 {
                try await Task.sleep(for: .milliseconds(20))
                engine.step(link)
            }
            link.invalidate()
            canvas.apply()
            let host = try #require(canvas.subviews.compactMap { $0 as? NSHostingView<RailPill> }
                .first { $0.rootView.c.name == row.member.name })
            let layer = try #require(host.layer)
            let canvasLayer = try #require(canvas.layer)
            var measured: CGRect?
            let reference = NSHostingView(rootView: RailPill(c: host.rootView.c) { measured = $0 })
            reference.sizingOptions = []
            reference.frame = CGRect(origin: .zero, size: host.bounds.size)
            reference.layoutSubtreeIfNeeded()
            let avatar = try #require(measured)
            let local = CGPoint(x: RailPill.bleed + avatar.midX, y: RailPill.bleed + avatar.midY)
            let drawn = window.convertPoint(toScreen: canvas.convert(canvasLayer.convert(local, from: layer), to: nil))
            let drawnError = hypot(spot.midX - drawn.x, spot.midY - drawn.y)
            print("edge \(side) \(row.id) drawn=\(drawnError) reference=\(error) pt scale=\(scale)")
            #expect(drawnError <= 4)
        }
    }

    @Test(arguments: [DrawerSide.left, .right], [SeamDetector.Edge.left, .right])
    func floatedAvatar(edge: DrawerSide, rail: SeamDetector.Edge) async throws {
        let env = try fixture()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let suite = "plane-matrix-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let preferences = DisplayPreferences(defaults)
        preferences.setSide(edge)
        let drawer = MemberDrawer(env: env, feed: FleetFeed(env: env), preferences: preferences)
        let composer = ModulePanel(view: NSView())
        defer { drawer.teardown(); composer.orderOut(nil) }
        var geometry: [String: Any]?
        drawer.dockAction = { action, payload in
            if action == "planeLayout", let json = payload["geometry"] {
                geometry = (try? JSONSerialization.jsonObject(with: Data(json.utf8))) as? [String: Any]
            }
        }
        composer.setFrame(CGRect(x: 420, y: 100, width: 460, height: 156), display: false)
        composer.orderFrontRegardless()
        var height: CGFloat = 664
        drawer.attachedColumn = { _ in CGRect(x: composer.frame.minX, y: 100, width: 460, height: height) }
        drawer.dock(to: composer)
        drawer.engine.setSide(edge)
        drawer.setDockSide(rail)
        #expect(drawer.engine.side == edge && drawer.dockSide == rail)
        let bar = WKWebView(frame: .zero)
        drawer.dockBar.install(bar)
        drawer.receiveDock(["sidebarRows": [["key": "crew", "name": "Crew", "visible": true]]])
        drawer.receiveDock(["mode": "members", "membersVisible": true])
        drawer.setPlaneView(WKWebView(frame: .zero))
        bar.pageZoom = 1.25
        bar.loadHTMLString("<style>*{box-sizing:border-box}body{margin:0;height:1400px;border:3px solid}i{display:block;margin:130px 0 0 18px;width:24px;height:24px}</style><i></i>", baseURL: nil)
        for _ in 0..<120 {
            if (try? await bar.evaluateJavaScript("!!document.querySelector('i')")) as? Bool == true { break }
            try await Task.sleep(for: .milliseconds(25))
        }
        for h in [664, 677] {
            height = CGFloat(h)
            drawer.placeDock()
            let values = try #require(try await bar.evaluateJavaScript(
                "scrollTo(0,76);var r=document.querySelector('i').getBoundingClientRect();[r.x,r.y,r.width,r.height,innerWidth,scrollY]"
            ) as? [Double])
            #expect(values[5] > 0)
            let chip = CGRect(x: values[0], y: values[1], width: values[2], height: values[3])
            let target = try #require(drawer.beginPlaneLanding("crew", chip: chip, chipViewportWidth: values[4], desk: true))
            let x = drawer.frame.minX + (3+18+12) * bar.pageZoom
            let y = drawer.frame.maxY - (3+130+12-values[5]) * bar.pageZoom
            let error = hypot(target.midX - x, target.midY - y)
            let overlay = try #require(drawer.planeOverlay)
            let members = try #require(geometry?["members"] as? [Double])
            let scale = members[2] / values[4]
            let launchX = overlay.frame.minX + members[0] + chip.midX * scale
            let launchY = overlay.frame.maxY - members[1] - chip.midY * scale
            let launchError = hypot(launchX - x, launchY - y)
            print("float \(rail) / \(edge) height=\(h) launch=\(launchError) landing=\(error) pt")
            #expect(launchError <= 2)
            #expect(error <= 2)
            #expect(drawer.planeOverlay?.frame.contains(CGPoint(x: x, y: y)) == true)
        }
    }
}
