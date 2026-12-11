import AppKit
import FleetCore

/// Poll only while a drawer is open. macOS may coalesce the last move when the pointer
/// jumps to another display or application. Recheck all guards immediately before hiding.
@MainActor
final class DrawerRetraction {
    private var monitor: Task<Void, Never>?
    deinit { monitor?.cancel() }
    static let exitDelay = 0.20
    private var outsideSince: CFTimeInterval?
    var pending: Bool { outsideSince != nil }
    func observe(inside: Bool, delay: Double, sample: @escaping @MainActor () -> Void,
                 hide: @escaping @MainActor () -> Void) {
        let now = CACurrentMediaTime()
        if inside {
            outsideSince = nil
        } else {
            // A gap after an inside sample does not tell us when the pointer left.
            let since = outsideSince ?? now
            outsideSince = since
            if now - since >= delay { stop(); hide(); return }
        }
        if monitor == nil {
            monitor = Task {
                while !Task.isCancelled {
                    do { try await Task.sleep(for:.milliseconds(80)) } catch { return }
                    sample()
                }
            }
        }
    }
    func stop() { monitor?.cancel(); monitor = nil; outsideSince = nil }
}

/// Expanded coordinates are the only coordinates stored in the layout. The temporary
/// offscreen frames belong to this presentation and are restored before any layout edit.
@MainActor
final class ComposerScreenEdge {
    typealias Edge = SeamDetector.Edge
    static let thickness: CGFloat = 4
    /// Pull the handle inside the visible area so the Dock or menu bar cannot cover it.
    static let handleClearance: CGFloat = 2
    /// Past the handle, the panels, and the gap between them, the pointer has left.
    static let leaveMargin: CGFloat = 16
    private var visited = false
    private var expanded = false
    private(set) var edge: Edge?
    private(set) var tucked = false
    /// True once the current tuck or wake has written its final alpha. A cancelled slide does not count.
    private(set) var slideSettled = true
    private var slideGeneration = 0
    private(set) var handle: NSPanel?
    private let retraction = DrawerRetraction()
    var hasIdleTask: Bool { retraction.pending }
    var autoHide = true {
        didSet {
            guard autoHide != oldValue else { return }
            if autoHide { activity() }
            else {
                retraction.stop()
                restoreForLayout()
            }
        }
    }
    private var movement: Task<Void, Never>?
    private var openFrames: [String: CGRect] = [:]
    private var visibleScreen = CGRect.zero
    private var screenFrame = CGRect.zero
    weak var owner: ModuleWindows?
    let anchor: String
    init(anchor: String = "composer") { self.anchor = anchor }
    var inTransition: Bool { !openFrames.isEmpty }
    var handleRequest: (Edge, CGRect, CGRect)? {
        guard let edge, panels.values.contains(where: { $0.isVisible || (tucked && $0.alphaValue < 0.05) }) else { return nil }
        let bounds = openFrames.isEmpty ? union : openFrames.values.reduce(CGRect.null) { $0.union($1) }
        return bounds.isNull ? nil : (edge, visibleScreen, bounds)
    }

    /// Reserve an interval even while its drawer is open, so revealing one handle
    /// cannot move its neighbour underneath the stationary pointer.
    static func handleFrames(_ requests: [String: CGRect], edge: Edge, screen: CGRect) -> [String: CGRect] {
        let vertical = edge == .left || edge == .right
        let low = vertical ? screen.minY : screen.minX
        let high = vertical ? screen.maxY : screen.maxX
        let count = CGFloat(requests.count)
        guard count > 0, high > low else { return [:] }
        let gap = min(6, (high - low) / (2 * count))
        let maximum = min(76, (high - low - gap * (count - 1)) / count)
        var sorted: [(String, CGFloat, CGFloat)] = requests.map { key, frame in
            (key, vertical ? frame.midY : frame.midX, min(maximum, vertical ? frame.height : frame.width))
        }
        sorted.sort { a, b in a.1 == b.1 ? a.0 < b.0 : a.1 < b.1 }
        var starts: [CGFloat] = []
        var cursor = low
        for (_, middle, length) in sorted {
            let start = max(cursor, middle - length / 2)
            starts.append(start)
            cursor = start + length + gap
        }
        cursor = high
        let span = vertical ? screen.width : screen.height
        let clearance = min(handleClearance, max(0, span - thickness))
        var result: [String: CGRect] = [:]
        for i in sorted.indices.reversed() {
            let (key, _, length) = sorted[i]
            let start = min(starts[i], cursor - length)
            result[key] = vertical
                ? CGRect(
                    x: edge == .left ? screen.minX + clearance : screen.maxX - thickness - clearance,
                    y: start, width: thickness, height: length)
                : CGRect(
                    x: start,
                    y: edge == .bottom ? screen.minY + clearance : screen.maxY - thickness - clearance,
                    width: length, height: thickness)
            cursor = start - gap
        }
        return result
    }

