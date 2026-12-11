import CoreGraphics
import Foundation

/// Identifies a multi-display arrangement so saved window positions follow each display setup.
public enum ScreenTopology {
    public static func key(for screens: [RailDisplay]) -> String {
        guard !screens.isEmpty else { return "headless" }
        let parts = screens.enumerated().map { idx, screen -> (sortKey: String, entry: String) in
            let id = (screen.id ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let token = id.isEmpty ? "display-\(idx)" : id
            let x = Int(screen.frame.origin.x.rounded())
            let y = Int(screen.frame.origin.y.rounded())
            let w = Int(screen.frame.size.width.rounded())
            let h = Int(screen.frame.size.height.rounded())
            return ("\(token)|\(x)|\(y)", "\(token)@\(x),\(y),\(w)x\(h)")
        }
        return parts.sorted { $0.sortKey < $1.sortKey }.map(\.entry).joined(separator: ";")
    }
}

/// Detects shared seam edges between adjacent displays and decides when the member bar needs a visible handle.
public enum SeamDetector {
    public enum Edge: String, Sendable, Equatable {
        case left, right, top, bottom
    }

    /// Returns true when `edge` of `screen` touches another display so a mouse push slides across instead of stopping.
    public static func isSharedEdge(_ screen: CGRect, edge: Edge, among others: [CGRect],
                                    tolerance: CGFloat = RailPlacement.touch) -> Bool {
        for other in others where other != screen {
            switch edge {
            case .left:
                let overlapY = min(screen.maxY, other.maxY) - max(screen.minY, other.minY)
                if overlapY > tolerance,
                   other.maxX >= screen.minX - tolerance,
                   other.minX < screen.minX - tolerance {
                    return true
                }
            case .right:
                let overlapY = min(screen.maxY, other.maxY) - max(screen.minY, other.minY)
                if overlapY > tolerance,
                   other.minX <= screen.maxX + tolerance,
                   other.maxX > screen.maxX + tolerance {
                    return true
                }
            case .top:
                let overlapX = min(screen.maxX, other.maxX) - max(screen.minX, other.minX)
                if overlapX > tolerance,
                   other.minY <= screen.maxY + tolerance,
                   other.maxY > screen.maxY + tolerance {
                    return true
                }
            case .bottom:
                let overlapX = min(screen.maxX, other.maxX) - max(screen.minX, other.minX)
                if overlapX > tolerance,
                   other.maxY >= screen.minY - tolerance,
                   other.minY < screen.minY - tolerance {
                    return true
                }
            }
        }
        return false
    }

    public static func isDrawerSeam(hostScreen: RailDisplay, side: DrawerSide, among screens: [RailDisplay]) -> Bool {
        let others = screens.compactMap { candidate -> CGRect? in
            if let id = hostScreen.id, let otherID = candidate.id {
                return id == otherID ? nil : candidate.frame
            }
            return candidate.frame == hostScreen.frame ? nil : candidate.frame
        }
        return isSharedEdge(hostScreen.frame, edge: side == .left ? .left : .right, among: others)
    }

    /// Screen-edge dwell works only when the rail sits on a true outer display boundary with no neighboring screen.
    /// At a multi-display seam or when floating beside the main window inside a screen, show a visible handle instead.
    public static func needsVisibleHandle(anchorX: CGFloat, anchorSide: DrawerSide,
                                          hostScreen: RailDisplay, among screens: [RailDisplay]) -> Bool {
        let edgeX = anchorSide == .left ? hostScreen.frame.minX : hostScreen.frame.maxX
        let onOuterBoundary = abs(anchorX - edgeX) <= 2
        guard onOuterBoundary else { return true }
        return isDrawerSeam(hostScreen: hostScreen, side: anchorSide, among: screens)
    }
}

/// Display geometry shared by the client, floating modules and the screen-edge member bar.
public enum DisplayGeometry {
    public static func hostScreen(for rect: CGRect, among screens: [RailDisplay]) -> RailDisplay? {
        guard !screens.isEmpty else { return nil }
        var bestScreen: RailDisplay?
        var bestArea: CGFloat = 0
        for screen in screens {
            let inter = rect.intersection(screen.frame)
            if !inter.isNull {
                let area = max(0, inter.width) * max(0, inter.height)
                if area > bestArea {
                    bestArea = area
                    bestScreen = screen
                }
            }
        }
        if let bestScreen { return bestScreen }
        return RailPlacement.dropScreen(at: CGPoint(x: rect.midX, y: rect.midY), among: screens)
    }

