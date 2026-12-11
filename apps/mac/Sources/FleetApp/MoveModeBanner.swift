import AppKit
import FleetCore
import SwiftUI

/// Shared visual badge and dashed border shown on every movable Starfix window while Move Mode is active.
struct MoveModeChromeBadge: View {
    let label: String

    var body: some View {
        HStack(spacing: 5) {
            Image(systemName: "arrow.up.and.down.and.arrow.left.and.right")
                .font(.system(size: 11, weight: .bold))
            Text(label)
                .font(.system(size: 11.5, weight: .semibold))
                .lineLimit(1)
        }
        .foregroundStyle(Color.white)
        .padding(.horizontal, 9)
        .padding(.vertical, 4)
        .background(Capsule().fill(Color(nsColor: ModuleAppearance.systemColor(\.fill))))
        .shadow(color: .black.opacity(0.28), radius: 6, y: 2)
    }
}

/// Reusable AppKit overlay bar / border attached to movable windows in Move Mode.
@MainActor
final class MoveModeWindowDecoration: NSView {
    private let pill = NSView()
    private let icon = NSImageView()
    private let textField = NSTextField(labelWithString: "")
    var allowsDrag = false
    private var dragOriginInWindow: NSPoint?
    var onFinishedDrag: ((CGRect) -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.cornerRadius = 24
        layer?.borderWidth = 1.5
        layer?.borderColor = ModuleAppearance.systemColor(\.accent).withAlphaComponent(0.88).cgColor
        layer?.backgroundColor = ModuleAppearance.systemColor(\.accent).withAlphaComponent(0.14).cgColor

        pill.wantsLayer = true
        pill.layer?.cornerRadius = 6
        pill.layer?.backgroundColor = ModuleAppearance.systemColor(\.fill).cgColor
        pill.translatesAutoresizingMaskIntoConstraints = false

        icon.image = NSImage(
            systemSymbolName: "arrow.up.and.down.and.arrow.left.and.right", accessibilityDescription: nil)
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 11, weight: .bold)
        icon.contentTintColor = .white

        textField.font = NSFont.systemFont(ofSize: 11.5, weight: .bold)
        textField.textColor = .white

        let row = NSStackView(views: [icon, textField])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 5
        row.translatesAutoresizingMaskIntoConstraints = false

        pill.addSubview(row)
        addSubview(pill)

        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: pill.leadingAnchor, constant: 9),
            row.trailingAnchor.constraint(equalTo: pill.trailingAnchor, constant: -9),
            row.topAnchor.constraint(equalTo: pill.topAnchor, constant: 3),
            row.bottomAnchor.constraint(equalTo: pill.bottomAnchor, constant: -3),
            pill.centerXAnchor.constraint(equalTo: centerXAnchor),
            pill.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func update(title: String) {
        textField.stringValue = title
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { allowsDrag }

    override func hitTest(_ point: NSPoint) -> NSView? {
        guard !isHidden else { return nil }
        if allowsDrag {
            return bounds.contains(point) ? self : nil
        }
        return pill.frame.contains(point) ? self : nil
    }

    override func resetCursorRects() {
        super.resetCursorRects()
        if !isHidden {
            addCursorRect(allowsDrag ? bounds : pill.frame, cursor: .openHand)
        }
    }

    override func mouseDown(with event: NSEvent) {
        guard allowsDrag else {
            super.mouseDown(with: event)
            return
        }
        dragOriginInWindow = event.locationInWindow
        NSCursor.closedHand.push()
    }

    override func mouseDragged(with event: NSEvent) {
        guard allowsDrag, let start = dragOriginInWindow, let window else {
            super.mouseDragged(with: event)
            return
        }
        let screenPoint = window.convertPoint(toScreen: event.locationInWindow)
        window.setFrameOrigin(CGPoint(x: screenPoint.x - start.x, y: screenPoint.y - start.y))
    }

    override func mouseUp(with event: NSEvent) {
        guard allowsDrag, dragOriginInWindow != nil, let window else {
            super.mouseUp(with: event)
            return
        }
        dragOriginInWindow = nil
        NSCursor.pop()
        onFinishedDrag?(window.frame)
    }
}

