import AppKit
import FleetCore

/// When a floating module assembly sits away from any screen edge (not edge-docked),
/// losing focus or clicking outside collapses the assembly into a compact circular orb.
/// Clicking the orb expands it back in place (clamped inside the visible screen);
/// dragging the orb moves it freely and hands off to `ComposerScreenEdge` upon touching an edge.
///
/// The drop point is remembered on its display. Expanding may shove the assembly
/// back inside the visible screen, but collapsing returns the orb to that drop
/// unless the user dragged the expanded anchor panel to a new place.
@MainActor
final class ComposerOrb {
    static let diameter: CGFloat = 48
    static let dragThreshold: CGFloat = 4

    /// Orb center relative to the host screen's visible origin, so a moved display keeps the drop.
    struct RestingPlace: Codable, Equatable {
        var screenID: String?
        var offsetX: Double
        var offsetY: Double
    }

    let anchor: String
    weak var owner: ModuleWindows?
    private(set) var collapsed = false
    private(set) var panel: ComposerOrbPanel?
    private(set) var openFrames: [String: CGRect] = [:]
    private(set) var restingPlace: RestingPlace?
    /// Anchor frame after the last expand or expanded drag. A same-size origin change is a user drag.
    private var expandedBaseline: CGRect?
    private var monitors: [Any] = []

    init(anchor: String = "composer") {
        self.anchor = anchor
    }

    var orbFrame: CGRect? {
        guard collapsed, let panel, panel.isVisible else { return nil }
        return panel.frame
    }

    func expandedFrame(_ id: String) -> CGRect? {
        openFrames[id]
    }

    private var groupPanels: [String: ModulePanel] {
        owner?.moduleGroup(anchor) ?? [:]
    }

    private var anchorPanel: ModulePanel? {
        guard let owner else { return nil }
        if let direct = owner.panels[anchor] { return direct }
        return groupPanels.min(by: { $0.key < $1.key })?.value
    }

    private var edgeController: ComposerScreenEdge? {
        owner?.edgeController(for: anchor)
    }

    private var autoCollapsesOnFocusLoss: Bool {
        if anchor == "composer" { return owner?.panels["composer"] != nil }
        return groupPanels.count > 1
    }

    // MARK: - Pure geometry helpers

    static func orbFrame(around composer: CGRect, in visible: CGRect) -> CGRect {
        orbFrame(centeredAt: CGPoint(x: composer.midX, y: composer.midY), in: visible)
    }

    static func orbFrame(centeredAt center: CGPoint, in visible: CGRect) -> CGRect {
        let size = diameter
        let rawX = (center.x - size / 2).rounded()
        let rawY = (center.y - size / 2).rounded()
        guard !visible.isEmpty else { return CGRect(x: rawX, y: rawY, width: size, height: size) }
        let x = min(max(visible.minX, rawX), visible.maxX - size)
        let y = min(max(visible.minY, rawY), visible.maxY - size)
        return CGRect(x: x, y: y, width: size, height: size)
    }

    static func restingPlace(for orb: CGRect, among screens: [RailDisplay]) -> RestingPlace? {
        guard let host = DisplayGeometry.hostScreen(for: orb, among: screens) else { return nil }
        return RestingPlace(
            screenID: host.id,
            offsetX: Double(orb.midX - host.visible.minX),
            offsetY: Double(orb.midY - host.visible.minY)
        )
    }

    static func orbFrame(resting: RestingPlace, among screens: [RailDisplay]) -> CGRect? {
        guard let id = resting.screenID, let host = screens.first(where: { $0.id == id }), !host.visible.isEmpty else {
            return nil
        }
        let center = CGPoint(x: host.visible.minX + CGFloat(resting.offsetX), y: host.visible.minY + CGFloat(resting.offsetY))
        return orbFrame(centeredAt: center, in: host.visible)
    }

    /// A drag keeps the anchor size and moves its origin. Growing the text field changes the size instead.
    static func userTranslated(_ before: CGRect, to after: CGRect) -> Bool {
        let sizeSame = abs(after.width - before.width) < 1 && abs(after.height - before.height) < 1
        let moved = hypot(after.origin.x - before.origin.x, after.origin.y - before.origin.y) > 1
        return sizeSame && moved
    }

