import CoreGraphics
import Foundation

/// Selectable workspace layout style: the default full main-window layout or the floating minimal desktop layout.
public enum InterfaceStyle: String, CaseIterable, Equatable, Sendable {
    case full
    case minimal
}

/// Saved per-style module layout and dock/island companion settings so switching styles preserves both sides.
public struct InterfaceStyleSnapshot: Codable, Equatable, Sendable {
    public var topologies: [String: Data]
    public var lastTopology: String?
    public var railSide: String?
    public var accessoryPositions: [String: String]
    public var islandMode: String?
    public var memberBarVisible: Bool?

    public init(
        topologies: [String: Data] = [:],
        lastTopology: String? = nil,
        railSide: String? = nil,
        accessoryPositions: [String: String] = [:],
        islandMode: String? = nil,
        memberBarVisible: Bool? = nil
    ) {
        self.topologies = topologies
        self.lastTopology = lastTopology
        self.railSide = railSide
        self.accessoryPositions = accessoryPositions
        self.islandMode = islandMode
        self.memberBarVisible = memberBarVisible
    }
}

/// Screen-relative floating desktop layout template for the Minimal interface style.
public enum MinimalLayoutTemplate {
    public static let composerGroupID = "minimal-composer-stack"
    public static let defaultRailSide = SeamDetector.Edge.bottom
    public static let defaultIslandMode = IslandSetting.off

    private static let fallbackArea = CGRect(x: 0, y: 0, width: 1440, height: 875)

    /// Computes proportional desktop frames for the host display so the Minimal layout fits any screen size.
    public static func placements(for screens: [RailDisplay]) -> [String: ModulePlacement] {
        let host = screens.first
        let area: CGRect
        if let host {
            area = host.visible.isEmpty ? host.frame : host.visible
        } else {
            area = fallbackArea
        }
        guard area.width > 0, area.height > 0 else { return [:] }

        let maxStackWidth = max(240, min(600, (area.width - 32).rounded()))
        let minStackWidth = min(360, maxStackWidth)
        let stackWidth = min(maxStackWidth, max(minStackWidth, (area.width * 0.31).rounded()))
        let stackX = (area.minX + (area.width - stackWidth) / 2).rounded()

        let dockScale = min(1.5, max(0.70, stackWidth / 500))
        let dockBarHeight = ceil(46 * dockScale)
        let bottomMargin = max(dockBarHeight + 8, (area.height * 0.06).rounded())
        let quotaY = (area.minY + bottomMargin).rounded()

        let statusWidth = min(area.width, 86)
        let statusHeight: CGFloat = 24
        let statusTopInset = max(6, (area.height * 0.008).rounded())
        let statusX = (area.minX + (area.width - statusWidth) / 2).rounded()
        let statusY = max(area.minY, (area.maxY - statusHeight - statusTopInset).rounded())

        let quotaHeight: CGFloat = 28
        var composerHeight = min(180, max(110, (area.height * 0.165).rounded()))
        var memberHeight = min(560, max(220, (area.height * 0.52).rounded()))

        let topLimit = statusY - 16
        let availableStackHeight = max(quotaHeight + 120, topLimit - quotaY)
        if quotaHeight + composerHeight + memberHeight > availableStackHeight {
            memberHeight = max(120, (availableStackHeight - quotaHeight - composerHeight).rounded())
            if quotaHeight + composerHeight + memberHeight > availableStackHeight {
                composerHeight = max(80, (availableStackHeight - quotaHeight - memberHeight).rounded())
            }
        }

        let quotaFrame = CGRect(x: stackX, y: quotaY, width: stackWidth, height: quotaHeight)
        let composerFrame = CGRect(x: stackX, y: quotaFrame.maxY, width: stackWidth, height: composerHeight)
        let memberFrame = CGRect(x: stackX, y: composerFrame.maxY, width: stackWidth, height: memberHeight)
        let statusFrame = CGRect(x: statusX, y: statusY, width: statusWidth, height: statusHeight)

        var quota = ModulePlacement(quotaFrame, desktop: true, group: composerGroupID)
        quota.undockedWidth = min(618, max(stackWidth, (area.width - 32).rounded()))

        let composer = ModulePlacement(composerFrame, desktop: true, group: composerGroupID)

        var member = ModulePlacement(memberFrame, desktop: true, group: composerGroupID)
        member.undockedWidth = min(560, max(stackWidth, (area.width - 32).rounded()))

        var status = ModulePlacement(statusFrame, desktop: true)
        status.tucked = false

        let raw: [String: ModulePlacement] = [
            "quota": quota,
            "composer": composer,
            "member": member,
            "status": status,
        ]
        guard !screens.isEmpty else { return raw }
        return ModuleLayout.fitOnRemainingDisplays(raw, screens: screens)
    }

    public static func snapshot(for screens: [RailDisplay]) -> InterfaceStyleSnapshot {
        let key = ScreenTopology.key(for: screens)
        let encoded = try? JSONEncoder().encode(placements(for: screens))
        let topologies = encoded.map { [key: $0] } ?? [:]
        return InterfaceStyleSnapshot(
            topologies: topologies,
            lastTopology: encoded == nil ? nil : key,
            railSide: defaultRailSide.rawValue,
            accessoryPositions: [:],
            islandMode: defaultIslandMode.rawValue,
            memberBarVisible: true
        )
    }
}

