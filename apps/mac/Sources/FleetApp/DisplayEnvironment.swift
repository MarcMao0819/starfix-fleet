import AppKit
import FleetCore

@MainActor
enum DisplayEnvironment {
    static let suite = FeaturePreferences.suite
    static let preferences = FeaturePreferences.preferences
    static let layoutStore = WindowLayoutStore(preferences.defaults)
    static func migrateLayout() {
        let displays = screens
        let lg = displays.first { $0.name.localizedCaseInsensitiveContains("LG") }
        layoutStore.migrateLegacyIfNeeded(screens: displays.map(\.display), preferredFallbackID: lg?.display.id)
    }
    static var screens: [(name: String, display: RailDisplay)] {
        NSScreen.screens.map { screen in
            let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
            let uuid = number.flatMap { CGDisplayCreateUUIDFromDisplayID($0.uint32Value)?.takeRetainedValue() }
            let id = uuid.map { CFUUIDCreateString(nil, $0) as String }
            return (screen.localizedName, RailDisplay(frame: screen.frame, visible: screen.visibleFrame, id: id))
        }
    }
}

extension DisplayChoice {
    @MainActor func title(_ lang: String) -> String {
        switch self {
        case .hideITerm: return L("iTerm2 藏到后台", "Hide iTerm2 in the background", lang)
        case .visible: return L("显示成员栏", "Show Member Bar", lang)
        case .locked: return L("锁定位置", "Lock Position", lang)
        case .moveMode: return L("移动模式", "Move Mode", lang)
        case .side(.left): return L("贴屏幕左边", "Attach to Left", lang)
        case .side(.right): return L("贴屏幕右边", "Attach to Right", lang)
        case .sessionFlagSide(.right): return L("右侧（默认）", "Right (Default)", lang)
        case .sessionFlagSide(.left): return L("左侧", "Left", lang)
        case .sessionFlagSide(.off): return L("关闭", "Off", lang)
        case .screen(nil): return L("自动", "Automatic", lang)
        case .screen(let id): return DisplayEnvironment.screens.first { $0.display.id == id }?.name
            ?? L("已断开的屏幕", "Disconnected Display", lang)
        case .reset: return L("位置复位", "Reset Position", lang)
        case .resetAll: return L("全部位置复位", "Reset All Positions", lang)
        case .island(.auto): return L("自动（按屏幕选择）", "Automatic (by display)", lang)
        case .island(.on): return L("在灵动岛答题", "Answer in Dynamic Island", lang)
        case .island(.off): return L("在成员栏（Dock）答题", "Answer in the Member Dock", lang)
        case .compact: return L("紧凑", "Compact", lang)
        case .interfaceStyle(.full): return L("完整", "Full", lang)
        case .interfaceStyle(.minimal): return L("极简", "Minimal", lang)
        case .stewardScope(.off): return L("关", "Off", lang)
        case .stewardScope(.nonClaudeOnly): return L("只接非 Claude", "Non-Claude only", lang)
        case .stewardScope(.all): return L("全厂商", "All vendors", lang)
        }
    }

    @MainActor static var screenChoices: [Self] {
        var ids = DisplayEnvironment.screens.compactMap(\.display.id)
        if let saved = DisplayEnvironment.preferences.screen, !ids.contains(saved) { ids.append(saved) }
        return [.screen(nil)] + ids.map { .screen($0) }
    }
    static let sides: [Self] = [.side(.left), .side(.right)]
    static let sessionFlagSides: [Self] = [.sessionFlagSide(.right), .sessionFlagSide(.left), .sessionFlagSide(.off)]
    static let modes: [Self] = [.island(.auto), .island(.on), .island(.off)]
    static let interfaceStyles: [Self] = [.interfaceStyle(.full), .interfaceStyle(.minimal)]
    static let stewardScopes: [Self] = [.stewardScope(.off), .stewardScope(.nonClaudeOnly), .stewardScope(.all)]
}

extension FleetFeature {
    @MainActor var enabled: Bool { enabled(in: DisplayEnvironment.preferences.defaults) }
}
