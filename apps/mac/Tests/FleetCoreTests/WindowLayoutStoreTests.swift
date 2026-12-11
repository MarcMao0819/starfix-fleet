import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("移动模式、抽屉贴屏幕边与多屏接缝测试")
final class WindowLayoutStoreTests {
    private let suite: String
    private let defaults: UserDefaults
    private let store: WindowLayoutStore

    /// 本机典型双屏：内建屏 0..1512 在左，LG 副屏 1512..3432 紧贴在右。
    private let builtin = RailDisplay(
        frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
        visible: CGRect(x: 0, y: 40, width: 1512, height: 905),
        id: "builtin-uuid"
    )
    private let lgRight = RailDisplay(
        frame: CGRect(x: 1512, y: 0, width: 1920, height: 1080),
        visible: CGRect(x: 1512, y: 0, width: 1920, height: 1055),
        id: "lg-uuid"
    )
    private let lgLeft = RailDisplay(
        frame: CGRect(x: -1920, y: 0, width: 1920, height: 1080),
        visible: CGRect(x: -1920, y: 0, width: 1920, height: 1055),
        id: "lg-uuid"
    )
    private let lgAbove = RailDisplay(
        frame: CGRect(x: 0, y: 982, width: 1920, height: 1080),
        visible: CGRect(x: 0, y: 982, width: 1920, height: 1055),
        id: "lg-uuid"
    )
    private let lgBelow = RailDisplay(
        frame: CGRect(x: 0, y: -1080, width: 1920, height: 1080),
        visible: CGRect(x: 0, y: -1080, width: 1920, height: 1055),
        id: "lg-uuid"
    )

    init() {
        suite = "starfix.layout.tests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)!
        store = WindowLayoutStore(defaults)
    }

    deinit {
        defaults.removePersistentDomain(forName: suite)
    }

    @Test("移动模式开关：默认锁住，切换开启可改，退出即重新锁住")
    func moveModeToggleAndLockSync() {
        let prefs = DisplayPreferences(defaults)
        #expect(!store.isMoveMode)
        #expect(store.isLocked)
        #expect(prefs.locked)

        #expect(store.toggleMoveMode() == true)
        #expect(store.isMoveMode)
        #expect(!store.isLocked)
        #expect(!prefs.locked)

        #expect(store.toggleMoveMode() == false)
        #expect(!store.isMoveMode)
        #expect(store.isLocked)
        #expect(prefs.locked)
    }

