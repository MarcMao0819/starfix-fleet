import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite("原生窗口移动模式、改名与接缝细把手测试")
@MainActor
struct MoveModeAndSeamTests {
    @Test("主窗口在编辑、退出和重新打开移动模式时均能拖动及缩放")
    func mainWindowAlwaysMovesAndResizes() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let client = ClientWindow(env: env)
        defer { client.teardown() }
        for active in [false, true, false] {
            client.setMoveMode(active, language: "zh")
            #expect(client.isMovable && client.styleMask.contains(.resizable))
        }
    }

    @Test("灵动岛在移动模式下空闲也露出胶囊，脱离刘海后使用圆角胶囊形状")
    func islandVisibleInMoveModeAndDetachedPlacement() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        try Data("{}".utf8).write(to: env.fleetTable)
        let feed = FleetFeed(env: env)
        let notchPlacement = IslandPlacement(hasNotch: true, notchWidth: 180, notchHeight: 37, notchMidX: 756, minWidth: 200)
        let model = IslandModel(feed: feed, placement: notchPlacement, style: .wings)

        #expect(model.mode == .idle)
        model.moveMode = true
        #expect(model.mode == .compact)
        #expect(model.effectivePlacement.hasNotch)

        model.moveMode = false
        #expect(model.mode == .idle)
        model.isCustomPosition = true
        #expect(!model.effectivePlacement.hasNotch)
    }

    @Test("接缝边细把手：双屏接缝时停在把手上 80ms 或直接点击即可弹出，移动模式保持常开")
    func seamHandleHoverAndImmediateOpen() async throws {
        let engine = RailEngine(side: .left)
        engine.windowFrame = CGRect(x: 1512, y: 200, width: 460, height: 320)
        engine.setMembers([
            RailMember(key: "cap-1", name: "总舰长", isCaptain: true, isMain: true, status: .working),
            RailMember(key: "cap-2", name: "产品舰长", isCaptain: true, isMain: false, status: .asking, askCount: 1),
        ])
        engine.windowFrame = CGRect(x: 1512, y: 200, width: engine.windowWidth, height: engine.contentHeight)
        engine.setShowsVisibleHandle(true)

        let handle = engine.handleRect(in: engine.windowFrame.size)
        #expect(handle.width == RailEngine.handleWidth)
        #expect(handle.minX == 2)
        #expect(!engine.isOpen)

        // 1. 鼠标落在把手以外的边上（例如顶部空白处）：不误触弹出
        engine.fakeMouse = CGPoint(x: 1518, y: engine.windowFrame.maxY - 6)
        engine.mouseMoved()
        try await Task.sleep(for: .milliseconds(110))
        #expect(!engine.isOpen)

        // 2. 鼠标停在细把手上（不必紧贴 x=1512 滑去左屏）：约 80ms 自动弹出
        engine.fakeMouse = CGPoint(x: 1512 + handle.midX, y: engine.windowFrame.maxY - handle.midY)
        engine.mouseMoved()
        try await Task.sleep(for: .milliseconds(120))
        #expect(engine.isOpen)

        // 3. 收起后点一下细把手：立刻弹出
        engine.close()
        #expect(!engine.isOpen)
        engine.openImmediately()
        #expect(engine.isOpen)

        // 4. 开启移动模式保持展开，退出移动模式自动收起锁住
        engine.close()
        engine.setMoveMode(true)
        #expect(engine.moveMode)
        #expect(engine.isOpen)
        engine.setMoveMode(false)
        #expect(!engine.moveMode)
        #expect(!engine.isOpen)
    }

    @Test("菜单与选项标题统一为 Starfix 与移动模式，新旧锁状态同步")
    func displayChoicesAndStarfixTitles() {
        #expect(DisplayChoice.moveMode.title("zh") == "移动模式")
        #expect(DisplayChoice.moveMode.title("en") == "Move Mode")
        #expect(DisplayChoice.resetAll.title("zh") == "全部位置复位")
        #expect(DisplayChoice.resetAll.title("en") == "Reset All Positions")
        #expect(DisplayChoice.side(.left).title("zh") == "贴屏幕左边")
        #expect(DisplayChoice.side(.right).title("en") == "Attach to Right")

        let suite = "starfix.choice.test.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let prefs = DisplayPreferences(defaults)
        let screens = [
            RailDisplay(frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
                        visible: CGRect(x: 0, y: 40, width: 1512, height: 905), id: "builtin"),
            RailDisplay(frame: CGRect(x: 1512, y: 0, width: 1920, height: 1080),
                        visible: CGRect(x: 1512, y: 0, width: 1920, height: 1055), id: "lg"),
        ]
        #expect(!DisplayChoice.moveMode.selected(in: prefs, among: screens))
        DisplayChoice.moveMode.apply(to: prefs, among: screens)
        #expect(DisplayChoice.moveMode.selected(in: prefs, among: screens))
        #expect(!prefs.locked)

        DisplayChoice.side(.left).apply(to: prefs, among: screens)
        #expect(DisplayChoice.side(.left).selected(in: prefs, among: screens))

        DisplayChoice.resetAll.apply(to: prefs, among: screens)
        #expect(DisplayChoice.side(.right).selected(in: prefs, among: screens))
    }

    @Test(": small modules (<44pt) return home on double-click and .desktop-move shows during move mode")
    func smallModuleDoubleClickReturnsHomeAndMoveButtonVisibleInMoveMode() throws {
        let panel = ModulePanel(view: NSView(frame: CGRect(x: 0, y: 0, width: 120, height: 28)))
        panel.moduleID = "status"
        panel.title = "全队状态"
        panel.setFrame(CGRect(x: 300, y: 300, width: 120, height: 28), display: false)
        panel.editing = true
        var returned = false
        panel.returnHome = { returned = true }

        let grip = try #require(panel.contentView?.subviews.compactMap { $0 as? ModuleGrip }.first)
        let doubleClick = try #require(NSEvent.mouseEvent(
            with: .leftMouseDown,
            location: NSPoint(x: 60, y: 14),
            modifierFlags: [],
            timestamp: 0,
            windowNumber: panel.windowNumber,
            context: nil,
            eventNumber: 0,
            clickCount: 2,
            pressure: 1
        ))
        grip.mouseDown(with: doubleClick)
        #expect(returned)

        let cssURL = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/FleetApp/Resources/web/module-layout.css")
        let css = try String(contentsOf: cssURL, encoding: .utf8)
        #expect(css.contains("body.module-pop[data-module=composer] .desktop-move:not([aria-pressed=\"true\"])"))
    }
}