    static func expandedFrames(
        from open: [String: CGRect], anchor: String = "composer", centeredAt center: CGPoint, in visible: CGRect
    ) -> [String: CGRect] {
        guard !open.isEmpty else { return [:] }
        let base = open[anchor] ?? open["composer"] ?? open.values.reduce(CGRect.null) { $0.union($1) }
        guard !base.isNull else { return open }
        let shiftX = (center.x - base.midX).rounded()
        let shiftY = (center.y - base.midY).rounded()
        var shifted = open.mapValues { $0.offsetBy(dx: shiftX, dy: shiftY) }
        let union = shifted.values.reduce(CGRect.null) { $0.union($1) }
        guard !union.isNull, !visible.isEmpty else { return shifted }
        var clampX: CGFloat = 0
        var clampY: CGFloat = 0
        if union.minX < visible.minX { clampX = visible.minX - union.minX }
        else if union.maxX > visible.maxX { clampX = visible.maxX - union.maxX }
        if union.minY < visible.minY { clampY = visible.minY - union.minY }
        else if union.maxY > visible.maxY { clampY = visible.maxY - union.maxY }
        if clampX != 0 || clampY != 0 {
            shifted = shifted.mapValues { $0.offsetBy(dx: clampX.rounded(), dy: clampY.rounded()) }
        }
        return shifted
    }

    static func edgeSnappedFrames(
        from open: [String: CGRect],
        anchor: String = "composer",
        edge: SeamDetector.Edge,
        centeredAt center: CGPoint,
        in visible: CGRect
    ) -> [String: CGRect] {
        var result = expandedFrames(from: open, anchor: anchor, centeredAt: center, in: visible)
        let union = result.values.reduce(CGRect.null) { $0.union($1) }
        guard !union.isNull, !visible.isEmpty else { return result }
        let delta: CGPoint
        switch edge {
        case .left: delta = CGPoint(x: visible.minX - union.minX, y: 0)
        case .right: delta = CGPoint(x: visible.maxX - union.maxX, y: 0)
        case .top: delta = CGPoint(x: 0, y: visible.maxY - union.maxY)
        case .bottom: delta = CGPoint(x: 0, y: visible.minY - union.minY)
        }
        if delta != .zero {
            result = result.mapValues { $0.offsetBy(dx: delta.x.rounded(), dy: delta.y.rounded()) }
        }
        return result
    }

    // MARK: - Triggers & Monitors

    var canCollapse: Bool {
        guard let owner,
              !collapsed,
              !PreviewCapture.floatingPlaneDemo,
              !owner.editing,
              !owner.menuTracking,
              !owner.openPanelActive,
              !TerminalAnswerInput.modalActive,
              let edge = edgeController,
              edge.edge == nil,
              !edge.tucked
        else { return false }
        let group = groupPanels
        if anchor == "composer" {
            guard let composer = owner.panels["composer"],
                  composer.isVisible,
                  composer.alphaValue > 0.01,
                  !group.values.contains(where: \.dragging)
            else { return false }
            return true
        }
        guard group.count > 1,
              group.values.contains(where: { $0.isVisible && $0.alphaValue > 0.01 }),
              !group.values.contains(where: \.dragging)
        else { return false }
        return true
    }