    public static func resolveDrop(dropPoint: CGPoint, dropMaxY: CGFloat, among screens: [RailDisplay])
        -> (side: DrawerSide, topOffset: CGFloat, screenID: String?)? {
        guard let host = RailPlacement.dropScreen(at: dropPoint, among: screens) else { return nil }
        let side: DrawerSide = dropPoint.x < host.frame.midX ? .left : .right
        return (side, host.visible.maxY - dropMaxY, host.id)
    }
}

/// Persistent store for Move Mode state and per-screen-topology window positions, with legacy preference migration.
public struct WindowLayoutStore {
    public struct StoredRect: Codable, Equatable, Sendable {
        public var x: Double
        public var y: Double
        public var width: Double
        public var height: Double

        public init(_ rect: CGRect) {
            self.x = Double(rect.origin.x)
            self.y = Double(rect.origin.y)
            self.width = Double(rect.size.width)
            self.height = Double(rect.size.height)
        }

        public var cgRect: CGRect {
            CGRect(x: x, y: y, width: width, height: height)
        }
    }

    public struct ScreenAnchor: Codable, Equatable, Sendable {
        public var screenID: String?
        /// Horizontal offset from `screen.frame.minX` to the module's horizontal center.
        public var centerXOffset: Double
        /// Vertical distance from `screen.frame.maxY` down to the module's `maxY`.
        public var topOffset: Double

        public init(screenID: String?, centerXOffset: Double, topOffset: Double) {
            self.screenID = screenID
            self.centerXOffset = centerXOffset
            self.topOffset = topOffset
        }
    }

    public struct TopologyEntry: Codable, Equatable, Sendable {
        public var clientFrame: StoredRect?
        public var drawerSide: String?
        public var drawerTopOffset: Double?
        public var islandAnchor: ScreenAnchor?
        public var demoPillAnchor: ScreenAnchor?

        public init(clientFrame: StoredRect? = nil, drawerSide: String? = nil, drawerTopOffset: Double? = nil,
                    islandAnchor: ScreenAnchor? = nil, demoPillAnchor: ScreenAnchor? = nil) {
            self.clientFrame = clientFrame
            self.drawerSide = drawerSide
            self.drawerTopOffset = drawerTopOffset
            self.islandAnchor = islandAnchor
            self.demoPillAnchor = demoPillAnchor
        }
    }

    private static let moveModeKey = "fleet.moveMode.active"
    private static let topologiesKey = "fleet.layout.byTopology"
    private static let migratedKey = "fleet.layout.migratedV1"

    public let defaults: UserDefaults

    public init(_ defaults: UserDefaults) {
        self.defaults = defaults
    }

    // MARK: - Move Mode & Lock State

    public var isMoveMode: Bool {
        defaults.object(forKey: Self.moveModeKey) as? Bool ?? false
    }

    public var isLocked: Bool {
        !isMoveMode
    }

    public func setMoveMode(_ active: Bool) {
        defaults.set(active, forKey: Self.moveModeKey)
        defaults.set(!active, forKey: "fleet.drawer.locked")
    }

    @discardableResult
    public func toggleMoveMode() -> Bool {
        let next = !isMoveMode
        setMoveMode(next)
        return next
    }

    // MARK: - Legacy Migration

