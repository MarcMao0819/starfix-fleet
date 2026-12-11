import AppKit

/// 按实际排版宽度自动同步 `preferredMaxLayoutWidth` 的多行说明文本，防止任何窄列或跨行切换时文字被竖向裁切。
@MainActor
final class SettingsWrappingLabel: NSTextField {
    convenience init(wrappingText: String) {
        self.init(wrappingLabelWithString: wrappingText)
    }

    override func layout() {
        super.layout()
        if bounds.width > 20, abs(preferredMaxLayoutWidth - bounds.width) > 0.5 {
            preferredMaxLayoutWidth = bounds.width
            invalidateIntrinsicContentSize()
        }
    }
}

/// 路径与命令专用单行文本框：展示态中间截断保留头尾，悬停 `toolTip` 看全值，编辑态可水平滚动。
@MainActor
final class SettingsPathTextField: NSTextField {
    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        configure()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    private func configure() {
        translatesAutoresizingMaskIntoConstraints = false
        isBezeled = true
        bezelStyle = .roundedBezel
        font = .monospacedSystemFont(ofSize: 12, weight: .regular)
        maximumNumberOfLines = 1
        usesSingleLineMode = true
        applyDisplayTruncation()
        setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    }

    override var stringValue: String {
        didSet { syncToolTip() }
    }

    func syncToolTip() {
        let trimmed = stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        toolTip = trimmed.isEmpty ? nil : trimmed
    }

    private func applyDisplayTruncation() {
        cell?.usesSingleLineMode = true
        cell?.wraps = false
        cell?.isScrollable = false
        cell?.lineBreakMode = .byTruncatingMiddle
        cell?.truncatesLastVisibleLine = true
        lineBreakMode = .byTruncatingMiddle
    }

    override func becomeFirstResponder() -> Bool {
        cell?.isScrollable = true
        return super.becomeFirstResponder()
    }

    override func textDidEndEditing(_ notification: Notification) {
        super.textDidEndEditing(notification)
        syncToolTip()
        applyDisplayTruncation()
    }
}

/// 支持柔和红色错误描边的数值/档位文本框。
@MainActor
final class SettingsValidatedTextField: NSTextField {
    private(set) var isInvalid = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        translatesAutoresizingMaskIntoConstraints = false
        isBezeled = true
        bezelStyle = .roundedBezel
        usesSingleLineMode = true
        maximumNumberOfLines = 1
        wantsLayer = true
        layer?.cornerRadius = 6
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    func setInvalid(_ invalid: Bool, motion: SettingsMotionPolicy, animated: Bool = true) {
        isInvalid = invalid
        motion.perform(.inlineError, animated: animated) {
            self.applyBorder()
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyBorder()
    }

    private func applyBorder() {
        guard let layer else { return }
        if isInvalid {
            var red = NSColor.systemRed
            effectiveAppearance.performAsCurrentDrawingAppearance {
                red = NSColor.systemRed.usingColorSpace(.sRGB) ?? NSColor.systemRed
            }
            layer.borderWidth = 1.5
            layer.borderColor = red.withAlphaComponent(0.75).cgColor
        } else {
            layer.borderWidth = 0
            layer.borderColor = nil
        }
    }
}

/// 紧挨出错字段下方的行内错误提示条（带警示图标与淡红自适应底板）。
@MainActor
final class SettingsInlineErrorBanner: NSView {
    private(set) var isShowing = false
    let messageLabel = SettingsWrappingLabel(wrappingText: "")
    private let iconView = NSImageView()