    func syncMonitors() {
        let shouldWatch = autoCollapsesOnFocusLoss
            && owner?.editing != true
            && edgeController?.edge == nil
            && !collapsed
            && !PreviewCapture.floatingPlaneDemo
        if shouldWatch && monitors.isEmpty {
            let mask: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
            if let global = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.handleOutsideClick(screenPoint: NSEvent.mouseLocation, window: nil)
                }
            }) {
                monitors.append(global)
            }
            if let local = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
                MainActor.assumeIsolated {
                    self?.handleOutsideClick(screenPoint: NSEvent.mouseLocation, window: event.window)
                }
                return event
            }) {
                monitors.append(local)
            }
        } else if !shouldWatch && !monitors.isEmpty {
            monitors.forEach(NSEvent.removeMonitor)
            monitors.removeAll()
        }
    }

    private var groupHasMarkedText: Bool {
        groupPanels.values.contains { ($0.firstResponder as? NSTextInputClient)?.hasMarkedText() == true }
    }

    func handleOutsideClick(screenPoint: CGPoint, window: NSWindow?) {
        // 图钉只挡「自动缩回」（点别处、失焦）；Esc 是用户主动收起，照常缩。
        guard autoCollapsesOnFocusLoss, canCollapse, !groupHasMarkedText, let owner, !owner.floatingPin.pinned else { return }
        if let window {
            if owner.isGroupAssemblyWindow(window, anchor: anchor) { return }
            if window.level.rawValue >= NSWindow.Level.popUpMenu.rawValue { return }
        } else if owner.isPointInGroupAssembly(screenPoint, anchor: anchor) {
            return
        }
        collapse()
    }

    func handleFocusLoss(resignedID: ObjectIdentifier?, deactivating: Bool) {
        guard autoCollapsesOnFocusLoss, canCollapse, !groupHasMarkedText, let owner, !owner.floatingPin.pinned else { return }
        if deactivating {
            collapse()
            return
        }
        guard let resignedID, owner.isGroupAssemblyWindowID(resignedID, anchor: anchor) else { return }
        if let nextKey = NSApp.keyWindow, !owner.isGroupAssemblyWindow(nextKey, anchor: anchor) {
            collapse()
        }
    }

    func escape() {
        guard canCollapse, let owner else { return }
        // Let Escape dismiss an open detail/modal first before collapsing the assembly.
        if owner.detail?.isVisible == true || (anchor == "composer" && owner.drawer?.dockDetailPanel?.isVisible == true) {
            return
        }
        collapse()
    }

    // MARK: - Collapse / Expand / Drag

    func collapse(animated: Bool = true) {
        guard panel?.orbView.trackingFiles != true, canCollapse, let owner, let primary = anchorPanel else { return }
        owner.dismissEdgeAccessories(anchor)
        let group = groupPanels
        guard !group.isEmpty else { return }
        let displays = owner.displayProvider()
        let visible = DisplayGeometry.hostScreen(for: primary.frame, among: displays)?.visible ?? primary.frame
        if let baseline = expandedBaseline, Self.userTranslated(baseline, to: primary.frame) {
            restingPlace = Self.restingPlace(for: Self.orbFrame(around: primary.frame, in: visible), among: displays)
        }
        expandedBaseline = nil
        openFrames = group.mapValues(\.frame)

        let orbRect: CGRect
        if let restingPlace, let remembered = Self.orbFrame(resting: restingPlace, among: displays) {
            orbRect = remembered
        } else {
            orbRect = Self.orbFrame(around: primary.frame, in: visible)
            restingPlace = Self.restingPlace(for: orbRect, among: displays)
        }

        collapsed = true
        syncMonitors()

        for panel in group.values {
            panel.edgeTransition = true
            panel.alphaValue = 0
            panel.ignoresMouseEvents = true
        }
        owner.setEdgeShadowHidden(true, anchor: anchor)

        let orb = ensurePanel()
        orb.appearance = primary.appearance
        orb.setFrame(orbRect, display: true)
        orb.orbView.updateTooltip(language: owner.language, isComposer: anchor == "composer")
        orb.orbView.nearEdge = false
        orb.orderFrontRegardless()
        orb.invalidateShadow()

        if animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            let fade = CABasicAnimation(keyPath: "opacity")
            fade.fromValue = 0.0
            fade.toValue = 1.0
            fade.duration = 0.14
            fade.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 1, 0.3, 1)
            let pop = CABasicAnimation(keyPath: "transform.scale")
            pop.fromValue = 0.78
            pop.toValue = 1.0
            pop.duration = 0.16
            pop.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 1, 0.3, 1)
            orb.orbView.layer?.add(fade, forKey: "orbFade")
            orb.orbView.layer?.add(pop, forKey: "orbPop")
        }

        owner.groupOrbDidChange(anchor: anchor)
    }

    func expand(focus: Bool = true, animated: Bool = true) {
        guard collapsed, let owner else { return }
        let group = groupPanels
        let orbCenter: CGPoint
        if let orb = panel {
            orbCenter = CGPoint(x: orb.frame.midX, y: orb.frame.midY)
        } else if let primary = openFrames[anchor] ?? openFrames.values.first {
            orbCenter = CGPoint(x: primary.midX, y: primary.midY)
        } else {
            orbCenter = .zero
        }

        let displays = owner.displayProvider()
        let anchorRect = panel?.frame ?? openFrames[anchor] ?? CGRect(origin: orbCenter, size: CGSize(width: 1, height: 1))
        let visible = DisplayGeometry.hostScreen(for: anchorRect, among: displays)?.visible ?? anchorRect
        let targetFrames = Self.expandedFrames(from: openFrames, anchor: anchor, centeredAt: orbCenter, in: visible)

        collapsed = false
        if panel?.orbView.trackingFiles != true { panel?.orderOut(nil) }
        openFrames.removeAll()

        owner.performAssemblyBatch {
            for (key, panel) in group {
                if let rect = targetFrames[key] {
                    panel.setFrame(rect, display: true)
                }
            }
            for panel in group.values {
                panel.edgeTransition = false
                panel.alphaValue = 1
                panel.ignoresMouseEvents = false
                if animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
                    let fade = CABasicAnimation(keyPath: "opacity")
                    fade.fromValue = 0.25
                    fade.toValue = 1.0
                    fade.duration = 0.14
                    fade.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 1, 0.3, 1)
                    panel.contentView?.layer?.add(fade, forKey: "orbExpand")
                }
            }
        }

        owner.setEdgeShadowHidden(false, anchor: anchor)
        owner.groupOrbDidExpand(anchor: anchor, focus: focus)
        expandedBaseline = anchorPanel?.frame
        syncMonitors()
    }

    func noteExpandedBaseline() {
        guard !collapsed, let frame = anchorPanel?.frame else { return }
        expandedBaseline = frame
    }

    /// The expanded assembly was moved as a whole. Remember that place instead of the previous orb drop.
    func commitExpandedTranslation() {
        guard !collapsed, let owner, let primary = anchorPanel else { return }
        if let baseline = expandedBaseline, !Self.userTranslated(baseline, to: primary.frame) { return }
        let displays = owner.displayProvider()
        let visible = DisplayGeometry.hostScreen(for: primary.frame, among: displays)?.visible ?? primary.frame
        restingPlace = Self.restingPlace(for: Self.orbFrame(around: primary.frame, in: visible), among: displays)
        expandedBaseline = primary.frame
    }

    func adoptResting(_ place: RestingPlace?) {
        restingPlace = place
    }

    func updateCollapsedFrames(_ next: [String: CGRect]) {
        guard collapsed, let owner else { return }
        openFrames = next
        for panel in groupPanels.values {
            panel.edgeTransition = true
            panel.alphaValue = 0
            panel.ignoresMouseEvents = true
        }
        owner.setEdgeShadowHidden(true, anchor: anchor)
    }

    func syncAppearance() {
        guard let panel, let primary = anchorPanel else { return }
        panel.appearance = primary.appearance
        panel.orbView.needsDisplay = true
        panel.invalidateShadow()
    }

    func restoreForLayout() {
        guard collapsed else { return }
        expand(focus: false, animated: false)
    }

    func reset() {
        monitors.forEach(NSEvent.removeMonitor)
        monitors.removeAll()
        owner?.floatingDrag.cancelGroup(groupPanels, at: owner?.pointerLocation() ?? .zero)
        if collapsed {
            let panels = groupPanels
            let apply = {
                for (key, panel) in panels {
                    if let rect = self.openFrames[key] { panel.setFrame(rect, display: false) }
                }
                for panel in panels.values {
                    panel.edgeTransition = false
                    panel.alphaValue = 1
                    panel.ignoresMouseEvents = false
                }
            }
            if let owner { owner.performAssemblyBatch(apply) } else { apply() }
        }
        collapsed = false
        openFrames.removeAll()
        expandedBaseline = nil
        restingPlace = nil
        panel?.orderOut(nil)
    }

    // MARK: - Orb drag handling

    func dragOrb(to origin: CGPoint) {
        guard collapsed, let owner, let orb = panel else { return }
        let displays = owner.displayProvider()
        let proposed = CGRect(origin: origin, size: orb.frame.size)
        let host = DisplayGeometry.hostScreen(for: proposed, among: displays)
        let fitted: CGRect
        if let visible = host?.visible, !visible.isEmpty {
            fitted = CGRect(
                x: min(max(visible.minX, proposed.minX.rounded()), visible.maxX - proposed.width),
                y: min(max(visible.minY, proposed.minY.rounded()), visible.maxY - proposed.height),
                width: proposed.width,
                height: proposed.height
            )
        } else {
            fitted = proposed
        }
        orb.setFrame(fitted, display: true)
        if let host {
            orb.orbView.nearEdge = ComposerScreenEdge.attachment(fitted, on: host, among: displays) != nil
        } else {
            orb.orbView.nearEdge = false
        }
        if anchor == "composer" { owner.drawer?.placeDock() }
    }

    func finishOrbDrag(moved: Bool) {
        guard collapsed, let owner, let orb = panel else { return }
        orb.orbView.nearEdge = false
        if !moved {
            expand(focus: true, animated: true)
            return
        }
        let displays = owner.displayProvider()
        let center = CGPoint(x: orb.frame.midX, y: orb.frame.midY)
        guard let host = DisplayGeometry.hostScreen(for: orb.frame, among: displays) else {
            if anchor == "composer" { owner.drawer?.placeDock() }
            return
        }
        if let edge = ComposerScreenEdge.attachment(orb.frame, on: host, among: displays) {
            let snapped = Self.edgeSnappedFrames(
                from: openFrames, anchor: anchor, edge: edge, centeredAt: center, in: host.visible
            )
            collapsed = false
            restingPlace = nil
            expandedBaseline = nil
            orb.orderOut(nil)
            openFrames.removeAll()
            let panels = groupPanels
            owner.performAssemblyBatch {
                for (key, panel) in panels {
                    if let rect = snapped[key] { panel.setFrame(rect, display: true) }
                }
                for panel in panels.values {
                    panel.edgeTransition = false
                    panel.alphaValue = 1
                    panel.ignoresMouseEvents = false
                }
            }
            owner.setEdgeShadowHidden(false, anchor: anchor)
            owner.groupOrbDidSnapToEdge(anchor: anchor)
            syncMonitors()
            return
        }
        // Dropped away from any screen edge: stay collapsed at the new position and update expanded frames.
        restingPlace = Self.restingPlace(for: orb.frame, among: displays)
        openFrames = Self.expandedFrames(from: openFrames, anchor: anchor, centeredAt: center, in: host.visible)
        owner.groupOrbDidMove(anchor: anchor)
    }

    private func ensurePanel() -> ComposerOrbPanel {
        if let panel { return panel }
        let created = ComposerOrbPanel(size: Self.diameter)
        if anchor == "composer" {
            created.orbView.acceptComposerFiles(owner: owner) { [weak self] in self?.expand(focus: false, animated: false) }
        }
        created.orbView.onDrag = { [weak self] origin in self?.dragOrb(to: origin) }
        created.orbView.onDrop = { [weak self] moved in self?.finishOrbDrag(moved: moved) }
        created.orbView.contextMenuProvider = { [weak self] in
            guard let self else { return nil }
            return self.owner?.accessoryMenu(for: self.anchor)
        }
        panel = created
        return created
    }
}

