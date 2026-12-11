import AppKit

@MainActor
final class WelcomeCard: NSView {
    private let onNewCaptain: () -> Void
    private let onImport: () -> Void
    private let onDemo: () -> Void
    private let titleLabel = NSTextField(labelWithString: "")
    private let detailLabel = NSTextField(wrappingLabelWithString: "")
    private let createButton = NSButton(title: "", target: nil, action: nil)
    private let importButton = NSButton(title: "", target: nil, action: nil)
    private let demoButton = NSButton(title: "", target: nil, action: nil)

    init(
        language: String = "zh",
        onNewCaptain: @escaping () -> Void,
        onImport: @escaping () -> Void,
        onDemo: @escaping () -> Void
    ) {
        self.onNewCaptain = onNewCaptain
        self.onImport = onImport
        self.onDemo = onDemo
        super.init(frame: .zero)
        wantsLayer = true
        refreshBackdropColor()

        let card = NSVisualEffectView()
        card.material = .popover
        card.blendingMode = .withinWindow
        card.state = .active
        card.wantsLayer = true
        card.layer?.cornerRadius = 16
        card.translatesAutoresizingMaskIntoConstraints = false

        titleLabel.font = NSFont.systemFont(ofSize: 22, weight: .bold)
        detailLabel.preferredMaxLayoutWidth = 360
        detailLabel.textColor = .secondaryLabelColor
        detailLabel.alignment = .center

        createButton.target = self
        createButton.action = #selector(createCaptain)
        createButton.bezelStyle = .rounded
        createButton.font = NSFont.systemFont(ofSize: 15, weight: .semibold)
        createButton.controlSize = .large

        importButton.target = self
        importButton.action = #selector(importFleet)
        importButton.bezelStyle = .rounded
        importButton.font = NSFont.systemFont(ofSize: 15, weight: .semibold)
        importButton.controlSize = .large

        let buttons = NSStackView(views: [createButton, importButton])
        buttons.orientation = .horizontal
        buttons.spacing = 12
        buttons.distribution = .fillEqually

        demoButton.target = self
        demoButton.action = #selector(watchDemo)
        demoButton.isBordered = false
        demoButton.contentTintColor = .controlAccentColor

        let stack = NSStackView(views: [titleLabel, detailLabel, buttons, demoButton])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(stack)
        addSubview(card)
        NSLayoutConstraint.activate([
            card.centerXAnchor.constraint(equalTo: centerXAnchor),
            card.centerYAnchor.constraint(equalTo: centerYAnchor),
            card.widthAnchor.constraint(equalToConstant: 440),
            stack.topAnchor.constraint(equalTo: card.topAnchor, constant: 28),
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -24),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -24),
            createButton.widthAnchor.constraint(greaterThanOrEqualToConstant: 140),
            importButton.widthAnchor.constraint(equalTo: createButton.widthAnchor),
        ])
        updateLanguage(language)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        refreshBackdropColor()
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        refreshBackdropColor()
    }

    private func refreshBackdropColor() {
        effectiveAppearance.performAsCurrentDrawingAppearance {
            self.layer?.backgroundColor = NSColor.windowBackgroundColor.withAlphaComponent(0.92).cgColor
        }
    }

    func updateLanguage(_ language: String) {
        titleLabel.stringValue = L("舰队还是空的", "Your fleet is empty", language)
        detailLabel.stringValue = L(
            "先建一位舰长，或把我已经在用的 agent 会话搬进来。也可以先看演示。",
            "Create a captain first, or import agent sessions you already have running. You can also watch a demo.",
            language
        )
        createButton.title = L("新建舰长", "New Captain", language)
        importButton.title = L("导入舰队", "Import Fleet", language)
        demoButton.title = L("看演示", "Watch Demo", language)
    }

    @objc private func createCaptain() { onNewCaptain() }
    @objc private func importFleet() { onImport() }
    @objc private func watchDemo() { onDemo() }
}
