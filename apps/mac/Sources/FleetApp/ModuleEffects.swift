import AppKit
import FleetCore

/// A group has one alpha mask for its shadows, and an optional edit-only joint at each seam.
@MainActor
final class ModuleEffects {
    struct Seam {
        let a: String, b: String
        let hit: CGRect
        let vertical: Bool
    }
    var attachedFrames:[CGRect]=[]
    private var shadows: [String: NSPanel] = [:]
    private var joints: [String: NSPanel] = [:]
    private let namePanel = makePanel(interactive: true)
    private weak var named: ModulePanel?
    private var labelExit: Task<Void, Never>?
    func showLabel(_ panel: ModulePanel) {
        labelExit?.cancel()
        named = panel
        let button = ModuleLabel(title: "⠿  " + panel.title, target: nil, action: nil)
        button.returnHome = { [weak panel] in panel?.returnHome?() }
        button.isBordered = false
        button.font = .systemFont(ofSize: 12, weight: .semibold)
        button.contentTintColor = .white
        button.wantsLayer = true
        button.layer?.cornerRadius = 6
        button.layer?.backgroundColor = ModuleAppearance.ink("fill", appearance: panel.effectiveAppearance).cgColor
        button.toolTip = L("拖动挪位置 · 双击放回原位", "Drag to move · Double click to return", panel.language)
        let width = ceil(button.intrinsicContentSize.width) + 12
        let minY = panel.screen?.visibleFrame.minY ?? 0
        let y = panel.frame.minY - 28 >= minY ? panel.frame.minY - 28 : panel.frame.maxY + 6
        namePanel.contentView = button
        namePanel.setFrame(CGRect(x: panel.frame.midX - width / 2, y: y, width: width, height: 22), display: true)
        namePanel.orderFrontRegardless()
    }
    func leaveLabel(_ panel: ModulePanel) {
        guard named === panel else { return }
        labelExit?.cancel()
        labelExit = Task { [weak self, weak panel] in
            try? await Task.sleep(for: .milliseconds(160))
            guard !Task.isCancelled, let self, let panel, named === panel else { return }
            if !namePanel.frame.contains(NSEvent.mouseLocation) { hideLabel() }
        }
    }
    func hideLabel() {
        labelExit?.cancel()
        named = nil
        namePanel.orderOut(nil)
    }
    func trackLabel(_ point: CGPoint) {
        if let named, !named.frame.union(namePanel.frame).insetBy(dx: -2, dy: -2).contains(point) { hideLabel() }
    }
    let liquidPanel = makePanel(interactive: false)
    private let liquidView = LiquidBridgeView()
    private var liquidExit: Task<Void, Never>?

    var motion = true {
        didSet {
            if !motion {
                liquidExit?.cancel()
                liquidExit = nil
                liquidView.layer?.removeAllAnimations()
                liquidPanel.orderOut(nil)
            }
        }
    }
    /// Only the tiny corridor between facing edges is drawn. It never takes mouse events.
    func bridge(_ moving: CGRect, toward candidates: [CGRect]) {
        guard motion else { return }
        let options = candidates.compactMap { LiquidBridgeView.corridor(moving, $0) }
        guard let (frame, vertical) = options.min(by: {
            ($0.1 ? $0.0.height : $0.0.width) < ($1.1 ? $1.0.height : $1.0.width)
        }) else { finishBridge(); return }
        if liquidExit != nil { liquidView.layer?.removeAllAnimations() }
        liquidExit?.cancel()
        liquidExit = nil
        liquidPanel.alphaValue = 1
        if liquidPanel.contentView !== liquidView { liquidPanel.contentView = liquidView }
        liquidView.vertical = vertical
        liquidView.reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        liquidPanel.setFrame(frame, display: false)
        liquidView.needsDisplay = true
        if !liquidPanel.isVisible { liquidPanel.orderFrontRegardless() }
    }

