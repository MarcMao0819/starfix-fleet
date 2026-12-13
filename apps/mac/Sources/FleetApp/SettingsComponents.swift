import AppKit

/// 设置窗口一级分组定义。
enum SettingsCategory: String, CaseIterable {
    case general
    case appearance
    case composer
    case notifications
    case apiAllowance
    case members
    case connections
    case pointer

    var symbolName: String {
        switch self {
        case .general: "gearshape"
        case .appearance: "macwindow"
        case .composer: "text.bubble"
        case .notifications: "bell.badge"
        case .apiAllowance: "creditcard"
        case .members: "person.2"
        case .connections: "link"
        case .pointer: "cursorarrow.click"
        }
    }

    func title(_ lang: String) -> String {
        switch self {
        case .general: L("通用与路径", "General & Paths", lang)
        case .appearance: L("界面与布局", "Layout & Display", lang)
        case .composer: L("浮动输入框", "Floating Composer", lang)
        case .notifications: L("信息与提醒", "Info & Alerts", lang)
        case .apiAllowance: L("API 额度", "API Allowance", lang)
        case .members: L("成员与交接", "Members & Handoff", lang)
        case .connections: L("接入与更新", "Connections & Updates", lang)
        case .pointer: L("鼠标操作", "Pointer Behavior", lang)
        }
    }

    func subtitle(_ lang: String) -> String {
        switch self {
        case .general:
            L("语言、舰队文件夹、数据来源与常用维护。", "Language, fleet paths, data sources, and maintenance.", lang)
        case .appearance:
            L("界面样式、成员栏停靠、答题提醒位置与窗口浮块。", "Interface style, member bar layout, answer placement, and windows.", lang)
        case .composer:
            L("浮动输入框行为、显示附件与发送动效。", "Floating composer behavior, attached panels, and send animations.", lang)
        case .notifications:
            L("状态显示、系统提醒与额度告警阈值。", "Status indicators, system reminders, and quota alert thresholds.", lang)
        case .apiAllowance:
            L("各档独立计费。钥匙只保存在本机，存好后无法查看。", "Each profile has its own allowance. Stored keys stay on this Mac and cannot be displayed.", lang)
        case .members:
            L("通用自动交接范围与成员发话规则。", "Universal auto-handoff scope and member messaging rules.", lang)
        case .connections:
            L("本地桌面助手接入与自动检查更新。", "Local desktop assistant connections and automatic updates.", lang)
        case .pointer:
            L("鼠标悬停展开、滚轮行为与切出收起规则。", "Hover expansion, scroll behavior, and auto-dismiss rules.", lang)
        }
    }
}

/// 自适应浅色 / 深色外观的语义色板。
@MainActor
enum SettingsPalette {
    static func isDark(_ appearance: NSAppearance) -> Bool {
        appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
    }

    static func canvasBackground(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 0.118, green: 0.122, blue: 0.130, alpha: 1)
            : NSColor(srgbRed: 0.955, green: 0.958, blue: 0.968, alpha: 1)
    }

    static func sidebarBackground(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 0.145, green: 0.149, blue: 0.160, alpha: 1)
            : NSColor(srgbRed: 0.918, green: 0.922, blue: 0.935, alpha: 1)
    }

    static func footerBackground(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 0.138, green: 0.142, blue: 0.152, alpha: 1)
            : NSColor(srgbRed: 0.972, green: 0.974, blue: 0.980, alpha: 1)
    }

    static func cardBackground(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 0.165, green: 0.170, blue: 0.184, alpha: 1)
            : NSColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 1)
    }

    static func cardBorder(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.095)
            : NSColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.085)
    }

    static func hairline(for appearance: NSAppearance) -> NSColor {
        isDark(appearance)
            ? NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.08)
            : NSColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.07)
    }

    static func sidebarSelection(for appearance: NSAppearance) -> NSColor {
        var resolved = NSColor.controlAccentColor
        appearance.performAsCurrentDrawingAppearance {
            resolved = NSColor.controlAccentColor.usingColorSpace(.sRGB) ?? NSColor.controlAccentColor
        }
        return resolved.withAlphaComponent(isDark(appearance) ? 0.25 : 0.14)
    }

    static func accentText(for appearance: NSAppearance) -> NSColor {
        var resolved = NSColor.controlAccentColor
        appearance.performAsCurrentDrawingAppearance {
            resolved = NSColor.controlAccentColor.usingColorSpace(.sRGB) ?? NSColor.controlAccentColor
        }
        return resolved
    }
}