    init(labelIdentifier: String) {
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        isHidden = true
        alphaValue = 0

        let config = NSImage.SymbolConfiguration(pointSize: 11.5, weight: .semibold)
        iconView.image = NSImage(systemSymbolName: "exclamationmark.triangle.fill", accessibilityDescription: nil)?
            .withSymbolConfiguration(config)
        iconView.contentTintColor = .systemRed
        iconView.translatesAutoresizingMaskIntoConstraints = false
        iconView.setContentHuggingPriority(.required, for: .horizontal)
        iconView.setContentCompressionResistancePriority(.required, for: .horizontal)

        messageLabel.identifier = NSUserInterfaceItemIdentifier(labelIdentifier)
        messageLabel.font = .systemFont(ofSize: 11.5, weight: .medium)
        messageLabel.textColor = .systemRed
        messageLabel.isHidden = true
        messageLabel.translatesAutoresizingMaskIntoConstraints = false
        messageLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        addSubview(iconView)
        addSubview(messageLabel)

        NSLayoutConstraint.activate([
            iconView.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            iconView.topAnchor.constraint(equalTo: topAnchor, constant: 6),
            iconView.widthAnchor.constraint(equalToConstant: 14),
            iconView.heightAnchor.constraint(equalToConstant: 14),

            messageLabel.leadingAnchor.constraint(equalTo: iconView.trailingAnchor, constant: 6),
            messageLabel.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            messageLabel.topAnchor.constraint(equalTo: topAnchor, constant: 5),
            messageLabel.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -5),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    func setMessage(_ text: String?, motion: SettingsMotionPolicy, animated: Bool = true) {
        let trimmed = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            guard isShowing else {
                if !animated && !isHidden {
                    alphaValue = 0
                    isHidden = true
                }
                return
            }
            isShowing = false
            messageLabel.stringValue = ""
            messageLabel.isHidden = true
            motion.perform(.inlineError, animated: animated, animations: {
                self.animator().alphaValue = 0
            }, completion: { [weak self] in
                guard let self, !self.isShowing else { return }
                self.isHidden = true
            })
        } else {
            if isShowing && messageLabel.stringValue == trimmed {
                return
            }
            let wasShowing = isShowing
            isShowing = true
            messageLabel.stringValue = trimmed
            messageLabel.isHidden = false
            isHidden = false
            needsDisplay = true
            if !wasShowing {
                if animated && motion.duration(for: .inlineError) > 0 {
                    alphaValue = 0
                } else {
                    alphaValue = 1
                }
            }
            motion.perform(.inlineError, animated: animated) {
                self.animator().alphaValue = 1
            }
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        let dark = SettingsPalette.isDark(effectiveAppearance)
        var red = NSColor.systemRed
        effectiveAppearance.performAsCurrentDrawingAppearance {
            red = NSColor.systemRed.usingColorSpace(.sRGB) ?? NSColor.systemRed
        }
        let rect = bounds.insetBy(dx: 0.5, dy: 0.5)
        let path = NSBezierPath(roundedRect: rect, xRadius: 6, yRadius: 6)
        red.withAlphaComponent(dark ? 0.18 : 0.085).setFill()
        path.fill()
        red.withAlphaComponent(dark ? 0.36 : 0.26).setStroke()
        path.lineWidth = 1
        path.stroke()
    }
}

/// 底部操作栏的保存/诊断状态反馈胶囊，支持平滑淡入/切换/隐藏。
@MainActor
final class SettingsStatusBanner: NSView {
    enum Kind: Equatable {
        case hidden
        case info
        case success
        case error
    }

    private(set) var kind: Kind = .hidden
    let messageLabel = SettingsWrappingLabel(wrappingText: "")
    private let iconView = NSImageView()

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        isHidden = true
        alphaValue = 0

        iconView.translatesAutoresizingMaskIntoConstraints = false
        iconView.setContentHuggingPriority(.required, for: .horizontal)
        iconView.setContentCompressionResistancePriority(.required, for: .horizontal)

        messageLabel.translatesAutoresizingMaskIntoConstraints = false
        messageLabel.font = .systemFont(ofSize: 12, weight: .medium)
        messageLabel.setContentHuggingPriority(.required, for: .vertical)
        messageLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        addSubview(iconView)
        addSubview(messageLabel)

        NSLayoutConstraint.activate([
            iconView.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            iconView.centerYAnchor.constraint(equalTo: centerYAnchor),
            iconView.widthAnchor.constraint(equalToConstant: 14),
            iconView.heightAnchor.constraint(equalToConstant: 14),

            messageLabel.leadingAnchor.constraint(equalTo: iconView.trailingAnchor, constant: 7),
            messageLabel.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
            messageLabel.topAnchor.constraint(equalTo: topAnchor, constant: 6),
            messageLabel.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -6),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    func update(kind newKind: Kind, message: String, motion: SettingsMotionPolicy, animated: Bool = true) {
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        if newKind == .hidden || trimmed.isEmpty {
            if kind == .hidden {
                if !animated && !isHidden {
                    alphaValue = 0
                    isHidden = true
                }
                return
            }
            kind = .hidden
            messageLabel.stringValue = ""
            motion.perform(.statusFeedback, animated: animated, animations: {
                self.animator().alphaValue = 0
            }, completion: { [weak self] in
                guard let self, self.kind == .hidden else { return }
                self.isHidden = true
            })
            return
        }

        let wasHidden = (kind == .hidden || isHidden)
        kind = newKind
        messageLabel.stringValue = trimmed
        applyVisualStyle()
        isHidden = false
        if wasHidden {
            if animated && motion.duration(for: .statusFeedback) > 0 {
                alphaValue = 0
            } else {
                alphaValue = 1
            }
        }
        needsDisplay = true
        motion.perform(.statusFeedback, animated: animated) {
            self.animator().alphaValue = 1
        }
    }

    private func applyVisualStyle() {
        let config = NSImage.SymbolConfiguration(pointSize: 12, weight: .semibold)
        switch kind {
        case .hidden:
            iconView.image = nil
        case .info:
            iconView.image = NSImage(systemSymbolName: "info.circle.fill", accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            iconView.contentTintColor = .secondaryLabelColor
            messageLabel.textColor = .secondaryLabelColor
        case .success:
            iconView.image = NSImage(systemSymbolName: "checkmark.circle.fill", accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            iconView.contentTintColor = .systemGreen
            messageLabel.textColor = .labelColor
        case .error:
            iconView.image = NSImage(systemSymbolName: "exclamationmark.circle.fill", accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            iconView.contentTintColor = .systemRed
            messageLabel.textColor = .systemRed
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        applyVisualStyle()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        guard kind != .hidden else { return }
        let dark = SettingsPalette.isDark(effectiveAppearance)
        let base: NSColor = switch kind {
        case .hidden: .clear
        case .info: .secondaryLabelColor
        case .success: .systemGreen
        case .error: .systemRed
        }
        var color = base
        effectiveAppearance.performAsCurrentDrawingAppearance {
            color = base.usingColorSpace(.sRGB) ?? base
        }
        let rect = bounds.insetBy(dx: 0.5, dy: 0.5)
        let path = NSBezierPath(roundedRect: rect, xRadius: 7, yRadius: 7)
        color.withAlphaComponent(dark ? 0.16 : 0.09).setFill()
        path.fill()
        color.withAlphaComponent(dark ? 0.34 : 0.24).setStroke()
        path.lineWidth = 1
        path.stroke()
    }
}