    func finishBridge() {
        guard liquidPanel.isVisible, liquidExit == nil else { return }
        let layer = liquidView.layer
        if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            let spring = CASpringAnimation(keyPath: liquidView.vertical ? "transform.scale.x" : "transform.scale.y")
            spring.fromValue = 1
            spring.toValue = 0.08
            spring.damping = 12
            spring.stiffness = 210
            spring.duration = 0.32
            layer?.add(spring, forKey: "neck")
        }
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = 1; fade.toValue = 0; fade.duration = 0.32
        fade.fillMode = .forwards; fade.isRemovedOnCompletion = false
        layer?.add(fade, forKey: "bridgeFade")
        liquidExit = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(320))
            guard !Task.isCancelled, let self else { return }
            liquidPanel.orderOut(nil)
            liquidView.layer?.removeAllAnimations()
            liquidExit = nil
        }
    }

    var visibleFeedback:NSPanel? {feedback.isVisible ? feedback : nil}
    private let feedback = makePanel(interactive: false)
    private let tip = NSTextField(labelWithString: "")
    private let outline = NSView()
    private let ghostPanel = makePanel(interactive: false)
    private let ghostCanvas = ModuleGhost()
    func predict(_ frames: [String: CGRect], alignment: ModuleLayout.Alignment) {
        guard !frames.isEmpty else {
            hidePrediction()
            return
        }
        var union = frames.values.reduce(CGRect.null) { $0.union($1) }
        var guides: [(CGPoint, CGPoint, Bool)] = []
        if let g = alignment.vertical {
            guides.append((CGPoint(x: g.coordinate, y: g.start), CGPoint(x: g.coordinate, y: g.end), g.centered))
        }
        if let g = alignment.horizontal {
            guides.append((CGPoint(x: g.start, y: g.coordinate), CGPoint(x: g.end, y: g.coordinate), g.centered))
        }
        for (a, b, _) in guides {
            union = union.union(
                CGRect(
                    x: min(a.x, b.x), y: min(a.y, b.y), width: max(1, abs(a.x - b.x)), height: max(1, abs(a.y - b.y))))
        }
        union = union.insetBy(dx: -2, dy: -2)
        ghostPanel.setFrame(union, display: false)
        if ghostPanel.contentView !== ghostCanvas { ghostPanel.contentView = ghostCanvas }
        if !ghostPanel.isVisible { ghostPanel.orderFrontRegardless() }
        let ghost = ghostPanel.frame
        ghostCanvas.guides = guides.map {
            (
                CGPoint(x: $0.0.x - ghost.minX, y: $0.0.y - ghost.minY),
                CGPoint(x: $0.1.x - ghost.minX, y: $0.1.y - ghost.minY), $0.2
            )
        }
        ghostCanvas.pieces = frames.map {
            ($0.value.offsetBy(dx: -ghost.minX, dy: -ghost.minY), ModuleAppearance.piece($0.key)?.radius ?? 8)
        }
        ghostCanvas.needsDisplay = true
    }
    var split: ((String, String) -> Void)?

    init() {
        tip.textColor = .white
        tip.alignment = .center
        tip.font = .systemFont(ofSize: 12, weight: .semibold)
        tip.wantsLayer = true
        tip.layer?.backgroundColor = ModuleAppearance.systemColor(\.glass).withAlphaComponent(0.85).cgColor
        tip.layer?.cornerRadius = 12
        tip.layer?.masksToBounds = true
        outline.wantsLayer = true
        feedback.contentView?.addSubview(outline)
        feedback.contentView?.addSubview(tip)
    }

    static func makePanel(interactive: Bool) -> NSPanel {
        let p = NSPanel(
            contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isReleasedWhenClosed = false
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = true
        p.ignoresMouseEvents = !interactive || PreviewCapture.floatingPlaneDemo
        p.level = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue - 1)
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        return p
    }

    static func seam(_ a: CGRect, _ b: CGRect) -> (CGRect, Bool)? {
        let gap = ModuleAppearance.length("gap")
        func near(_ distance:CGFloat)->Bool { abs(distance)<1.6 || abs(distance-gap)<1.6 }
        let overlap = ModuleAppearance.length("overlap")
        let minX = max(a.minX, b.minX)
        let maxX = min(a.maxX, b.maxX)
        let minY = max(a.minY, b.minY)
        let maxY = min(a.maxY, b.maxY)
        if maxX - minX >= overlap && (near(a.minY - b.maxY) || near(b.minY - a.maxY)) {
            return (
                CGRect(x: (minX + maxX) / 2 - 11, y: max(a.minY, b.minY) - gap / 2 - 6, width: 22, height: 12), false
            )
        }
        if maxY - minY >= overlap && (near(a.minX - b.maxX) || near(b.minX - a.maxX)) {
            return (
                CGRect(x: max(a.minX, b.minX) - gap / 2 - 6, y: (minY + maxY) / 2 - 11, width: 12, height: 22), true
            )
        }
        return nil
    }

    // Focus changes, including the temporary AppKit full-screen windows,
    // should only repaint shadows. Reordering windows here steals focus.
    func focusChanged(_ keyPanel: ModulePanel?, group: String?) {
        let key = group ?? keyPanel.map { "piece:" + $0.moduleID }
        for (id, shadow) in shadows {
            guard let mask = shadow.contentView as? ModuleShadowMask else { continue }
            mask.focused = id == key
            mask.needsDisplay = true
        }
    }
    func sync(_ panels: [String: ModulePanel], groups: [String: String], editing: Bool) {
        // A group has one ordering/space owner. Keyboard and IME focus stay with
        // the original WebKit/terminal child and the transparent gaps pass through.
        for (key, mask) in shadows {
            for child in mask.childWindows ?? [] {
                guard let piece = child as? ModulePanel else { continue }
                if groups[piece.moduleID] != key || panels[piece.moduleID] !== piece || !piece.isVisible {
                    mask.removeChildWindow(piece)
                }
            }
        }
        var active = Set<String>()
        var joined = Set<String>()
        for (key, entries) in Dictionary(
            grouping: panels.filter { $0.value.isVisible }, by: { groups[$0.key] ?? "piece:" + $0.key })
        {
            active.insert(key)
            let mask = shadows[key] ?? Self.makePanel(interactive: false)
            let canvas = mask.contentView as? ModuleShadowMask ?? ModuleShadowMask()
            let padding = ModuleAppearance.length(
                entries.contains { $0.value.dragging } ? "shadow-lift-padding" : "shadow-padding")
            let rails = !editing && entries.contains(where:{$0.key=="composer"}) ? attachedFrames : []
            let surfaces = entries.map(\.value.frame)+rails
            let union = surfaces.reduce(CGRect.null) { $0.union($1) }.insetBy(
                dx: -padding, dy: -padding)
            if mask.frame != union {
                let intended = entries.map { ($0.value, $0.value.frame.origin) }
                mask.setFrame(union, display: false)
                for (panel, point) in intended where panel.parent === mask && panel.frame.origin != point {
                    panel.setFrameOrigin(point)
                }
            }
            if mask.contentView !== canvas { mask.contentView = canvas }
            canvas.focused = entries.contains { $0.value.isKeyWindow }
            canvas.lifted = entries.contains { $0.value.dragging }
            let allHidden = entries.allSatisfy { $0.value.alphaValue == 0 }
            mask.alphaValue = allHidden ? 0 : 1
            if entries.count > 1 {
                if !allHidden && !mask.isVisible { mask.orderFrontRegardless() }
                for (_, panel) in entries where panel.parent !== mask {
                    panel.parent?.removeChildWindow(panel)
                    mask.addChildWindow(panel, ordered: .above)
                }
            } else if !allHidden, let below = entries.map(\.value).max(by: { $0.orderedIndex < $1.orderedIndex }) {
                mask.order(.below, relativeTo: below.windowNumber)
            }
            // Ordering is what pushes this borderless panel under the menu bar.
            // Place the contour only after that frame has stuck, or the pills
            // get a second empty row below them.
            let placed = mask.frame
            canvas.pieces = entries.flatMap { _, p in
                let pieces = p.silhouette.isEmpty ? [p.moduleView.bounds] : p.silhouette
                return pieces.map {
                    (
                        $0.offsetBy(dx: p.frame.minX - placed.minX, dy: p.frame.minY - placed.minY),
                        ModuleAppearance.piece(p.moduleID)?.radius ?? 8
                    )
                }
            }
            canvas.pieces += rails.map { ($0.offsetBy(dx: -placed.minX, dy: -placed.minY), 14) }
            if !editing && surfaces.count>1 {
                let outline=surfaces.reduce(CGRect.null){$0.union($1)}
                let area=surfaces.reduce(CGFloat.zero){$0+$1.width*$1.height}
                if abs(outline.width*outline.height-area)<outline.width {
                    canvas.pieces=[(outline.offsetBy(dx:-placed.minX,dy:-placed.minY),14)]
                }
            }
            canvas.needsDisplay = true
            shadows[key] = mask
            guard editing && entries.count > 1 else { continue }
            for (i, first) in entries.enumerated() {
                for second in entries.dropFirst(i + 1) {
                    guard let (frame, vertical) = Self.seam(first.value.frame, second.value.frame) else { continue }
                    let pair = [first.key, second.key].sorted()
                    let id = pair.joined(separator: "/")
                    joined.insert(id)
                    let joint = joints[id] ?? Self.makePanel(interactive: true)
                    let button: NSButton
                    if let old = joint.contentView as? ModuleJoint {
                        button = old
                    } else {
                        let b = ModuleJoint()
                        b.actionBlock = { [weak self] in self?.split?(pair[0], pair[1]) }
                        b.isBordered = false
                        b.wantsLayer = true
                        b.layer?.cornerRadius = 6
                        b.image = NSImage(systemSymbolName: "link", accessibilityDescription: "拆开这两块")
                        b.imageScaling = .scaleProportionallyDown
                        b.contentTintColor = .white
                        b.layer?.backgroundColor = ModuleAppearance.systemColor(\.fill).cgColor
                        b.toolTip = "拆开这两块 · Split here"
                        joint.contentView = b
                        button = b
                    }
                    button.image?.size = CGSize(width: vertical ? 10 : 12, height: 10)
                    joint.setFrame(frame, display: true)
                    joint.orderFrontRegardless()
                    joints[id] = joint
                }
            }
        }
        for id in Set(shadows.keys).subtracting(active) { shadows.removeValue(forKey: id)?.orderOut(nil) }
        for id in Set(joints.keys).subtracting(joined) { joints.removeValue(forKey: id)?.orderOut(nil) }
    }

    func show(_ text: String, at frame: CGRect, seam: CGRect? = nil) {
        tip.stringValue = text
        let w = ceil(tip.fittingSize.width) + 24
        let badge = CGRect(x: frame.midX - w / 2, y: frame.maxY + 6, width: w, height: 26)
        let union = seam.map { badge.union($0) } ?? badge
        feedback.setFrame(union, display: false)
        tip.frame = badge.offsetBy(dx: -union.minX, dy: -union.minY)
        outline.isHidden = seam == nil
        if let seam {
            outline.frame = seam.offsetBy(dx: -union.minX, dy: -union.minY)
            outline.layer?.backgroundColor = ModuleAppearance.systemColor(\.accent).cgColor
            outline.layer?.cornerRadius = 2
        }
        if !feedback.isVisible { feedback.orderFrontRegardless() }
    }
    func joint(_ a: String, _ b: String) -> NSPanel? { joints[[a, b].sorted().joined(separator: "/")] }
    func shadow(group: String) -> NSWindow? { shadows[group] }
    /// Screen-space contour of one shadow. The menu bar can push the shadow window
    /// down; the contour still has to sit on the pills, not a row below them.
    func contourFrames(group: String) -> [CGRect] {
        guard let mask = shadows[group], let canvas = mask.contentView as? ModuleShadowMask else { return [] }
        return canvas.pieces.map { $0.0.offsetBy(dx: mask.frame.minX, dy: mask.frame.minY) }
    }
    func hideTip() {
        if feedback.isVisible { feedback.orderOut(nil) }
    }
    func hidePrediction() {
        if ghostPanel.isVisible { ghostPanel.orderOut(nil) }
    }
    func hideFeedback() {
        hideTip()
        hidePrediction()
    }
    func clear() {
        liquidExit?.cancel(); liquidExit=nil; liquidPanel.orderOut(nil)
        for p in Array(shadows.values) + Array(joints.values) {
            for child in p.childWindows ?? [] { p.removeChildWindow(child) }
            p.orderOut(nil)
        }
        hideLabel()
        shadows.removeAll()
        joints.removeAll()
        hideFeedback()
    }
}