/// 可配置底色与可选单边细线的自适应表面视图（同时支持真实上屏与离屏 `cacheDisplay`）。
@MainActor
final class SettingsSurfaceView: NSView {
    enum Role {
        case canvas
        case sidebar
        case footer
    }

    enum Edge {
        case top, trailing, bottom
    }

    private let role: Role
    private let borderEdge: Edge?

    init(role: Role, borderEdge: Edge? = nil) {
        self.role = role
        self.borderEdge = borderEdge
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        let appearance = effectiveAppearance
        let fill: NSColor = switch role {
        case .canvas: SettingsPalette.canvasBackground(for: appearance)
        case .sidebar: SettingsPalette.sidebarBackground(for: appearance)
        case .footer: SettingsPalette.footerBackground(for: appearance)
        }
        fill.setFill()
        bounds.fill()

        if let borderEdge {
            SettingsPalette.hairline(for: appearance).setFill()
            let rect: NSRect = switch borderEdge {
            case .top: NSRect(x: 0, y: bounds.height - 1, width: bounds.width, height: 1)
            case .bottom: NSRect(x: 0, y: 0, width: bounds.width, height: 1)
            case .trailing: NSRect(x: bounds.width - 1, y: 0, width: 1, height: bounds.height)
            }
            rect.fill()
        }
    }
}

/// 轻胶囊徽标，用于标示「需点保存」「即时生效」「可选」等元信息。
@MainActor
final class SettingsBadgeView: NSView {
    enum Tone {
        case neutral
        case saveRequired
        case immediate
    }

    private let tone: Tone
    private let label = NSTextField(labelWithString: "")

    init(tone: Tone) {
        self.tone = tone
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        label.translatesAutoresizingMaskIntoConstraints = false
        label.font = .systemFont(ofSize: 10.5, weight: .medium)
        label.lineBreakMode = .byTruncatingTail
        label.setContentCompressionResistancePriority(.required, for: .horizontal)
        label.setContentHuggingPriority(.required, for: .horizontal)
        addSubview(label)
        NSLayoutConstraint.activate([
            label.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 7),
            label.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -7),
            label.topAnchor.constraint(equalTo: topAnchor, constant: 2),
            label.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -2),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    var text: String {
        get { label.stringValue }
        set {
            label.stringValue = newValue
            updateColors()
            needsDisplay = true
        }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        updateColors()
        needsDisplay = true
    }

    private func updateColors() {
        let dark = SettingsPalette.isDark(effectiveAppearance)
        switch tone {
        case .neutral:
            label.textColor = .secondaryLabelColor
        case .saveRequired:
            label.textColor = dark
                ? NSColor(srgbRed: 0.988, green: 0.827, blue: 0.302, alpha: 1)
                : NSColor(srgbRed: 0.706, green: 0.325, blue: 0.035, alpha: 1)
        case .immediate:
            label.textColor = dark
                ? NSColor(srgbRed: 0.525, green: 0.937, blue: 0.675, alpha: 1)
                : NSColor(srgbRed: 0.082, green: 0.502, blue: 0.239, alpha: 1)
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        let dark = SettingsPalette.isDark(effectiveAppearance)
        let fill: NSColor = switch tone {
        case .neutral:
            dark ? NSColor(srgbRed: 1, green: 1, blue: 1, alpha: 0.09)
                 : NSColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.06)
        case .saveRequired:
            dark ? NSColor(srgbRed: 0.984, green: 0.749, blue: 0.141, alpha: 0.18)
                 : NSColor(srgbRed: 0.851, green: 0.467, blue: 0.024, alpha: 0.12)
        case .immediate:
            dark ? NSColor(srgbRed: 0.290, green: 0.871, blue: 0.502, alpha: 0.16)
                 : NSColor(srgbRed: 0.086, green: 0.639, blue: 0.290, alpha: 0.10)
        }
        fill.setFill()
        NSBezierPath(roundedRect: bounds, xRadius: bounds.height / 2, yRadius: bounds.height / 2).fill()
    }
}

