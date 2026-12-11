import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

final class InterfaceStyleTests {
    private let suite: String
    private let defaults: UserDefaults
    private let prefs: DisplayPreferences

    private let compactScreen = RailDisplay(
        frame: CGRect(x: 0, y: 0, width: 1280, height: 800),
        visible: CGRect(x: 0, y: 40, width: 1280, height: 735),
        id: "compact-display"
    )
    private let laptopScreen = RailDisplay(
        frame: CGRect(x: 0, y: 0, width: 1512, height: 993),
        visible: CGRect(x: 0, y: 62, width: 1512, height: 893),
        id: "laptop-display"
    )
    private let wideOffsetScreen = RailDisplay(
        frame: CGRect(x: 1512, y: -87, width: 2560, height: 1440),
        visible: CGRect(x: 1512, y: -27, width: 2560, height: 1355),
        id: "wide-display"
    )

    init() {
        suite = "fleet.interface-style.tests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)!
        prefs = DisplayPreferences(defaults)
    }

    deinit {
        defaults.removePersistentDomain(forName: suite)
    }

    private func decodePlacements(for screens: [RailDisplay]) throws -> [String: ModulePlacement] {
        let key = ScreenTopology.key(for: screens)
        let byTopology = defaults.dictionary(forKey: "fleet.modules.byTopology") ?? [:]
        let data = try #require(byTopology[key] as? Data)
        return try JSONDecoder().decode([String: ModulePlacement].self, from: data)
    }

    private func savePlacements(_ placements: [String: ModulePlacement], for screens: [RailDisplay]) throws {
        let key = ScreenTopology.key(for: screens)
        var byTopology = defaults.dictionary(forKey: "fleet.modules.byTopology") ?? [:]
        byTopology[key] = try JSONEncoder().encode(placements)
        defaults.set(byTopology, forKey: "fleet.modules.byTopology")
        defaults.set(key, forKey: "fleet.modules.lastTopology")
    }

    @Test("选极简按相对样板摆好，换不同尺寸和偏移屏幕也摆得对")
    func testMinimalStyleLaysOutRelativeTemplateAndAdaptsToScreenSizes() throws {
        var widths: [CGFloat] = []
        for screen in [compactScreen, laptopScreen, wideOffsetScreen] {
            let localSuite = "fleet.interface-style.screen.\(UUID().uuidString)"
            let localDefaults = try #require(UserDefaults(suiteName: localSuite))
            defer { localDefaults.removePersistentDomain(forName: localSuite) }
            let localPrefs = DisplayPreferences(localDefaults)
            let store = InterfaceStyleStore(localDefaults)

            #expect(localPrefs.interfaceStyle == .full)
            let switched = store.switchStyle(to: .minimal, screens: [screen])
            #expect(switched)
            #expect(localPrefs.interfaceStyle == .minimal)
            #expect(localPrefs.island == .off)
            #expect(localPrefs.visible)
            #expect(localDefaults.string(forKey: "fleet.composer.railSide") == SeamDetector.Edge.bottom.rawValue)

            let key = ScreenTopology.key(for: [screen])
            let byTopology = localDefaults.dictionary(forKey: "fleet.modules.byTopology") ?? [:]
            let data = try #require(byTopology[key] as? Data)
            let placements = try JSONDecoder().decode([String: ModulePlacement].self, from: data)

            #expect(Set(placements.keys) == Set(["status", "quota", "composer", "member"]))
            let status = try #require(placements["status"])
            let quota = try #require(placements["quota"])
            let composer = try #require(placements["composer"])
            let member = try #require(placements["member"])

            for piece in [status, quota, composer, member] {
                #expect(piece.desktop)
                #expect(screen.visible.contains(piece.rect.cgRect))
            }

            // quota + composer + member form one centered vertical stack with zero gaps.
            let group = try #require(composer.group)
            #expect(!group.isEmpty)
            #expect(quota.group == group)
            #expect(member.group == group)
            #expect(status.group == nil)

            let qRect = quota.rect.cgRect
            let cRect = composer.rect.cgRect
            let mRect = member.rect.cgRect
            let sRect = status.rect.cgRect

            #expect(qRect.minX == cRect.minX && cRect.minX == mRect.minX)
            #expect(qRect.width == cRect.width && cRect.width == mRect.width)
            #expect(abs(qRect.maxY - cRect.minY) < 0.5)
            #expect(abs(cRect.maxY - mRect.minY) < 0.5)
            #expect(abs(cRect.midX - screen.visible.midX) <= 1.0)

            // Free-floating (not edge-tucked), leaving room for the bottom-docked member bar so orb collapse works.
            #expect(quota.screenEdge == nil && composer.screenEdge == nil && member.screenEdge == nil)
            #expect(quota.tucked == nil && composer.tucked == nil && member.tucked == nil)
            #expect(qRect.minY - screen.visible.minY > 12)
            let dockHeight = ceil(46 * min(1.5, max(0.70, cRect.width / 500)))
            #expect(qRect.minY - dockHeight >= screen.visible.minY)

            // Status bar floats centered near top, clear of the composer stack.
            #expect(abs(sRect.midX - screen.visible.midX) <= 1.0)
            #expect(sRect.minY > mRect.maxY)
            #expect(screen.visible.maxY - sRect.maxY <= 24)

            widths.append(cRect.width)
        }

        // Width scales up across compact -> laptop -> wide displays.
        #expect(widths[0] < widths[1])
        #expect(widths[1] < widths[2])
    }