@MainActor
private final class ModuleLabel: NSButton {
    var returnHome: (() -> Void)?
    override func mouseDown(with event: NSEvent) { if event.clickCount == 2 { returnHome?() } }
}
@MainActor
private final class ModuleJoint: NSButton {
    var actionBlock: (() -> Void)?
    private var tracking: NSTrackingArea?
    override func updateTrackingAreas() {
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(
            rect: .zero, options: [.inVisibleRect, .activeAlways, .mouseEnteredAndExited], owner: self, userInfo: nil)
        tracking = area
        addTrackingArea(area)
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) {
        image = NSImage(systemSymbolName: "minus.circle", accessibilityDescription: toolTip)
    }
    override func mouseExited(with event: NSEvent) {
        image = NSImage(systemSymbolName: "link", accessibilityDescription: toolTip)
    }
    override func mouseDown(with event: NSEvent) { actionBlock?() }
    override func accessibilityPerformPress() -> Bool {
        actionBlock?()
        return true
    }
}

@MainActor
private final class ModuleShadowMask: NSView {
    var pieces: [(CGRect, CGFloat)] = []
    var focused = false
    var lifted = false
    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let dark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let mask = CGMutablePath()
        for (r, rad) in pieces {
            mask.addRoundedRect(in: r, cornerWidth: min(rad, r.width / 2), cornerHeight: min(rad, r.height / 2))
        }
        ctx.saveGState()
        ctx.clear(bounds)
        let active = NSApp.isActive || focused
        let state = lifted ? "lift" : active ? "rest" : "idle"
        let layers = ModuleAppearance.current?.shadow[dark ? "dark" : "light"]?[state] ?? []
        for layer in layers where layer.count == 3 {
            ctx.setShadow(
                offset: CGSize(width: 0, height: -layer[0]), blur: layer[1],
                color: (dark ? NSColor.black : NSColor(srgbRed: 17 / 255, green: 22 / 255, blue: 31 / 255, alpha: 1))
                    .withAlphaComponent(layer[2]).cgColor)
            ctx.addPath(mask)
            ctx.setFillColor(NSColor.black.cgColor)
            ctx.fillPath()
        }
        // Draw one continuous 1pt outer contour strictly outside the unified silhouette,
        // then clear the interior so there are never internal double borders or corner breaks.
        ctx.setShadow(offset: .zero, blur: 0, color: nil)
        if !pieces.isEmpty {
            ctx.addPath(mask)
            ctx.setLineWidth(2)
            ctx.setStrokeColor(
                (dark ? NSColor.white.withAlphaComponent(0.11) : NSColor.black.withAlphaComponent(0.09)).cgColor)
            ctx.strokePath()
        }
        // Subtract the union once. Even-odd clipping leaves an opaque stripe
        // wherever two rounded component masks overlap.
        ctx.setBlendMode(.clear)
        ctx.addPath(mask)
        ctx.fillPath()
        ctx.restoreGState()
    }
}