/// 卡片内横向 1px 细分割线。
@MainActor
final class SettingsDividerView: NSView {
    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        translatesAutoresizingMaskIntoConstraints = false
        heightAnchor.constraint(equalToConstant: 1).isActive = true
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        SettingsPalette.hairline(for: effectiveAppearance).setFill()
        bounds.fill()
    }
}

/// 左侧分组导航项，带 SF Symbol 图标、圆角选中态与点击回调（非 NSButton，避免与功能开关按钮标题冲突）。
@MainActor
final class SettingsSidebarItemView: NSView {
    let category: SettingsCategory
    private(set) var isCurrentSelection = false
    private let iconView = NSImageView()
    private let titleLabel = NSTextField(labelWithString: "")
    private let onSelect: (SettingsCategory) -> Void

    init(category: SettingsCategory, onSelect: @escaping (SettingsCategory) -> Void) {
        self.category = category
        self.onSelect = onSelect
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        setAccessibilityElement(true)
        setAccessibilityRole(.button)

        let config = NSImage.SymbolConfiguration(pointSize: 13, weight: .medium)
        iconView.image = NSImage(systemSymbolName: category.symbolName, accessibilityDescription: nil)?
            .withSymbolConfiguration(config)
        iconView.translatesAutoresizingMaskIntoConstraints = false
        iconView.setContentHuggingPriority(.required, for: .horizontal)
        iconView.setContentCompressionResistancePriority(.required, for: .horizontal)

        titleLabel.font = .systemFont(ofSize: 13, weight: .regular)
        titleLabel.textColor = .labelColor
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.translatesAutoresizingMaskIntoConstraints = false
        titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        addSubview(iconView)
        addSubview(titleLabel)
        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: 32),
            iconView.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            iconView.centerYAnchor.constraint(equalTo: centerYAnchor),
            iconView.widthAnchor.constraint(equalToConstant: 16),
            iconView.heightAnchor.constraint(equalToConstant: 16),
            titleLabel.leadingAnchor.constraint(equalTo: iconView.trailingAnchor, constant: 8),
            titleLabel.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            titleLabel.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    var title: String {
        get { titleLabel.stringValue }
        set {
            titleLabel.stringValue = newValue
            setAccessibilityLabel(newValue)
        }
    }

    func setSelected(_ selected: Bool) {
        isCurrentSelection = selected
        titleLabel.font = .systemFont(ofSize: 13, weight: selected ? .semibold : .regular)
        updateTint()
        needsDisplay = true
    }

    func triggerSelect() {
        onSelect(category)
    }

    override func mouseDown(with event: NSEvent) {
        triggerSelect()
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        updateTint()
        needsDisplay = true
    }

    private func updateTint() {
        let accent = SettingsPalette.accentText(for: effectiveAppearance)
        iconView.contentTintColor = isCurrentSelection ? accent : .secondaryLabelColor
        titleLabel.textColor = isCurrentSelection ? accent : .labelColor
    }

    override func draw(_ dirtyRect: NSRect) {
        if isCurrentSelection {
            SettingsPalette.sidebarSelection(for: effectiveAppearance).setFill()
            NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 7, yRadius: 7).fill()
        }
    }
}

/// 自适应浅/深色圆角设置卡片，支持可选折叠（默认展开）与平滑展开/收起过渡。
@MainActor
final class SettingsCardView: NSView {
    let sectionId: String
    let collapsible: Bool
    private(set) var isExpanded = true
    let titleLabel = NSTextField(labelWithString: "")
    let contentStack = NSStackView()
    var onToggle: ((Bool) -> Void)?

    private let headerRow = NSStackView()
    private let headerDivider = SettingsDividerView()
    private let bodyClipView = NSView()
    private let toggleButton = NSButton()
    private var badgeView: SettingsBadgeView?
    private var expandedBottomConstraint: NSLayoutConstraint!
    private var collapsedHeightConstraint: NSLayoutConstraint!
    private var motionProvider: () -> SettingsMotionPolicy