    /// Smoothly migrates `fleet.drawer.side`, `fleet.drawer.screen`, `fleet.drawer.topOffset`, and `fleet.drawer.locked` once.
    public func migrateLegacyIfNeeded(screens: [RailDisplay], preferredFallbackID: String? = nil) {
        let edgeMigration = "fleet.layout.migratedScreenEdge"
        guard !screens.isEmpty, !defaults.bool(forKey: edgeMigration) else { return }
        defer { defaults.set(true, forKey: edgeMigration) }
        if defaults.bool(forKey: Self.migratedKey) {
            let key = ScreenTopology.key(for: screens)
            var map = loadMap()
            var entry = map[key] ?? TopologyEntry()
            let prefs = DisplayPreferences(defaults)
            let attachedScreen = entry.drawerSide == nil ? nil : entry.clientFrame.flatMap {
                DisplayGeometry.hostScreen(for: $0.cgRect, among: screens)?.id
            }
            let hostID = prefs.screen ?? attachedScreen ?? preferredFallbackID
            let side = entry.drawerSide.flatMap(DrawerSide.init(rawValue:)) ?? (defaults.string(forKey: "fleet.drawer.side").flatMap(DrawerSide.init(rawValue:)) ?? .left)
            // V1 drop offsets were relative to the main window. Only the current
            // topology provides a visible screen frame for conversion.
            for topology in map.keys { map[topology]?.drawerTopOffset = nil }
            if let top = entry.drawerTopOffset, let client = entry.clientFrame?.cgRect,
               let host = RailPlacement.host(among: screens, side: side, preferred: hostID) {
                entry.drawerTopOffset = Double(host.visible.maxY - client.maxY) + top
            } else {
                entry.drawerTopOffset = prefs.topOffset.map { Double($0) }
            }
            entry.drawerSide = side.rawValue
            map[key] = entry
            saveMap(map)
            prefs.setSide(side)
            prefs.setScreen(hostID)
            return
        }
        if defaults.object(forKey: Self.moveModeKey) == nil {
            defaults.set(false, forKey: Self.moveModeKey)
        }
        defaults.set(true, forKey: "fleet.drawer.locked")

        let legacySide = DrawerSide(rawValue: defaults.string(forKey: "fleet.drawer.side") ?? "")
        let legacyTopOffset = (defaults.object(forKey: "fleet.drawer.topOffset") as? NSNumber)?.doubleValue
        if (legacySide != nil || legacyTopOffset != nil), !screens.isEmpty {
            let key = ScreenTopology.key(for: screens)
            var map = loadMap()
            var entry = map[key] ?? TopologyEntry()
            if entry.drawerSide == nil, let legacySide {
                entry.drawerSide = legacySide.rawValue
            }
            if entry.drawerTopOffset == nil, let legacyTopOffset {
                entry.drawerTopOffset = legacyTopOffset
            }
            map[key] = entry
            saveMap(map)
        }
        defaults.set(true, forKey: Self.migratedKey)
    }

    // MARK: - Main Window Position

    public static func defaultClientFrame(in visible: CGRect) -> CGRect {
        let width = min(1120, max(720, visible.width - 80))
        let height = min(700, max(460, visible.height - 80))
        let x = max(visible.minX + 20, min(visible.minX + 48, visible.maxX - width))
        let y = max(visible.minY + 20, min((visible.midY - height / 2).rounded(), visible.maxY - height))
        return CGRect(x: x, y: y, width: width, height: height)
    }

    public static func clampClientFrame(_ rect: CGRect, to visible: CGRect) -> CGRect {
        let width = min(max(rect.width, min(720, visible.width)), visible.width)
        let height = min(max(rect.height, min(460, visible.height)), visible.height)
        let x = min(max(rect.minX, visible.minX), visible.maxX - width)
        let y = min(max(rect.minY, visible.minY), visible.maxY - height)
        return CGRect(x: x, y: y, width: width, height: height)
    }

    // An exact topology always wins. For a newly missing display, recover coordinates
    // from the last arrangement and choose the nearest surviving display in global space.
    private func savedEntry(_ key: String) -> (String, TopologyEntry)? {
        let map = loadMap()
        if let entry = map[key] { return (key, entry) }
        let current = Set(key.split(separator:";").map { $0.split(separator:"@")[0] })
        let previous = defaults.string(forKey:"fleet.layout.lastTopology")
        for other in ([previous].compactMap{$0} + map.keys.sorted()) {
            let ids = Set(other.split(separator:";").map { $0.split(separator:"@")[0] })
            if !ids.subtracting(current).isEmpty, let entry=map[other] { return (other,entry) }
        }
        return nil
    }

    private func anchorHost(_ anchor: ScreenAnchor, previous: String, screens: [RailDisplay]) -> RailDisplay {
        if let id=anchor.screenID, let host=screens.first(where:{$0.id==id}) { return host }
        if let id=anchor.screenID, let old=previous.split(separator:";").first(where:{$0.hasPrefix(id+"@")}),
           let raw=old.split(separator:"@").last {
            let parts=raw.split(whereSeparator:{ $0=="," || $0=="x" }).compactMap{Double($0)}
            if parts.count==4,let host=RailPlacement.dropScreen(at:CGPoint(x:parts[0]+anchor.centerXOffset,y:parts[1]+parts[3]-anchor.topOffset),among:screens) { return host }
        }
        return screens[0]
    }