@MainActor
private final class ModuleGhost: NSView {
    var guides: [(CGPoint, CGPoint, Bool)] = []
    var pieces: [(CGRect, CGFloat)] = []
    override func draw(_ dirtyRect: NSRect) {
        let accent = ModuleAppearance.ink("accent", appearance: effectiveAppearance)
        accent.setStroke()
        for (start, end, dash) in guides {
            let line = NSBezierPath()
            line.move(to: start)
            line.line(to: end)
            line.lineWidth = 1
            if dash { line.setLineDash([4, 3], count: 2, phase: 0) }
            line.stroke()
        }
        for (frame, radius) in pieces {
            let path = NSBezierPath(roundedRect: frame, xRadius: radius, yRadius: radius)
            accent.withAlphaComponent(0.04).setFill()
            path.fill()
            accent.setStroke()
            path.lineWidth = 1.5
            path.setLineDash([4, 3], count: 2, phase: 0)
            path.stroke()
        }
    }
}

@MainActor
private final class LiquidBridgeView: NSView {
    var vertical = false
    var reduced = false
    override init(frame: CGRect) { super.init(frame: frame); wantsLayer = true }
    required init?(coder: NSCoder) { nil }

    static func corridor(_ a: CGRect, _ b: CGRect) -> (CGRect, Bool)? {
        let loX = max(a.minX,b.minX), hiX = min(a.maxX,b.maxX)
        let loY = max(a.minY,b.minY), hiY = min(a.maxY,b.maxY)
        let dx = max(a.minX,b.minX)-min(a.maxX,b.maxX)
        let dy = max(a.minY,b.minY)-min(a.maxY,b.maxY)
        if (0...36).contains(dx), hiY-loY >= 12 {
            let h = min(42,hiY-loY)
            return (CGRect(x:min(a.maxX,b.maxX)-1,y:(loY+hiY-h)/2,width:dx+2,height:h),false)
        }
        if (0...36).contains(dy), hiX-loX >= 12 {
            let w = min(42,hiX-loX)
            return (CGRect(x:(loX+hiX-w)/2,y:min(a.maxY,b.maxY)-1,width:w,height:dy+2),true)
        }
        return nil
    }

    override func draw(_ dirtyRect: NSRect) {
        let length = vertical ? bounds.height : bounds.width
        let span = vertical ? bounds.width : bounds.height
        func point(_ t: CGFloat,_ u: CGFloat) -> CGPoint {
            vertical ? CGPoint(x:u*span,y:t*length) : CGPoint(x:t*length,y:u*span)
        }
        let neck = reduced ? 0 : min(0.62, length/60)
        let path = NSBezierPath()
        path.move(to:point(0,0))
        path.curve(to:point(1,0),controlPoint1:point(0.30,neck),controlPoint2:point(0.70,neck))
        path.line(to:point(1,1))
        path.curve(to:point(0,1),controlPoint1:point(0.70,1-neck),controlPoint2:point(0.30,1-neck))
        path.close()
        NSColor.controlBackgroundColor.setFill()
        path.fill()
    }
}