    init(
        sectionId: String,
        collapsible: Bool = false,
        badgeTone: SettingsBadgeView.Tone? = nil,
        motionProvider: @escaping () -> SettingsMotionPolicy = { .system }
    ) {
        self.sectionId = sectionId
        self.collapsible = collapsible
        self.motionProvider = motionProvider
        super.init(frame: .zero)
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        identifier = NSUserInterfaceItemIdentifier("settings.card." + sectionId)

        titleLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        titleLabel.textColor = .labelColor
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 8
        headerRow.translatesAutoresizingMaskIntoConstraints = false
        headerRow.addArrangedSubview(titleLabel)

        let spacer = NSView()
        spacer.translatesAutoresizingMaskIntoConstraints = false
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        headerRow.addArrangedSubview(spacer)

        if let badgeTone {
            let badge = SettingsBadgeView(tone: badgeTone)
            self.badgeView = badge
            headerRow.addArrangedSubview(badge)
        }

        if collapsible {
            toggleButton.translatesAutoresizingMaskIntoConstraints = false
            toggleButton.isBordered = false
            toggleButton.bezelStyle = .regularSquare
            toggleButton.imagePosition = .imageOnly
            toggleButton.target = self
            toggleButton.action = #selector(toggleFromButton)
            toggleButton.identifier = NSUserInterfaceItemIdentifier("settings.card.toggle." + sectionId)
            toggleButton.widthAnchor.constraint(equalToConstant: 24).isActive = true
            toggleButton.heightAnchor.constraint(equalToConstant: 24).isActive = true
            updateChevron()
            headerRow.addArrangedSubview(toggleButton)
        }

        bodyClipView.translatesAutoresizingMaskIntoConstraints = false
        bodyClipView.wantsLayer = true
        bodyClipView.clipsToBounds = true

        contentStack.orientation = .vertical
        contentStack.alignment = .leading
        contentStack.spacing = 0
        contentStack.translatesAutoresizingMaskIntoConstraints = false
        bodyClipView.addSubview(contentStack)

        addSubview(headerRow)
        addSubview(headerDivider)
        addSubview(bodyClipView)

        expandedBottomConstraint = contentStack.bottomAnchor.constraint(equalTo: bodyClipView.bottomAnchor)
        expandedBottomConstraint.priority = .defaultHigh
        collapsedHeightConstraint = bodyClipView.heightAnchor.constraint(equalToConstant: 0)
        collapsedHeightConstraint.isActive = false

        NSLayoutConstraint.activate([
            headerRow.topAnchor.constraint(equalTo: topAnchor, constant: 10),
            headerRow.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 14),
            headerRow.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -14),

            headerDivider.topAnchor.constraint(equalTo: headerRow.bottomAnchor, constant: 9),
            headerDivider.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 1),
            headerDivider.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -1),

            bodyClipView.topAnchor.constraint(equalTo: headerDivider.bottomAnchor),
            bodyClipView.leadingAnchor.constraint(equalTo: leadingAnchor),
            bodyClipView.trailingAnchor.constraint(equalTo: trailingAnchor),
            bodyClipView.bottomAnchor.constraint(equalTo: bottomAnchor),

            contentStack.topAnchor.constraint(equalTo: bodyClipView.topAnchor),
            contentStack.leadingAnchor.constraint(equalTo: bodyClipView.leadingAnchor),
            contentStack.trailingAnchor.constraint(equalTo: bodyClipView.trailingAnchor),
            expandedBottomConstraint,
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    func setBadgeText(_ text: String) {
        badgeView?.text = text
    }

    func setToggleAccessibility(expandedLabel: String, collapsedLabel: String) {
        guard collapsible else { return }
        toggleButton.toolTip = isExpanded ? collapsedLabel : expandedLabel
        toggleButton.setAccessibilityLabel(isExpanded ? collapsedLabel : expandedLabel)
    }

    /// 往卡片内容区添加一行（自动插入行间细分割线并加统一内边距）。
    func addRow(_ view: NSView, inset: NSEdgeInsets = NSEdgeInsets(top: 10, left: 14, bottom: 10, right: 14), showSeparator: Bool = true) {
        if showSeparator && !contentStack.arrangedSubviews.isEmpty {
            let lineWrap = NSView()
            lineWrap.translatesAutoresizingMaskIntoConstraints = false
            let line = SettingsDividerView()
            lineWrap.addSubview(line)
            NSLayoutConstraint.activate([
                line.topAnchor.constraint(equalTo: lineWrap.topAnchor),
                line.bottomAnchor.constraint(equalTo: lineWrap.bottomAnchor),
                line.leadingAnchor.constraint(equalTo: lineWrap.leadingAnchor, constant: 14),
                line.trailingAnchor.constraint(equalTo: lineWrap.trailingAnchor, constant: -14),
            ])
            contentStack.addArrangedSubview(lineWrap)
            lineWrap.widthAnchor.constraint(equalTo: contentStack.widthAnchor).isActive = true
        }

        let container = NSView()
        container.translatesAutoresizingMaskIntoConstraints = false
        view.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(view)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: container.topAnchor, constant: inset.top),
            view.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: inset.left),
            view.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -inset.right),
            view.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -inset.bottom),
        ])
        contentStack.addArrangedSubview(container)
        container.widthAnchor.constraint(equalTo: contentStack.widthAnchor).isActive = true
    }

    @objc private func toggleFromButton() {
        setExpanded(!isExpanded, animated: true)
    }

    func setExpanded(_ expanded: Bool, animated: Bool) {
        guard collapsible, expanded != isExpanded else { return }
        isExpanded = expanded
        updateChevron()
        let motion = motionProvider()
        let duration = animated ? motion.duration(for: .sectionToggle) : 0

        if duration <= 0 {
            if expanded {
                collapsedHeightConstraint.isActive = false
                expandedBottomConstraint.isActive = true
                bodyClipView.isHidden = false
                headerDivider.isHidden = false
                bodyClipView.alphaValue = 1
                headerDivider.alphaValue = 1
            } else {
                expandedBottomConstraint.isActive = false
                collapsedHeightConstraint.constant = 0
                collapsedHeightConstraint.isActive = true
                bodyClipView.alphaValue = 0
                headerDivider.alphaValue = 0
                bodyClipView.isHidden = true
                headerDivider.isHidden = true
            }
            superview?.needsLayout = true
            onToggle?(expanded)
            return
        }

        if expanded {
            bodyClipView.isHidden = false
            headerDivider.isHidden = false
            bodyClipView.alphaValue = 0
            headerDivider.alphaValue = 0
            collapsedHeightConstraint.constant = 0
            collapsedHeightConstraint.isActive = true
            expandedBottomConstraint.isActive = false
            layoutSubtreeIfNeeded()
            contentStack.layoutSubtreeIfNeeded()
            let targetHeight = max(1, contentStack.fittingSize.height)
            motion.perform(.sectionToggle, animated: true, animations: {
                self.collapsedHeightConstraint.animator().constant = targetHeight
                self.bodyClipView.animator().alphaValue = 1
                self.headerDivider.animator().alphaValue = 1
                self.superview?.layoutSubtreeIfNeeded()
            }, completion: { [weak self] in
                guard let self, self.isExpanded else { return }
                self.collapsedHeightConstraint.isActive = false
                self.expandedBottomConstraint.isActive = true
                self.bodyClipView.alphaValue = 1
                self.headerDivider.alphaValue = 1
            })
        } else {
            let startHeight = max(1, bodyClipView.bounds.height > 0 ? bodyClipView.bounds.height : contentStack.fittingSize.height)
            expandedBottomConstraint.isActive = false
            collapsedHeightConstraint.constant = startHeight
            collapsedHeightConstraint.isActive = true
            layoutSubtreeIfNeeded()
            motion.perform(.sectionToggle, animated: true, animations: {
                self.collapsedHeightConstraint.animator().constant = 0
                self.bodyClipView.animator().alphaValue = 0
                self.headerDivider.animator().alphaValue = 0
                self.superview?.layoutSubtreeIfNeeded()
            }, completion: { [weak self] in
                guard let self, !self.isExpanded else { return }
                self.bodyClipView.isHidden = true
                self.headerDivider.isHidden = true
            })
        }
        onToggle?(expanded)
    }

    private func updateChevron() {
        let name = isExpanded ? "chevron.down" : "chevron.right"
        let config = NSImage.SymbolConfiguration(pointSize: 11, weight: .semibold)
        toggleButton.image = NSImage(systemSymbolName: name, accessibilityDescription: nil)?
            .withSymbolConfiguration(config)
        toggleButton.contentTintColor = .secondaryLabelColor
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        let appearance = effectiveAppearance
        let rect = bounds.insetBy(dx: 0.5, dy: 0.5)
        let path = NSBezierPath(roundedRect: rect, xRadius: 10, yRadius: 10)
        SettingsPalette.cardBackground(for: appearance).setFill()
        path.fill()
        SettingsPalette.cardBorder(for: appearance).setStroke()
        path.lineWidth = 1
        path.stroke()
    }
}