    /// The pointer is still on an open drawer when it is over a panel, the handle,
    /// or the gap between them, and for `leaveMargin` points beyond that shape.
    static func covers(_ point: CGPoint, panels: [CGRect], handle: CGRect?) -> Bool {
        var zone = CGRect.null
        if let handle, handle.width >= 1, handle.height >= 1 { zone = zone.union(handle) }
        for panel in panels where panel.width >= 1 && panel.height >= 1 { zone = zone.union(panel) }
        guard !zone.isNull else { return false }
        return zone.insetBy(dx: -leaveMargin, dy: -leaveMargin).contains(point)
    }

    /// Park the group outside the whole display, not merely outside the visible
    /// area. The visible area stops at the Dock and the menu bar, so stopping
    /// there leaves the group on screen under the pointer.
    static func offscreenShift(for group: CGRect, on edge: Edge, screen: CGRect) -> CGPoint {
        switch edge {
        case .left: return CGPoint(x: screen.minX - group.maxX, y: 0)
        case .right: return CGPoint(x: screen.maxX - group.minX, y: 0)
        case .bottom: return CGPoint(x: 0, y: screen.minY - group.maxY)
        case .top: return CGPoint(x: 0, y: screen.maxY - group.minY)
        }
    }

    static func attachment(_ frame: CGRect, on host: RailDisplay, among displays: [RailDisplay]) -> Edge? {
        let v = host.visible
        let distances: [(Edge, CGFloat)] = [(.left,abs(frame.minX-v.minX)),(.right,abs(frame.maxX-v.maxX)),
                                             (.bottom,abs(frame.minY-v.minY)),(.top,abs(frame.maxY-v.maxY))]
        let eligible = distances.filter { pair in
            pair.1 <= 12 && !SeamDetector.isSharedEdge(host.frame, edge: pair.0, among: displays.map(\.frame))
        }
        return eligible.min { $0.1 < $1.1 }?.0
    }
    private var panels: [String: NSWindow] { owner?.edgeWindows(for: anchor) ?? [:] }
    private var union: CGRect { panels.values.map(\.frame).reduce(.null) { $0.union($1) } }

    func expandedFrame(_ id: String) -> CGRect? { openFrames[id] }
    func restore(_ value: String?, sleeping: Bool) {
        let displays = owner?.displayProvider() ?? []
        guard let value, let saved = Edge(rawValue:value), edge != saved,
              let display = DisplayGeometry.hostScreen(for:union,among:displays) else { return }
        guard !SeamDetector.isSharedEdge(display.frame,edge:saved,among:displays.map(\.frame)) else {
            owner?.persistEdge(nil,tucked:false,anchor:anchor)
            return
        }
        visibleScreen = display.visible
        screenFrame = display.frame
        edge = saved
        alignToEdge()
        if autoHide && sleeping && owner?.editing != true { slide(hide:true) } else { activity() }
    }

    func landed() {
        reset()
        let displays = owner?.displayProvider() ?? []
        let bounds = union
        guard !bounds.isNull, let host = DisplayGeometry.hostScreen(for: bounds, among: displays),
              let selected = Self.attachment(bounds, on: host, among: displays) else { return }
        edge = selected
        owner?.persistEdge(selected,tucked:false,anchor:anchor)
        alignToEdge()
        activity()
    }

    func alignToEdge() {
        let bounds = union
        guard !bounds.isNull, let selected = edge,
              let host = DisplayGeometry.hostScreen(for:bounds,among:owner?.displayProvider() ?? []) else { return }
        visibleScreen = host.visible
        screenFrame = host.frame
        let delta: CGPoint
        switch selected {
        case .left: delta = CGPoint(x: host.visible.minX - bounds.minX, y: 0)
        case .right: delta = CGPoint(x: host.visible.maxX - bounds.maxX, y: 0)
        case .top: delta = CGPoint(x: 0, y: host.visible.maxY - bounds.maxY)
        case .bottom: delta = CGPoint(x: 0, y: host.visible.minY - bounds.minY)
        }
        let shiftAll = {
            for panel in self.panels.values {
                panel.setFrameOrigin(CGPoint(x: panel.frame.minX + delta.x, y: panel.frame.minY + delta.y))
            }
        }
        if let owner { owner.performAssemblyBatch(shiftAll) } else { shiftAll() }
        owner?.positionHandles()
    }

