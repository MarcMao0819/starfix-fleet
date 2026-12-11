import Foundation

public enum SessionFlagSide: String, CaseIterable, Equatable, Sendable {
    case right, left, off
}

/// Every display control reads these same values, including the checkmarks in both menus.
public struct DisplayPreferences {
    public let defaults: UserDefaults
    public init(_ defaults: UserDefaults) { self.defaults = defaults }

    public var hideITerm: Bool { defaults.bool(forKey: "fleet.terminal.hideITerm") }
    public var visible: Bool { fleetFeatures.memberBar.enabled(in: defaults) }
    public var locked: Bool { defaults.object(forKey: "fleet.drawer.locked") as? Bool ?? true }
    public var moveMode: Bool { WindowLayoutStore(defaults).isMoveMode }
    public var side: DrawerSide { DrawerSide(rawValue: defaults.string(forKey: "fleet.drawer.side") ?? "") ?? .right }
    public var sessionFlagSide: SessionFlagSide {
        SessionFlagSide(rawValue: defaults.string(forKey: "fleet.sessionFlag.side") ?? "") ?? .right
    }
    public var screen: String? { defaults.string(forKey: "fleet.drawer.screen") }
    public var topOffset: CGFloat? {
        (defaults.object(forKey: "fleet.drawer.topOffset") as? NSNumber).map { CGFloat($0.doubleValue) }
    }
    public var island: IslandSetting { IslandSetting(rawValue: defaults.string(forKey: "fleet.island.mode") ?? "") ?? .auto }
    public var style: IslandCompactStyle {
        IslandCompactStyle(rawValue: defaults.string(forKey: "fleet.island.compact") ?? "") ?? .wings
    }
    public var interfaceStyle: InterfaceStyle { InterfaceStyleStore(defaults).currentStyle }
    public var stewardScope: StewardScope { StewardScope.read(in: defaults) }

    public func setVisible(_ value: Bool) { fleetFeatures.memberBar.set(value, in: defaults) }
    public func setLocked(_ value: Bool) { defaults.set(value, forKey: "fleet.drawer.locked") }
    public func setSide(_ value: DrawerSide) { defaults.set(value.rawValue, forKey: "fleet.drawer.side") }
    public func setSessionFlagSide(_ value: SessionFlagSide) { defaults.set(value.rawValue, forKey: "fleet.sessionFlag.side") }
    public func setScreen(_ value: String?) { defaults.set(value, forKey: "fleet.drawer.screen") }
    public func setIsland(_ value: IslandSetting) { defaults.set(value.rawValue, forKey: "fleet.island.mode") }
    public func setStyle(_ value: IslandCompactStyle) { defaults.set(value.rawValue, forKey: "fleet.island.compact") }
    public func setStewardScope(_ value: StewardScope) { value.set(in: defaults) }

    public func drop(at point: CGPoint, topGap: CGFloat, among screens: [RailDisplay]) {
        guard !locked, let host = RailPlacement.dropScreen(at: point, among: screens), let id = host.id else { return }
        let side: DrawerSide = point.x < host.frame.midX ? .left : .right
        setSide(side)
        setScreen(id)
        defaults.set(Double(host.visible.maxY - point.y - topGap), forKey: "fleet.drawer.topOffset")
    }

    public func resetPosition() {
        for key in ["fleet.drawer.side", "fleet.drawer.screen", "fleet.drawer.topOffset"] {
            defaults.removeObject(forKey: key)
        }
    }
}

/// The menu, context menu and settings controls share both the command and its selection rule.
public enum DisplayChoice: Equatable, Sendable {
    case hideITerm, visible, locked, moveMode, side(DrawerSide), sessionFlagSide(SessionFlagSide), screen(String?), reset, resetAll, island(IslandSetting), compact, interfaceStyle(InterfaceStyle), stewardScope(StewardScope)

    public func selected(in p: DisplayPreferences, among screens: [RailDisplay] = []) -> Bool {
        switch self {
        case .hideITerm: p.hideITerm
        case .visible: p.visible
        case .locked: p.locked
        case .moveMode: p.moveMode
        case .side(let side):
            screens.isEmpty ? p.side == side : WindowLayoutStore(p.defaults).drawerSide(among: screens) == side
        case .sessionFlagSide(let side): p.sessionFlagSide == side
        case .screen(let id): p.screen == id
        case .reset, .resetAll: false
        case .island(let mode): p.island == mode
        case .compact: p.style == .drop
        case .interfaceStyle(let style): p.interfaceStyle == style
        case .stewardScope(let scope): p.stewardScope == scope
        }
    }

    public func apply(to p: DisplayPreferences, among screens: [RailDisplay] = []) {
        switch self {
        case .hideITerm: p.defaults.set(!p.hideITerm, forKey: "fleet.terminal.hideITerm")
        case .visible: p.setVisible(!p.visible)
        case .locked: p.setLocked(!p.locked)
        case .moveMode: _ = WindowLayoutStore(p.defaults).toggleMoveMode()
        case .side(let side):
            if screens.isEmpty {
                p.setSide(side)
            } else {
                WindowLayoutStore(p.defaults).setDrawerSide(side, among: screens)
            }
        case .sessionFlagSide(let side): p.setSessionFlagSide(side)
        case .screen(let id): p.setScreen(id)
        case .reset: p.resetPosition()
        case .resetAll:
            InterfaceStyleStore(p.defaults).resetStyleToFull()
            WindowLayoutStore(p.defaults).resetAllPositions()
        case .island(let mode):
            if mode == .off && !p.visible { p.setVisible(true) }
            if mode == .on && !fleetFeatures.island.enabled(in: p.defaults) {
                fleetFeatures.island.set(true, in: p.defaults)
            }
            p.setIsland(mode)
        case .compact: p.setStyle(p.style == .drop ? .wings : .drop)
        case .interfaceStyle(let style):
            InterfaceStyleStore(p.defaults).switchStyle(to: style, screens: screens)
        case .stewardScope(let scope): p.setStewardScope(scope)
        }
    }
}
