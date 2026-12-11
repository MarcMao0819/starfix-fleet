import AppKit
import CoreGraphics
import FleetCore
import Foundation
import Testing
import WebKit
@testable import FleetApp

@MainActor
@Suite struct PlaneFlightTests {
    @Test func routeLeavesAlongTheHeadingAndStaysInsideItsPanel() {
        let target = CGRect(x: 8, y: 400, width: 40, height: 40)
        let east = PlaneFlight.Route(from: CGPoint(x: 900, y: 300), heading: 0, to: target)
        #expect(east.end == CGPoint(x: 28, y: 420))
        #expect(east.bend1.x > east.start.x && abs(east.bend1.y - east.start.y) < 0.001)       // 先顺着原来的朝向冲出去
        let north = PlaneFlight.Route(from: CGPoint(x: 900, y: 300), heading: 90, to: target)
        #expect(north.bend1.y > north.start.y && abs(north.bend1.x - north.start.x) < 0.001)
        for route in [east, north] {
            for point in [route.start, route.bend1, route.bend2, route.end] { #expect(route.frame.contains(point)) }
            #expect(route.frame.contains(target))                                               // 闪光也画得下
        }
    }

    @Test func flightTimeGrowsWithDistanceWithinLimits() {
        let target = CGRect(x: 0, y: 0, width: 40, height: 40)
        let near = PlaneFlight.Route(from: CGPoint(x: 60, y: 40), heading: 180, to: target)
        let far = PlaneFlight.Route(from: CGPoint(x: 3000, y: 900), heading: 180, to: target)
        #expect(near.seconds == 0.52)
        #expect(far.seconds == 1.15)
        let middle = PlaneFlight.Route(from: CGPoint(x: 720, y: 20), heading: 180, to: target)
        #expect(middle.seconds > near.seconds && middle.seconds < far.seconds)
    }

    @Test("PlaneOverlay 层级高于圆图标且贴近顶部菜单栏不被系统下推，挪动与缩圆图标同步对齐")
    func overlayStaysAboveFloatingAndUnconstrainedNearTopEdge() {
        let lowLevel = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue - 1)
        let overlay = PlaneOverlay(view: WKWebView(frame: .zero), above: lowLevel, behavior: [.canJoinAllSpaces])
        defer { overlay.close() }

        #expect(overlay.level.rawValue > NSWindow.Level.floating.rawValue)

        let visible = NSScreen.main?.visibleFrame ?? CGRect(x: 0, y: 40, width: 1440, height: 860)
        let nearTop = CGRect(x: visible.midX - 240, y: visible.maxY - 120, width: 480, height: 120)
        overlay.place(around: nearTop, visible: true)
        #expect(overlay.frame == nearTop.insetBy(dx: -PlaneOverlay.margin, dy: -PlaneOverlay.margin))
        #expect(overlay.isVisible)

        let moved = CGRect(x: visible.minX + 120, y: visible.minY + 140, width: 480, height: 120)
        overlay.place(around: moved, visible: true)
        #expect(overlay.frame == moved.insetBy(dx: -PlaneOverlay.margin, dy: -PlaneOverlay.margin))

        let orb = CGRect(x: visible.minX + 200, y: visible.maxY - 48, width: 48, height: 48)
        overlay.place(around: orb, visible: true)
        #expect(overlay.frame == orb.insetBy(dx: -PlaneOverlay.margin, dy: -PlaneOverlay.margin))

        overlay.place(around: moved, visible: false)
        #expect(!overlay.isVisible)
    }

    @Test("MemberDrawer 靠边防重叠位移后飞机层同步对齐，且桌面落点与主窗口落点互不串台")
    func drawerAlignsOverlayAfterEdgeShiftAndSeparatesDeskLanding() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("plane-drawer-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        try Data("{}".utf8).write(to: env.fleetTable)

        let suite = "plane-flight-test-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let prefs = DisplayPreferences(defaults)
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: prefs)
        defer { drawer.teardown() }

        let screenRect = CGRect(x: 0, y: 0, width: 1200, height: 800)
        let display = RailDisplay(frame: screenRect, visible: screenRect, id: "test-main")
        let composer = ModulePanel(view: NSView())
        defer { composer.orderOut(nil) }
        composer.constraintDisplays = [display]
        composer.setFrame(CGRect(x: 10, y: 200, width: 460, height: 120), display: false)
        composer.alphaValue = 1
        composer.orderFrontRegardless()

        var surfaces: [String] = []
        drawer.dockAction = { action, payload in
            if action == "planeSurface", let mode = payload["mode"] {
                surfaces.append(mode)
            }
        }
        var tucked = false
        var orbFrame: CGRect?
        drawer.isComposerTucked = { tucked || orbFrame != nil }
        drawer.composerOrbFrame = { orbFrame }
        drawer.shiftComposerGroup = { delta in
            composer.setFrameOrigin(CGPoint(x: composer.frame.minX + delta.x, y: composer.frame.minY + delta.y))
        }

        drawer.dock(to: composer)
        drawer.setDockSide(.left)
        let memberWeb = WKWebView(frame: CGRect(x: 0, y: 0, width: 168, height: 120))
        drawer.dockBar.install(memberWeb)
        drawer.receiveDock(["mode": "members", "membersVisible": true])
        drawer.setPlaneView(WKWebView(frame: .zero))

        // 左侧成员栏会把靠左边缘的输入框往右推，飞机层必须跟推完后的新坐标严格对齐。
        drawer.placeDock()
        #expect(composer.frame.minX > 10)
        #expect(drawer.planeOverlay?.frame == composer.frame.insetBy(dx: -PlaneOverlay.margin, dy: -PlaneOverlay.margin))
        #expect(surfaces.last == "composer")

        // 桌面飞机落到停靠成员栏头像（带 viewportWidth 缩放换算）
        let chip = CGRect(x: 20, y: 12, width: 22, height: 22)
        let deskSpot = drawer.beginPlaneLanding("cap", chip: chip, chipViewportWidth: memberWeb.bounds.width, desk: true)
        #expect(deskSpot != nil)
        if let deskSpot {
            #expect(drawer.frame.contains(CGPoint(x: deskSpot.midX, y: deskSpot.midY)))
        }
        // 主窗口飞机（desk=false）在浮窗模式下绝不能被停靠成员栏或圆图标抢走
        #expect(drawer.beginPlaneLanding("cap", chip: nil, desk: false) == nil)

        // 收起成圆图标：飞机层跟圆图标对齐、同步 orb 状态；仅桌面飞机落圆图标，主窗口飞机不落圆图标
        let orb = CGRect(x: 340, y: 420, width: 48, height: 48)
        orbFrame = orb
        drawer.placeDock()
        #expect(drawer.planeOverlay?.frame == orb.insetBy(dx: -PlaneOverlay.margin, dy: -PlaneOverlay.margin))
        #expect(surfaces.last == "orb")
        #expect(drawer.beginPlaneLanding("cap", chip: nil, desk: true) == orb)
        #expect(drawer.beginPlaneLanding("cap", chip: nil, desk: false) == nil)

        // 贴边收起：飞机层隐藏、同步 tucked 状态
        orbFrame = nil
        tucked = true
        drawer.placeDock()
        #expect(drawer.planeOverlay?.isVisible == false)
        #expect(surfaces.last == "tucked")

        // 退出浮窗模式：释放飞机层、通知 none
        drawer.dock(to: nil)
        #expect(drawer.planeOverlay == nil)
        #expect(surfaces.last == "none")
    }
}