    func activity(at location: CGPoint? = nil, draggingFiles: Bool? = nil) {
        guard autoHide, edge != nil, let owner else { return }
        let point = location ?? owner.pointerLocation()
        // A window parked fully past the display edge can report itself as not visible.
        // It is still this drawer; restoring it would pop the group back out.
        let group = panels.values.filter { $0.isVisible || (tucked && $0.alphaValue < 0.05) }
        guard !group.isEmpty else {
            retraction.stop(); restoreForLayout(); return
        }
        let strip = parkedHandle()
        let overHandle = handle?.isVisible == true && strip?.insetBy(dx:-1,dy:-1).contains(point) == true
        // Offscreen frames are not part of the hover shape, or the Dock band would count as inside.
        let livePanels = tucked ? [] : group.map(\.frame)
        let over = Self.covers(point, panels: livePanels, handle: strip) || owner.overEdgeAccessory(anchor, point)
        let protected = owner.editing || owner.menuTracking || owner.openPanelActive || TerminalAnswerInput.modalActive || group.contains {
            guard let panel = $0 as? ModulePanel else { return false }
            return panel.dragging || owner.protectsEditor(in: panel.moduleID, key: panel.isKeyWindow)
        }
        if over || overHandle { visited = true }
        let newlyExpanded = !expanded && owner.edgeExpanded(anchor)
        expanded = owner.edgeExpanded(anchor)
        if (handle?.contentView as? OrbFileDropView)?.trackingFiles == true { retraction.stop(); return }
        if tucked {
            // MouseWatch can see Finder reach the handle before AppKit calls draggingEntered.
            // Let that callback own the reveal, so the destination survives a stationary drop.
            if anchor == "composer", overHandle, !protected, !newlyExpanded,
               draggingFiles ?? (location == nil && OrbFileDropView.pointerCarriesFiles) { return }
            if newlyExpanded || overHandle || protected { slide(hide:false) }
            return
        }
        guard movement == nil else { return }
        retraction.observe(inside: protected || over || (!visited && owner.edgeExpanded(anchor)), delay: visited ? DrawerRetraction.exitDelay : 3,
                           sample: { [weak self] in self?.activity() }, hide: { [weak self] in self?.slide(hide:true) })
    }

    func escape() {
        guard autoHide, let owner, !owner.editing, !owner.menuTracking, !owner.openPanelActive, !TerminalAnswerInput.modalActive, !tucked,
              !panels.values.contains(where: { ($0 as? ModulePanel)?.dragging == true }) else { return }
        slide(hide:true)
    }

    /// Explicitly wake a tucked edge drawer (e.g. when opening pending questions).
    func wake() {
        guard edge != nil else { return }
        visited = false
        if tucked {
            slide(hide: false)
        } else {
            activity()
        }
    }

    private func parkedHandle() -> CGRect? {
        if let frame = handle?.frame, frame.width >= 1, frame.height >= 1 { return frame }
        guard let edge else { return nil }
        let bounds = openFrames.isEmpty ? union : openFrames.values.reduce(CGRect.null) { $0.union($1) }
        guard !bounds.isNull, !visibleScreen.isEmpty else { return nil }
        return Self.handleFrames([anchor: bounds], edge: edge, screen: visibleScreen)[anchor]
    }

    private func offscreenShift(for full: CGRect, on edge: Edge) -> CGPoint {
        let limit = screenFrame.isEmpty ? visibleScreen : screenFrame
        return Self.offscreenShift(for: full, on: edge, screen: limit)
    }