    @Test("切回完整恢复切过去前的摆法，没有自定义摆法时恢复主窗口默认")
    func testSwitchingBackToFullRestoresPreviousFullLayoutOrDefault() throws {
        let store = InterfaceStyleStore(defaults)
        let screens = [laptopScreen]

        // Case 1: Custom layout existed in Full before switching to Minimal.
        let priorStatus = ModulePlacement(CGRect(x: 40, y: 820, width: 96, height: 24), desktop: true)
        try savePlacements(["status": priorStatus], for: screens)
        defaults.set("left", forKey: "fleet.composer.railSide")
        prefs.setIsland(.on)

        #expect(store.switchStyle(to: .minimal, screens: screens))
        #expect(prefs.interfaceStyle == .minimal)
        let minimalPlacements = try decodePlacements(for: screens)
        #expect(Set(minimalPlacements.keys) == Set(["status", "quota", "composer", "member"]))
        #expect(prefs.island == .off)
        #expect(defaults.string(forKey: "fleet.composer.railSide") == "bottom")

        #expect(store.switchStyle(to: .full, screens: screens))
        #expect(prefs.interfaceStyle == .full)
        let restoredFull = try decodePlacements(for: screens)
        #expect(restoredFull == ["status": priorStatus])
        #expect(prefs.island == .on)
        #expect(defaults.string(forKey: "fleet.composer.railSide") == "left")

        // Case 2: Fresh defaults (no prior Full layout) -> Minimal -> Full returns to empty main-window default.
        let freshSuite = "fleet.interface-style.fresh.\(UUID().uuidString)"
        let freshDefaults = try #require(UserDefaults(suiteName: freshSuite))
        defer { freshDefaults.removePersistentDomain(forName: freshSuite) }
        let freshPrefs = DisplayPreferences(freshDefaults)
        let freshStore = InterfaceStyleStore(freshDefaults)

        #expect(freshStore.switchStyle(to: .minimal, screens: screens))
        #expect(freshDefaults.dictionary(forKey: "fleet.modules.byTopology") != nil)
        #expect(freshStore.switchStyle(to: .full, screens: screens))
        #expect(freshPrefs.interfaceStyle == .full)
        #expect((freshDefaults.dictionary(forKey: "fleet.modules.byTopology") ?? [:]).isEmpty)
        #expect(freshPrefs.island == .auto)
        #expect(freshDefaults.string(forKey: "fleet.composer.railSide") == nil)
    }

    @Test("极简里自己挪过的位置，切到完整再切回极简会用挪过的")
    func testMovedMinimalLayoutIsRememberedAcrossFullAndBack() throws {
        let store = InterfaceStyleStore(defaults)
        let screens = [laptopScreen]

        #expect(store.switchStyle(to: .minimal, screens: screens))
        var moved = try decodePlacements(for: screens)
        moved["status"]?.rect = .init(CGRect(x: 120, y: 900, width: 92, height: 24))
        for id in ["quota", "composer", "member"] {
            if let rect = moved[id]?.rect.cgRect {
                moved[id]?.rect = .init(rect.offsetBy(dx: 160, dy: 40))
            }
        }
        try savePlacements(moved, for: screens)
        defaults.set("right", forKey: "fleet.composer.railSide")

        // Switch away to Full.
        #expect(store.switchStyle(to: .full, screens: screens))
        #expect(prefs.interfaceStyle == .full)
        #expect((defaults.dictionary(forKey: "fleet.modules.byTopology") ?? [:]).isEmpty)

        // Switch back to Minimal: must restore the user's moved positions, not the default template.
        #expect(store.switchStyle(to: .minimal, screens: screens))
        #expect(prefs.interfaceStyle == .minimal)
        let restoredMinimal = try decodePlacements(for: screens)
        #expect(restoredMinimal == moved)
        #expect(defaults.string(forKey: "fleet.composer.railSide") == "right")

        // Re-selecting already active Minimal does not clobber live moved positions.
        #expect(!store.switchStyle(to: .minimal, screens: screens))
        #expect(try decodePlacements(for: screens) == moved)
    }

    @Test("DisplayChoice 界面样式选中状态和切换")
    func testDisplayChoiceInterfaceStyleSelectionAndApplication() {
        let screens = [laptopScreen]
        #expect(DisplayChoice.interfaceStyle(.full).selected(in: prefs, among: screens))
        #expect(!DisplayChoice.interfaceStyle(.minimal).selected(in: prefs, among: screens))

        DisplayChoice.interfaceStyle(.minimal).apply(to: prefs, among: screens)
        #expect(DisplayChoice.interfaceStyle(.minimal).selected(in: prefs, among: screens))
        #expect(!DisplayChoice.interfaceStyle(.full).selected(in: prefs, among: screens))

        DisplayChoice.interfaceStyle(.full).apply(to: prefs, among: screens)
        #expect(DisplayChoice.interfaceStyle(.full).selected(in: prefs, among: screens))
    }
}