    @Test("锁住后位置不动：未开移动模式时只记录主窗口")
    func lockedModeBlocksPositionWrites() {
        let screens = [builtin, lgRight]
        let moved = CGRect(x: 1800, y: 200, width: 900, height: 600)
        #expect(store.saveClientFrame(moved, among: screens))
        #expect(!store.recordDrawerDrop(dropPoint: CGPoint(x: 1700, y: 500), dropMaxY: 620,
                                        among: screens))
        #expect(!store.recordIslandDrop(frame: CGRect(x: 2000, y: 960, width: 380, height: 40), among: screens))
        #expect(!store.recordDemoPillDrop(frame: CGRect(x: 1600, y: 900, width: 230, height: 36), among: screens))

        #expect(store.resolvedClientFrame(among: screens) == moved)
        #expect(store.drawerSide(among: screens) == .right)
        #expect(store.islandFrame(size: CGSize(width: 380, height: 40), among: screens) == nil)
        #expect(store.demoPillFrame(size: CGSize(width: 230, height: 36), among: screens) == nil)
    }

    @Test("拖到哪块屏的哪边就停在哪里，主窗口跨屏不会改变栏的位置")
    func drawerStaysAtDropScreenEdge() {
        let screens = [builtin, lgRight]
        store.setMoveMode(true)
        for (x, host, side) in [(1513.0, lgRight, DrawerSide.left), (3420, lgRight, .right),
                                (5, builtin, .left), (1501, builtin, .right)] {
            #expect(store.recordDrawerDrop(dropPoint: CGPoint(x: x, y: 620), dropMaxY: 700, among: screens))
            #expect(store.saveClientFrame(CGRect(x: 200, y: 55, width: 800, height: 500), among: screens))
            #expect(store.drawerSide(among: screens) == side)
            #expect(DisplayPreferences(defaults).screen == host.id)
            #expect(store.drawerTopOffset(among: screens) == host.visible.maxY - 700)
        }
    }

    @Test("已运行过旧版的用户仅迁回屏幕边一次，保留独立主窗口位置")
    func migrateWindowAttachedDrawerOnce() {
        defaults.set(true, forKey: "fleet.layout.migratedV1")
        let screens = [builtin, lgRight]
        let frame = CGRect(x: 180, y: 105, width: 850, height: 620)
        #expect(store.saveClientFrame(frame, among: screens))
        store.migrateLegacyIfNeeded(screens: screens, preferredFallbackID: lgRight.id)
        #expect(store.drawerSide(among: screens) == .left)
        #expect(DisplayPreferences(defaults).screen == lgRight.id)
        #expect(store.resolvedClientFrame(among: screens) == frame)
        store.setDrawerSide(.right, among: screens)
        store.migrateLegacyIfNeeded(screens: screens, preferredFallbackID: builtin.id)
        #expect(store.drawerSide(among: screens) == .right)
        #expect(DisplayPreferences(defaults).screen == lgRight.id)
    }

    @Test("按屏幕布局记忆与全部复位：单双屏各自记住位置，复位后全部回到默认")
    func perTopologyPersistenceAndResetAll() {
        let dual = [builtin, lgRight]
        let single = [builtin]

        store.setMoveMode(true)
        let dualMain = CGRect(x: 1750, y: 160, width: 1200, height: 740)
        #expect(store.saveClientFrame(dualMain, among: dual))
        #expect(store.recordDrawerDrop(dropPoint: CGPoint(x: 1700, y: 500), dropMaxY: 700,
                                       among: dual))
        #expect(store.recordIslandDrop(frame: CGRect(x: 2200, y: 1020, width: 380, height: 42), among: dual))
        #expect(store.recordDemoPillDrop(frame: CGRect(x: 1600, y: 980, width: 230, height: 36), among: dual))

        let singleMain = CGRect(x: 120, y: 90, width: 960, height: 620)
        #expect(store.saveClientFrame(singleMain, among: single))
        store.setDrawerSide(.right, among: single)
        store.setMoveMode(false)

        // 切回双屏：双屏那套布局原封不动回来
        #expect(store.resolvedClientFrame(among: dual) == dualMain)
        #expect(store.drawerSide(among: dual) == .left)
        #expect(store.islandFrame(size: CGSize(width: 380, height: 42), among: dual)?.isCustom == true)
        #expect(store.demoPillFrame(size: CGSize(width: 230, height: 36), among: dual)?.minX == 1600)

        // 切到单屏：单屏布局独立生效
        #expect(store.resolvedClientFrame(among: single) == singleMain)
        #expect(store.drawerSide(among: single) == .right)
        #expect(store.islandFrame(size: CGSize(width: 380, height: 42), among: single) == nil)

        // 全部复位：所有模块回到默认位置
        store.resetAllPositions()
        #expect(store.drawerSide(among: dual) == .right)
        #expect(store.drawerTopOffset(among: dual) == nil)
        #expect(store.islandFrame(size: CGSize(width: 380, height: 42), among: dual) == nil)
        #expect(store.demoPillFrame(size: CGSize(width: 230, height: 36), among: dual) == nil)
        #expect(store.resolvedClientFrame(among: dual) == WindowLayoutStore.defaultClientFrame(in: builtin.visible))
    }

    @Test("旧偏好平滑迁移：已有 fleet.drawer.side / screen / topOffset / locked 自动接过来且不进入未锁状态")
    func legacyPreferencesMigration() {
        let screens = [builtin, lgRight]
        defaults.set("left", forKey: "fleet.drawer.side")
        defaults.set("lg-uuid", forKey: "fleet.drawer.screen")
        defaults.set(84.0, forKey: "fleet.drawer.topOffset")
        defaults.set(false, forKey: "fleet.drawer.locked")

        store.migrateLegacyIfNeeded(screens: screens)

        #expect(!store.isMoveMode)
        #expect(store.isLocked)
        #expect(store.drawerSide(among: screens) == .left)
        #expect(store.drawerTopOffset(among: screens) == 84)
        // 主窗口尚未存拓扑框时，沿用旧偏好里选的 LG 屏幕作为初始落脚屏
        let initialClient = try! #require(store.resolvedClientFrame(among: screens))
        #expect(lgRight.visible.contains(initialClient))
    }

    @Test("双屏左右、上下相邻与接缝边判定：接缝边一律启用看得见的细把手")
    func multiDisplayLeftRightUpDownSeams() {
        // 1. 左右相邻（内建在左 0..1512，LG 在右 1512..3432）
        let lr = [builtin, lgRight]
        #expect(!SeamDetector.isDrawerSeam(hostScreen: builtin, side: .left, among: lr))
        #expect(SeamDetector.isDrawerSeam(hostScreen: builtin, side: .right, among: lr))
        #expect(SeamDetector.isDrawerSeam(hostScreen: lgRight, side: .left, among: lr))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgRight, side: .right, among: lr))

        // 2. 左右反向相邻（LG 在左 -1920..0，内建在右 0..1512）
        let rl = [builtin, lgLeft]
        #expect(SeamDetector.isDrawerSeam(hostScreen: lgLeft, side: .right, among: rl))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgLeft, side: .left, among: rl))
        #expect(SeamDetector.isDrawerSeam(hostScreen: builtin, side: .left, among: rl))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: builtin, side: .right, among: rl))

        // 3. 上下相邻（LG 在上 / 在下）：顶底相接，左右两边都不是接缝
        let tb = [builtin, lgAbove]
        #expect(SeamDetector.isSharedEdge(builtin.frame, edge: .top, among: [lgAbove.frame]))
        #expect(SeamDetector.isSharedEdge(lgAbove.frame, edge: .bottom, among: [builtin.frame]))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: builtin, side: .left, among: tb))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: builtin, side: .right, among: tb))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgAbove, side: .left, among: tb))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgAbove, side: .right, among: tb))

        let bt = [builtin, lgBelow]
        #expect(SeamDetector.isSharedEdge(builtin.frame, edge: .bottom, among: [lgBelow.frame]))
        #expect(SeamDetector.isSharedEdge(lgBelow.frame, edge: .top, among: [builtin.frame]))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgBelow, side: .left, among: bt))
        #expect(!SeamDetector.isDrawerSeam(hostScreen: lgBelow, side: .right, among: bt))
    }
}