    private func slide(hide: Bool) {
        guard (!hide || autoHide), let edge, hide != tucked, !panels.isEmpty else { return }
        retraction.stop()
        movement?.cancel()
        slideGeneration += 1
        let generation = slideGeneration
        slideSettled = false
        tucked = hide
        if hide { visited = false; owner?.dismissEdgeAccessories(anchor) }
        owner?.persistEdge(edge,tucked:hide,anchor:anchor)
        let group = panels
        if hide {
            owner?.floatingDrag.cancelGroup(group, at: owner?.pointerLocation() ?? .zero)
            openFrames = group.mapValues(\.frame)
            group.values.forEach { ($0 as? ModulePanel)?.edgeTransition = true }
        }
        let full = openFrames.values.reduce(CGRect.null) { $0.union($1) }
        let shift = offscreenShift(for: full, on: edge)
        if hide {
            let panel = handle ?? makeHandle()
            handle = panel; owner?.positionHandles(); panel.orderFrontRegardless()
        } else {
            if (handle?.contentView as? OrbFileDropView)?.trackingFiles != true { handle?.orderOut(nil) }
            group.values.forEach { $0.ignoresMouseEvents = false }
        }
        let initial = group.mapValues(\.frame)
        movement = Task { [weak self] in
            guard let self else { return }
            let fade = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            let duration = fade ? 0.14 : ModuleAppearance.seconds("snap")
            let start = CACurrentMediaTime()
            repeat {
                if Task.isCancelled || self.slideGeneration != generation { return }
                let t = duration == 0 ? 1 : min(1,(CACurrentMediaTime()-start)/duration)
                let f = 1-pow(1-t,3)
                for (key, panel) in group {
                    guard let base = openFrames[key], let from = initial[key] else { continue }
                    let goal = hide ? base.offsetBy(dx:shift.x,dy:shift.y) : base
                    if fade {
                        panel.alphaValue = hide ? 1-f : f
                        if !hide || t == 1 { panel.setFrameOrigin(goal.origin) }
                    } else {
                        panel.alphaValue = 1
                        panel.setFrameOrigin(CGPoint(x:from.minX+(goal.minX-from.minX)*f,y:from.minY+(goal.minY-from.minY)*f))
                    }
                }
                owner?.paintEdgeMovement()
                if t == 1 { break }
                try? await Task.sleep(for:.milliseconds(16))
            } while true
            guard !Task.isCancelled, self.slideGeneration == generation else { return }
            if hide {
                // Including the Dock/menu-bar region must never leave click targets on another Space.
                for panel in group.values { panel.alphaValue = 0; panel.ignoresMouseEvents = true }
                owner?.setEdgeShadowHidden(true, anchor:anchor)
            } else {
                group.values.forEach { ($0 as? ModulePanel)?.edgeTransition = false }; openFrames.removeAll()
                owner?.setEdgeShadowHidden(false, anchor:anchor)
                owner?.edgeDidWake(anchor: anchor)
            }
            movement = nil
            slideSettled = true
            activity()
        }
    }
    private func makeHandle() -> NSPanel {
        let panel = NSPanel(contentRect:.zero,styleMask:[.borderless,.nonactivatingPanel],backing:.buffered,defer:false)
        panel.isOpaque = false; panel.backgroundColor = .clear; panel.hasShadow = false
        panel.hidesOnDeactivate = false; panel.becomesKeyOnlyIfNeeded = true; panel.isReleasedWhenClosed = false; panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces,.fullScreenAuxiliary,.stationary,.ignoresCycle]
        let view = OrbFileDropView()
        if anchor == "composer" {
            view.acceptComposerFiles(owner: owner) { [weak self] in self?.wake() }
        }
        view.wantsLayer = true
        view.layer?.cornerRadius = Self.thickness/2
        view.layer?.backgroundColor = ModuleAppearance.systemColor(\.accent).cgColor
        panel.contentView = view
        return panel
    }
    /// Resize or re-align a tucked group silently offscreen without waking or flashing it.
    func updateTuckedFrames(_ next: [String: CGRect]) {
        guard tucked, let edge else { return }
        slideGeneration += 1
        movement?.cancel(); movement = nil
        var aligned = next
        let bounds = aligned.values.reduce(CGRect.null) { $0.union($1) }
        if !bounds.isNull, let host = DisplayGeometry.hostScreen(for: bounds, among: owner?.displayProvider() ?? []) {
            visibleScreen = host.visible
            screenFrame = host.frame
            let delta: CGPoint
            switch edge {
            case .left: delta = CGPoint(x: host.visible.minX - bounds.minX, y: 0)
            case .right: delta = CGPoint(x: host.visible.maxX - bounds.maxX, y: 0)
            case .top: delta = CGPoint(x: 0, y: host.visible.maxY - bounds.maxY)
            case .bottom: delta = CGPoint(x: 0, y: host.visible.minY - bounds.minY)
            }
            if delta != .zero {
                aligned = aligned.mapValues { $0.offsetBy(dx: delta.x, dy: delta.y) }
            }
        }
        openFrames = aligned
        let full = aligned.values.reduce(CGRect.null) { $0.union($1) }
        let shift = full.isNull ? .zero : offscreenShift(for: full, on: edge)
        for (key, panel) in panels {
            guard let base = aligned[key] else { continue }
            (panel as? ModulePanel)?.edgeTransition = true
            panel.alphaValue = 0
            panel.ignoresMouseEvents = true
            let goal = base.offsetBy(dx: shift.x, dy: shift.y)
            if panel.frame != goal { panel.setFrame(goal, display: false) }
        }
        owner?.setEdgeShadowHidden(true, anchor: anchor)
        owner?.positionHandles()
        slideSettled = true
    }
    func restoreForLayout() {
        guard tucked || movement != nil else { return }
        slideGeneration += 1
        movement?.cancel(); movement = nil; tucked = false
        slideSettled = true
        for (key,rect) in openFrames {
            if let p = panels[key] { p.alphaValue = 1; p.setFrameOrigin(rect.origin); (p as? ModulePanel)?.edgeTransition = false; p.ignoresMouseEvents = false }
        }
        openFrames.removeAll(); handle?.orderOut(nil); owner?.setEdgeShadowHidden(false, anchor:anchor)
    }
    func resumeSleepAfterLayout() { if edge != nil { slide(hide:true) } }
    func reset() {
        retraction.stop(); visited = false; expanded = false; edge = nil
        restoreForLayout()
        handle?.orderOut(nil)
    }
}
