import AppKit
import FleetCore

@MainActor
final class DemoPill: NSPanel {
    private static let defaultSize = NSSize(width: 244, height: 36)
    private let onExit: () -> Void
    private let gripIcon = NSImageView()
    private let label = NSTextField(labelWithString: "这是演示")
    private let button = NSButton(title: "退出演示", target: nil, action: nil)
    private var moveMode = false
    private var dragOrigin: NSPoint?

    init(language: String = "zh", onExit: @escaping () -> Void) {
        self.onExit = onExit
        let screens = DisplayEnvironment.screens.map(\.display)
        let saved = DisplayEnvironment.layoutStore.demoPillFrame(size: Self.defaultSize, among: screens)
        let rect = saved ?? Self.defaultFrame()
        super.init(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        isFloatingPanel = true
        hidesOnDeactivate = false
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        isMovable = false
        isReleasedWhenClosed = false

        let container = DemoPillDragView(frame: NSRect(origin: .zero, size: Self.defaultSize))
        container.onMouseDown = { [weak self] point in self?.beginDrag(point) }
        container.onMouseDragged = { [weak self] point in self?.continueDrag(point) }
        container.onMouseUp = { [weak self] in self?.endDrag() }

        gripIcon.image = NSImage(systemSymbolName: "arrow.up.and.down.and.arrow.left.and.right", accessibilityDescription: nil)
        gripIcon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 11, weight: .bold)
        gripIcon.contentTintColor = ModuleAppearance.systemColor(\.accent)
        gripIcon.isHidden = true

        label.textColor = .white
        label.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        button.target = self
        button.action = #selector(exitDemo)
        button.isBordered = false
        button.contentTintColor = .white
        button.font = NSFont.systemFont(ofSize: 13, weight: .bold)

        let row = NSStackView(views: [gripIcon, label, button])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 8
        row.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(row)
        contentView = container
        NSLayoutConstraint.activate([
            row.centerXAnchor.constraint(equalTo: container.centerXAnchor),
            row.centerYAnchor.constraint(equalTo: container.centerYAnchor),
        ])
        syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode, language: language, reset: false)
        orderFrontRegardless()
    }

    private static func defaultFrame() -> NSRect {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return NSRect(
            x: screen.maxX - defaultSize.width - 12,
            y: screen.maxY - defaultSize.height - 8,
            width: defaultSize.width,
            height: defaultSize.height
        )
    }

    func syncMoveMode(_ active: Bool, language: String, reset: Bool) {
        moveMode = active
        label.stringValue = L("这是演示", "Demo Mode", language)
        button.title = L("退出演示", "Exit Demo", language)
        gripIcon.isHidden = !active
        if let view = contentView as? DemoPillDragView {
            view.setMoveMode(active)
        }
        if reset {
            setFrame(Self.defaultFrame(), display: true)
        } else {
            let screens = DisplayEnvironment.screens.map(\.display)
            if let saved = DisplayEnvironment.layoutStore.demoPillFrame(size: Self.defaultSize, among: screens) {
                if !saved.equalTo(frame) { setFrame(saved, display: true) }
            }
        }
    }

    private func beginDrag(_ locationInWindow: NSPoint) {
        guard moveMode else { return }
        dragOrigin = locationInWindow
        NSCursor.closedHand.push()
    }

    private func continueDrag(_ locationInWindow: NSPoint) {
        guard moveMode, let start = dragOrigin else { return }
        let screenPoint = convertPoint(toScreen: locationInWindow)
        setFrameOrigin(CGPoint(x: screenPoint.x - start.x, y: screenPoint.y - start.y))
    }

    /// 可选外部磁吸目标（例如当前桌面上可见的外置模块框体）。
    var snapTargets: (() -> [String: CGRect])?

    static func snappedFrame(
        _ proposed: CGRect,
        against others: [String: CGRect],
        screens: [RailDisplay]
    ) -> CGRect {
        let clamped = ModuleLayout.visibleFrame(proposed, anchoredAt: proposed, screens: screens)
        let screen = DisplayGeometry.hostScreen(for: clamped, among: screens)?.visible ?? clamped
        let aligned = ModuleLayout.align(
            ["demoPill": clamped],
            against: others,
            screen: screen,
            threshold: ModuleAppearance.length("snap"),
            gap: ModuleAppearance.length("gap"),
            overlap: ModuleAppearance.length("overlap")
        )
        let moved = clamped.offsetBy(dx: aligned.dx, dy: aligned.dy)
        return ModuleLayout.visibleFrame(moved, anchoredAt: clamped, screens: screens)
    }

    private func endDrag() {
        guard dragOrigin != nil else { return }
        dragOrigin = nil
        NSCursor.pop()
        let screens = DisplayEnvironment.screens.map(\.display)
        let snapped = Self.snappedFrame(frame, against: snapTargets?() ?? [:], screens: screens)
        if !snapped.equalTo(frame) {
            setFrame(snapped, display: true)
        }
        _ = DisplayEnvironment.layoutStore.recordDemoPillDrop(frame: frame, among: screens)
    }

    @objc private func exitDemo() {
        onExit()
    }
}

private final class DemoPillDragView: NSView {
    var onMouseDown: ((NSPoint) -> Void)?
    var onMouseDragged: ((NSPoint) -> Void)?
    var onMouseUp: (() -> Void)?
    private var active = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.cornerRadius = 18
        layer?.backgroundColor = NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 0.96).cgColor
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func setMoveMode(_ on: Bool) {
        active = on
        layer?.borderWidth = on ? 2 : 0
        layer?.borderColor = ModuleAppearance.systemColor(\.accent).cgColor
        window?.invalidateCursorRects(for: self)
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func resetCursorRects() {
        super.resetCursorRects()
        if active { addCursorRect(bounds, cursor: .openHand) }
    }

    override func mouseDown(with event: NSEvent) {
        guard active else { super.mouseDown(with: event); return }
        onMouseDown?(event.locationInWindow)
    }

    override func mouseDragged(with event: NSEvent) {
        guard active else { super.mouseDragged(with: event); return }
        onMouseDragged?(event.locationInWindow)
    }

    override func mouseUp(with event: NSEvent) {
        guard active else { super.mouseUp(with: event); return }
        onMouseUp?()
    }
}