/// Manages switching between Full and Minimal interface styles while preserving each style's own layout.
public struct InterfaceStyleStore {
    public static let styleKey = "fleet.interfaceStyle"
    private static let fullSnapshotKey = "fleet.interfaceStyle.saved.full.v1"
    private static let minimalSnapshotKey = "fleet.interfaceStyle.saved.minimal.v1"

    private static let modulesByTopologyKey = "fleet.modules.byTopology"
    private static let lastTopologyKey = "fleet.modules.lastTopology"
    private static let railSideKey = "fleet.composer.railSide"
    private static let accessoryPositionsKey = "fleet.composer.accessoryPositions"
    private static let islandModeKey = "fleet.island.mode"

    public let defaults: UserDefaults

    public init(_ defaults: UserDefaults) {
        self.defaults = defaults
    }

    public var currentStyle: InterfaceStyle {
        InterfaceStyle(rawValue: defaults.string(forKey: Self.styleKey) ?? "") ?? .full
    }

    public func savedSnapshot(for style: InterfaceStyle) -> InterfaceStyleSnapshot? {
        guard let data = defaults.data(forKey: snapshotKey(for: style)) else { return nil }
        return try? JSONDecoder().decode(InterfaceStyleSnapshot.self, from: data)
    }

    /// Saves the current live layout under the active style and switches to `target`.
    /// Returns `true` if the style actually changed.
    @discardableResult
    public func switchStyle(to target: InterfaceStyle, screens: [RailDisplay]) -> Bool {
        let current = currentStyle
        guard current != target else { return false }

        saveSnapshot(captureCurrentSnapshot(), for: current)

        let next: InterfaceStyleSnapshot
        if let saved = savedSnapshot(for: target) {
            next = saved
        } else {
            switch target {
            case .full:
                next = InterfaceStyleSnapshot()
            case .minimal:
                next = MinimalLayoutTemplate.snapshot(for: screens)
            }
        }

        applySnapshot(next)
        defaults.set(target.rawValue, forKey: Self.styleKey)
        return true
    }

    /// Resets the active style indicator back to Full when all positions are reset.
    public func resetStyleToFull() {
        defaults.removeObject(forKey: Self.styleKey)
    }

    private func snapshotKey(for style: InterfaceStyle) -> String {
        switch style {
        case .full: Self.fullSnapshotKey
        case .minimal: Self.minimalSnapshotKey
        }
    }

    private func captureCurrentSnapshot() -> InterfaceStyleSnapshot {
        let rawTopologies = defaults.dictionary(forKey: Self.modulesByTopologyKey) ?? [:]
        var topologies: [String: Data] = [:]
        for (key, value) in rawTopologies {
            if let data = value as? Data {
                topologies[key] = data
            }
        }
        let positions = defaults.dictionary(forKey: Self.accessoryPositionsKey) as? [String: String] ?? [:]
        return InterfaceStyleSnapshot(
            topologies: topologies,
            lastTopology: defaults.string(forKey: Self.lastTopologyKey),
            railSide: defaults.string(forKey: Self.railSideKey),
            accessoryPositions: positions,
            islandMode: defaults.string(forKey: Self.islandModeKey),
            memberBarVisible: defaults.object(forKey: fleetFeatures.memberBar.key) as? Bool
        )
    }

    private func saveSnapshot(_ snapshot: InterfaceStyleSnapshot, for style: InterfaceStyle) {
        guard let data = try? JSONEncoder().encode(snapshot) else { return }
        defaults.set(data, forKey: snapshotKey(for: style))
    }

    private func applySnapshot(_ snapshot: InterfaceStyleSnapshot) {
        if snapshot.topologies.isEmpty {
            defaults.removeObject(forKey: Self.modulesByTopologyKey)
        } else {
            defaults.set(snapshot.topologies, forKey: Self.modulesByTopologyKey)
        }

        if let last = snapshot.lastTopology {
            defaults.set(last, forKey: Self.lastTopologyKey)
        } else {
            defaults.removeObject(forKey: Self.lastTopologyKey)
        }

        if let railSide = snapshot.railSide {
            defaults.set(railSide, forKey: Self.railSideKey)
        } else {
            defaults.removeObject(forKey: Self.railSideKey)
        }

        if snapshot.accessoryPositions.isEmpty {
            defaults.removeObject(forKey: Self.accessoryPositionsKey)
        } else {
            defaults.set(snapshot.accessoryPositions, forKey: Self.accessoryPositionsKey)
        }

        if let islandMode = snapshot.islandMode {
            defaults.set(islandMode, forKey: Self.islandModeKey)
        } else {
            defaults.removeObject(forKey: Self.islandModeKey)
        }

        if let visible = snapshot.memberBarVisible {
            fleetFeatures.memberBar.set(visible, in: defaults)
        } else {
            defaults.removeObject(forKey: fleetFeatures.memberBar.key)
        }
    }
}