/// Top-of-screen floating banner shown while Move Mode is on: "正在移动模式，点这里退出".
@MainActor
final class MoveModeBannerPanel: NSPanel {
    private let onExit: () -> Void
    private let onReset: () -> Void
    private let statusLabel = NSTextField(labelWithString: "")
    private let exitButton = NSButton(title: "", target: nil, action: nil)
    private let resetButton = NSButton(title: "", target: nil, action: nil)
    var savePersonal: (() -> Void)?
    var restorePersonal: (() -> Void)?
    private let saveButton = NSButton(title:"",target:nil,action:nil)
    private let restoreButton = NSButton(title:"",target:nil,action:nil)
    private let emptyNote = NSTextField(labelWithString:"")
    func setPersonalAvailable(_ available: Bool, language: String) {
        restoreButton.isEnabled = available
        emptyNote.isHidden = available
        updateLanguage(language)
    }
    private var undoAvailable = false
    private var hintPanel: NSPanel?
    private var hintTask: Task<Void, Never>?
    func setUndo(_ flag: Bool, language: String) {
        undoAvailable = flag
        updateLanguage(language)
    }
    func hideHint() {
        hintTask?.cancel()
        hintPanel?.orderOut(nil)
        hintPanel = nil
    }
    func showHint(language: String) {
        hideHint()
        let label = NSTextField(
            labelWithString: L(
                "拖块挪位置 · 拖出窗口放到桌面 · 按住 Option 只拖一块",
                "Drag to move · Drag out to float · Hold Option to move one piece", language))
        label.font = .systemFont(ofSize: 12, weight: .medium)
        label.textColor = .white
        label.alignment = .center
        let width = ceil(label.fittingSize.width) + 24
        let f = CGRect(x: frame.midX - width / 2, y: frame.minY + 28 - 34, width: width, height: 26)
        let panel = ModuleEffects.makePanel(interactive: false)
        let view = BannerContainerView(frame: CGRect(origin: .zero, size: f.size))
        view.layer?.cornerRadius = 13
        label.frame = view.bounds.insetBy(dx: 5, dy: 5)
        view.addSubview(label)
        panel.contentView = view
        panel.level = level
        panel.setFrame(f, display: true)
        panel.orderFrontRegardless()
        hintPanel = panel
        hintTask = Task { [weak self, weak panel] in
            try? await Task.sleep(for: .seconds(ModuleAppearance.seconds("tip")))
            guard !Task.isCancelled, let panel else { return }
            await NSAnimationContext.runAnimationGroup { context in
                context.duration = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : 0.3
                panel.animator().alphaValue = 0
            }
            if !Task.isCancelled { self?.hideHint() }
        }
    }
    private var buttonWidths: [NSLayoutConstraint] = []
    private var watch: UUID?

    init(language: String, hostScreen: NSScreen?, onExit: @escaping () -> Void, onReset: @escaping () -> Void) {
        self.onExit = onExit
        self.onReset = onReset
        let visible =
            (hostScreen ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let size = NSSize(width: 364, height: ModuleAppearance.length("banner-height") + 56)
        let rect = NSRect(
            x: (visible.midX - size.width / 2).rounded(),
            y: (visible.midY - size.height / 2).rounded(),
            width: size.width,
            height: size.height
        )
        super.init(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )

        level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 3)
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isFloatingPanel = true
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        isReleasedWhenClosed = false

        let container = BannerContainerView(frame: NSRect(origin: .zero, size: size), padding: 28)
        container.onDrag = { [weak self] delta in
            guard let self else { return }
            self.setFrameOrigin(CGPoint(x: self.frame.origin.x + delta.x, y: self.frame.origin.y + delta.y))
        }

        let icon = NSImageView()
        icon.image = NSImage(
            systemSymbolName: "arrow.up.and.down.and.arrow.left.and.right", accessibilityDescription: nil)
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 15, weight: .semibold)
        icon.contentTintColor = ModuleAppearance.systemColor(\.accent)

        statusLabel.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        statusLabel.textColor = .white

        exitButton.target = self
        exitButton.action = #selector(exitTapped)
        exitButton.bezelStyle = .rounded
        exitButton.wantsLayer = true
        exitButton.font = NSFont.systemFont(ofSize: 12.5, weight: .semibold)