    public func resolvedClientFrame(among screens: [RailDisplay]) -> CGRect? {
        guard !screens.isEmpty else { return nil }
        let key = ScreenTopology.key(for: screens)
        if let saved = savedEntry(key)?.1.clientFrame?.cgRect,
           let host = DisplayGeometry.hostScreen(for: saved, among: screens) {
            return Self.clampClientFrame(saved, to: host.visible)
        }
        let legacyScreenID = defaults.string(forKey: "fleet.drawer.screen")
        let host = legacyScreenID.flatMap { id in screens.first { $0.id == id } } ?? screens[0]
        return Self.defaultClientFrame(in: host.visible)
    }

    /// Native window moves and resizes are available in either mode.
    @discardableResult
    public func saveClientFrame(_ frame: CGRect, among screens: [RailDisplay]) -> Bool {
        guard !screens.isEmpty else { return false }
        let key = ScreenTopology.key(for: screens)
        var map = loadMap()
        var entry = map[key] ?? TopologyEntry()
        entry.clientFrame = StoredRect(frame)
        map[key] = entry
        defaults.set(key,forKey:"fleet.layout.lastTopology")
        saveMap(map)
        return true
    }

    // MARK: - Member Drawer Attachment

    public func drawerSide(among screens: [RailDisplay]) -> DrawerSide {
        if !screens.isEmpty {
            let key = ScreenTopology.key(for: screens)
            if let raw = loadMap()[key]?.drawerSide, let side = DrawerSide(rawValue: raw) {
                return side
            }
        }
        return DrawerSide(rawValue: defaults.string(forKey: "fleet.drawer.side") ?? "") ?? .right
    }

    public func drawerTopOffset(among screens: [RailDisplay]) -> CGFloat? {
        if !screens.isEmpty {
            let key = ScreenTopology.key(for: screens)
            if let offset = loadMap()[key]?.drawerTopOffset {
                return CGFloat(offset)
            }
        }
        return (defaults.object(forKey: "fleet.drawer.topOffset") as? NSNumber).map { CGFloat($0.doubleValue) }
    }

    /// Menu / Settings explicit side choice (always allowed even outside Move Mode).
    public func setDrawerSide(_ side: DrawerSide, among screens: [RailDisplay]) {
        defaults.set(side.rawValue, forKey: "fleet.drawer.side")
        guard !screens.isEmpty else { return }
        let key = ScreenTopology.key(for: screens)
        var map = loadMap()
        var entry = map[key] ?? TopologyEntry()
        entry.drawerSide = side.rawValue
        entry.drawerTopOffset = nil
        map[key] = entry
        defaults.set(key,forKey:"fleet.layout.lastTopology")
        saveMap(map)
    }

    @discardableResult
    public func recordDrawerDrop(dropPoint: CGPoint, dropMaxY: CGFloat,
                                 among screens: [RailDisplay]) -> Bool {
        guard isMoveMode,
              let resolved = DisplayGeometry.resolveDrop(
                  dropPoint: dropPoint,
                  dropMaxY: dropMaxY,
                  among: screens
              ) else {
            return false
        }
        defaults.set(resolved.side.rawValue, forKey: "fleet.drawer.side")
        if let screenID = resolved.screenID {
            defaults.set(screenID, forKey: "fleet.drawer.screen")
        }
        let key = ScreenTopology.key(for: screens)
        var map = loadMap()
        var entry = map[key] ?? TopologyEntry()
        entry.drawerSide = resolved.side.rawValue
        entry.drawerTopOffset = Double(resolved.topOffset)
        map[key] = entry
        defaults.set(key,forKey:"fleet.layout.lastTopology")
        saveMap(map)
        return true
    }

    // MARK: - Dynamic Island & Demo Pill Custom Anchors