@MainActor
final class ComposerOrbPanel: NSPanel {
    let orbView: ComposerOrbView

    init(size: CGFloat) {
        orbView = ComposerOrbView(frame: CGRect(x: 0, y: 0, width: size, height: size))
        super.init(
            contentRect: CGRect(x: 0, y: 0, width: size, height: size),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        level = .floating
        animationBehavior = .none
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isMovable = false
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        contentView = orbView
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func makeKey() {}
    override func makeKeyAndOrderFront(_ sender: Any?) { orderFrontRegardless() }
}

@MainActor
final class ComposerOrbView: OrbFileDropView {
    var onDrag: ((CGPoint) -> Void)?
    var onDrop: ((Bool) -> Void)?
    var contextMenuProvider: (() -> NSMenu?)?

    var nearEdge = false { didSet { if oldValue != nearEdge { needsDisplay = true } } }
    private var hovered = false { didSet { if oldValue != hovered { needsDisplay = true } } }
    private var pressed = false { didSet { if oldValue != pressed { needsDisplay = true } } }
    private var tracking: NSTrackingArea?
    private var startMouse = CGPoint.zero
    private var startOrigin = CGPoint.zero
    private var moved = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not supported")
    }

    func updateTooltip(language: String, isComposer: Bool = true) {
        if isComposer {
            toolTip = L("点击展开浮动输入框 · 拖动可移位或吸附屏幕边缘", "Click to expand composer · Drag to move or snap to edge", language)
        } else {
            toolTip = L("点击展开浮动模块组 · 拖动可移位或吸附屏幕边缘", "Click to expand module group · Drag to move or snap to edge", language)
        }
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
        window?.invalidateShadow()
    }

    override func updateTrackingAreas() {
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.activeAlways, .mouseEnteredAndExited, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        tracking = area
        super.updateTrackingAreas()
    }

    override func mouseEntered(with event: NSEvent) { hovered = true }
    override func mouseExited(with event: NSEvent) { hovered = false }

    override func menu(for event: NSEvent) -> NSMenu? {
        contextMenuProvider?()
    }

    override func mouseDown(with event: NSEvent) {
        guard let window else { return }
        pressed = true
        startMouse = NSEvent.mouseLocation
        startOrigin = window.frame.origin
        moved = false
    }

    override func mouseDragged(with event: NSEvent) {
        let now = NSEvent.mouseLocation
        let dx = now.x - startMouse.x
        let dy = now.y - startMouse.y
        if !moved && hypot(dx, dy) >= ComposerOrb.dragThreshold {
            moved = true
        }
        guard moved else { return }
        onDrag?(CGPoint(x: startOrigin.x + dx, y: startOrigin.y + dy))
    }

    override func mouseUp(with event: NSEvent) {
        pressed = false
        onDrop?(moved)
        moved = false
    }

    override func draw(_ dirtyRect: NSRect) {
        let dark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let inset: CGFloat = pressed ? 1.5 : 0.75
        let circleRect = bounds.insetBy(dx: inset, dy: inset)
        let circle = NSBezierPath(ovalIn: circleRect)

        // Glassy circular fill with subtle top-to-bottom depth
        let topFill = dark
            ? NSColor(srgbRed: 41.0 / 255, green: 45.0 / 255, blue: 55.0 / 255, alpha: 0.96)
            : NSColor(srgbRed: 255.0 / 255, green: 255.0 / 255, blue: 255.0 / 255, alpha: 0.97)
        let bottomFill = dark
            ? NSColor(srgbRed: 24.0 / 255, green: 27.0 / 255, blue: 34.0 / 255, alpha: 0.96)
            : NSColor(srgbRed: 241.0 / 255, green: 245.0 / 255, blue: 249.0 / 255, alpha: 0.97)
        if let gradient = NSGradient(starting: topFill, ending: bottomFill) {
            gradient.draw(in: circle, angle: -90)
        } else {
            topFill.setFill()
            circle.fill()
        }

        // Crisp hairline outer ring (highlights accent blue when approaching screen edge)
        let ringColor: NSColor
        let ringWidth: CGFloat
        if nearEdge {
            ringColor = dark
                ? NSColor(srgbRed: 96.0 / 255, green: 165.0 / 255, blue: 250.0 / 255, alpha: 0.96)
                : NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 0.92)
            ringWidth = 2.0
        } else if hovered {
            ringColor = dark
                ? NSColor.white.withAlphaComponent(0.32)
                : NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 0.36)
            ringWidth = 1.25
        } else {
            ringColor = dark
                ? NSColor.white.withAlphaComponent(0.20)
                : NSColor(srgbRed: 15.0 / 255, green: 23.0 / 255, blue: 42.0 / 255, alpha: 0.14)
            ringWidth = 1.0
        }
        ringColor.setStroke()
        circle.lineWidth = ringWidth
        circle.stroke()

        // Starfix 3-bar brand mark centered cleanly inside the orb
        let barColor = dark
            ? NSColor(srgbRed: 96.0 / 255, green: 165.0 / 255, blue: 250.0 / 255, alpha: 1.0)
            : NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 1.0)
        let heights: [CGFloat] = [9, 16, 11]
        let barW: CGFloat = 4.6
        let gap: CGFloat = 2.8
        let totalW = barW * 3 + gap * 2
        let startX = (bounds.width - totalW) / 2
        let baseY = (bounds.height - 16) / 2
        barColor.setFill()
        for (idx, h) in heights.enumerated() {
            let rect = CGRect(
                x: startX + CGFloat(idx) * (barW + gap),
                y: baseY,
                width: barW,
                height: h
            )
            NSBezierPath(roundedRect: rect, xRadius: 2.2, yRadius: 2.2).fill()
        }
    }
}