        resetButton.target = self
        resetButton.action = #selector(resetTapped)
        resetButton.bezelStyle = .rounded
        resetButton.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)

        saveButton.target = self; saveButton.action = #selector(saveTapped)
        restoreButton.target = self; restoreButton.action = #selector(restoreTapped)
        emptyNote.font = .systemFont(ofSize:11)
        emptyNote.textColor = ModuleAppearance.ink("ink", appearance: NSAppearance(named: .darkAqua)!).withAlphaComponent(0.8)
        for (button, color) in [
            (saveButton, NSColor.white.withAlphaComponent(0.11)), (restoreButton, NSColor.white.withAlphaComponent(0.11)),
            (resetButton, NSColor.white.withAlphaComponent(0.11)), (exitButton, ModuleAppearance.systemColor(\.fill)),
        ] {
            button.isBordered = false
            button.wantsLayer = true
            button.layer?.cornerRadius = 14
            button.layer?.backgroundColor = color.cgColor
            button.contentTintColor = .white
            let width = button.widthAnchor.constraint(equalToConstant: 70)
            width.isActive = true
            buttonWidths.append(width)
            button.heightAnchor.constraint(equalToConstant: 28).isActive = true
        }
        let row = NSStackView(views: [icon, statusLabel, saveButton, restoreButton, emptyNote, resetButton, exitButton])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 8
        row.setCustomSpacing(6, after: statusLabel)
        row.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(row)
        contentView = container

        NSLayoutConstraint.activate([
            row.centerXAnchor.constraint(equalTo: container.centerXAnchor, constant: 4),
            row.centerYAnchor.constraint(equalTo: container.centerYAnchor),
        ])

        updateLanguage(language)
    }

    override func orderFrontRegardless() {
        super.orderFrontRegardless()
        if watch == nil {
            watch = MouseWatch.shared.add { [weak self] in
                guard let self else { return }
                let r = CGRect(origin: .zero, size: frame.size).insetBy(dx: 28, dy: 28)
                ignoresMouseEvents = !CGPath(roundedRect: r, cornerWidth: 20, cornerHeight: 20, transform: nil)
                    .contains(convertPoint(fromScreen: NSEvent.mouseLocation))
            }
        }
    }
    override func orderOut(_ sender: Any?) {
        if let watch {
            MouseWatch.shared.remove(watch)
            self.watch = nil
        }
        super.orderOut(sender)
    }
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func makeKey() {}
    override func makeKeyAndOrderFront(_ sender: Any?) { orderFrontRegardless() }

    func updateLanguage(_ lang: String) {
        statusLabel.stringValue = L("正在移动模式", "Move Mode Active", lang)
        exitButton.title = L("退出移动", "Exit Move Mode", lang)
        resetButton.title = undoAvailable ? L("撤销复位", "Undo reset", lang) : L("全部复位", "Reset All", lang)
        saveButton.title = L("保存为我的布局","Save My Layout",lang)
        restoreButton.title = L("恢复我的布局","Restore My Layout",lang)
        emptyNote.stringValue = L("尚未保存布局","No saved layout",lang)
        for (button, width) in zip([saveButton, restoreButton, resetButton, exitButton], buttonWidths) {
            let font = button.font ?? .systemFont(ofSize: 12.5)
            width.constant = ceil((button.title as NSString).size(withAttributes: [.font: font]).width) + 26
        }
        let fitting = contentView?.subviews.compactMap { $0 as? NSStackView }.first?.fittingSize.width ?? 380
        let targetWidth = ceil(fitting) + 76
        if abs(frame.width - targetWidth) > 1 {
            let midX = frame.midX
            setFrame(
                NSRect(x: (midX - targetWidth / 2).rounded(), y: frame.minY, width: targetWidth, height: frame.height),
                display: true)
        }
    }

    func reposition(on hostScreen: NSScreen?) {
        let visible =
            (hostScreen ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        setFrameOrigin(
            CGPoint(
                x: (visible.midX - frame.width / 2).rounded(),
                y: (visible.midY - frame.height / 2).rounded()
            ))
    }

    @objc private func saveTapped() { savePersonal?() }
    @objc private func restoreTapped() { restorePersonal?() }
    @objc private func exitTapped() { onExit() }
    @objc private func resetTapped() { onReset() }
}

private final class BannerContainerView: NSView {
    var onDrag: ((CGPoint) -> Void)?
    private var lastScreenPoint: CGPoint?

    init(frame frameRect: NSRect, padding: CGFloat = 0) {
        super.init(frame: frameRect)
        let glass = NSHostingView(
            rootView: GlassBackground(shape: Capsule(), strong: true)
                .shadow(color: .black.opacity(0.26), radius: 10, y: 6).padding(padding)
                .environment(\.colorScheme, .dark))
        glass.sizingOptions = []
        glass.frame = bounds
        glass.autoresizingMask = [.width, .height]
        addSubview(glass)
    }
    override func hitTest(_ point: NSPoint) -> NSView? {
        let hit = super.hitTest(point)
        if let hit, hit is NSButton || hit.superview is NSButton { return hit }
        return bounds.contains(convert(point, from: superview)) ? self : nil
    }
    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        lastScreenPoint = window?.convertPoint(toScreen: event.locationInWindow)
    }

    override func mouseDragged(with event: NSEvent) {
        guard let prev = lastScreenPoint, let now = window?.convertPoint(toScreen: event.locationInWindow) else {
            return
        }
        lastScreenPoint = now
        onDrag?(CGPoint(x: now.x - prev.x, y: now.y - prev.y))
    }

    override func mouseUp(with event: NSEvent) {
        lastScreenPoint = nil
    }
}