    public func islandFrame(size: CGSize, among screens: [RailDisplay]) -> (frame: CGRect, isCustom: Bool)? {
        guard !screens.isEmpty else { return nil }
        let key = ScreenTopology.key(for: screens)
        guard let (previous,entry)=savedEntry(key), let anchor=entry.islandAnchor else { return nil }
        let host = anchorHost(anchor,previous:previous,screens:screens)
        let bounds = host.frame
        let width = min(size.width, bounds.width)
        let midX = bounds.minX + CGFloat(anchor.centerXOffset)
        let maxY = min(max(bounds.maxY - CGFloat(anchor.topOffset), bounds.minY + 44), bounds.maxY)
        let x = min(max(midX - width / 2, bounds.minX), bounds.maxX - width)
        return (CGRect(x: x, y: maxY - size.height, width: width, height: size.height), true)
    }

    @discardableResult
    public func recordIslandDrop(frame: CGRect, among screens: [RailDisplay]) -> Bool {
        guard isMoveMode, let host = DisplayGeometry.hostScreen(for: frame, among: screens) else {
            return false
        }
        let anchor = ScreenAnchor(
            screenID: host.id,
            centerXOffset: Double(frame.midX - host.frame.minX),
            topOffset: Double(host.frame.maxY - frame.maxY)
        )
        let key = ScreenTopology.key(for: screens)
        var map = loadMap()
        var entry = map[key] ?? TopologyEntry()
        entry.islandAnchor = anchor
        map[key] = entry
        defaults.set(key,forKey:"fleet.layout.lastTopology")
        saveMap(map)
        return true
    }

    public func demoPillFrame(size: CGSize, among screens: [RailDisplay]) -> CGRect? {
        guard !screens.isEmpty else { return nil }
        let key = ScreenTopology.key(for: screens)
        guard let (previous,entry)=savedEntry(key), let anchor=entry.demoPillAnchor else { return nil }
        let host = anchorHost(anchor,previous:previous,screens:screens)
        return Self.frameFromAnchor(anchor, size: size, in: host.visible)
    }

    @discardableResult
    public func recordDemoPillDrop(frame: CGRect, among screens: [RailDisplay]) -> Bool {
        guard isMoveMode, let host = DisplayGeometry.hostScreen(for: frame, among: screens) else {
            return false
        }
        let anchor = ScreenAnchor(
            screenID: host.id,
            centerXOffset: Double(frame.midX - host.visible.minX),
            topOffset: Double(host.visible.maxY - frame.maxY)
        )
        let key = ScreenTopology.key(for: screens)
        var map = loadMap()
        var entry = map[key] ?? TopologyEntry()
        entry.demoPillAnchor = anchor
        map[key] = entry
        defaults.set(key,forKey:"fleet.layout.lastTopology")
        saveMap(map)
        return true
    }

    // MARK: - Reset All

    private var positionKeys: [String] {
        [Self.topologiesKey, "fleet.layout.lastTopology", "fleet.drawer.side", "fleet.drawer.screen", "fleet.drawer.topOffset"]
    }

    public func savedPositions() -> [String: Any] {
        Dictionary(uniqueKeysWithValues: positionKeys.compactMap { key in
            defaults.object(forKey: key).map { (key, $0) }
        })
    }

    public func restorePositions(_ positions: [String: Any]) {
        for key in positionKeys {
            if let value = positions[key] { defaults.set(value, forKey: key) }
            else { defaults.removeObject(forKey: key) }
        }
    }

    public func resetAllPositions() { restorePositions([:]) }

    // MARK: - Helpers

    private static func frameFromAnchor(_ anchor: ScreenAnchor, size: CGSize, in bounds: CGRect) -> CGRect {
        let width = min(size.width, bounds.width)
        let height = min(size.height, bounds.height)
        let midX = bounds.minX + CGFloat(anchor.centerXOffset)
        let maxY = bounds.maxY - CGFloat(anchor.topOffset)
        let x = min(max(midX - width / 2, bounds.minX), bounds.maxX - width)
        let y = min(max(maxY - height, bounds.minY), bounds.maxY - height)
        return CGRect(x: x, y: y, width: width, height: height)
    }

    private func loadMap() -> [String: TopologyEntry] {
        guard let data = defaults.data(forKey: Self.topologiesKey),
              let decoded = try? JSONDecoder().decode([String: TopologyEntry].self, from: data) else {
            return [:]
        }
        return decoded
    }

    private func saveMap(_ map: [String: TopologyEntry]) {
        if map.isEmpty {
            defaults.removeObject(forKey: Self.topologiesKey)
        } else if let data = try? JSONEncoder().encode(map) {
            defaults.set(data, forKey: Self.topologiesKey)
        }
    }
}
