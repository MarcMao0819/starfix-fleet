import AppKit
import FleetCore

@MainActor
private final class FlippedAlertBodyView: NSView {
    override var isFlipped: Bool { true }
}

@MainActor
final class StartupAlert: NSObject {
    let window: NSWindow
    var onRecheck: (() -> Void)?
    private var language: String
    private var copied = false
    private let remedyTitleLabel = NSTextField(labelWithString: "")
    private let copyButton = NSButton(title: "", target: nil, action: nil)
    private let recheckButton = NSButton(title: "", target: nil, action: nil)
    private let quitButton = NSButton(title: "", target: nil, action: nil)

    init(problem: StartupProblem, language: String = "zh") {
        self.language = language
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 280),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        super.init()
        window.isReleasedWhenClosed = false
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 520, height: 280))
        window.contentView = content

        let step = NSTextField(wrappingLabelWithString: problem.step)
        step.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        let why = NSTextField(wrappingLabelWithString: problem.why)
        why.font = NSFont.systemFont(ofSize: 13)
        remedyTitleLabel.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        let remedy = NSTextField(wrappingLabelWithString: problem.remedy)
        remedy.font = NSFont.systemFont(ofSize: 13)
        for label in [step, why, remedy] {
            label.preferredMaxLayoutWidth = 464
        }

        let bodyStack = NSStackView(views: [step, why, remedyTitleLabel, remedy])
        bodyStack.orientation = .vertical
        bodyStack.alignment = .leading
        bodyStack.spacing = 8
        bodyStack.translatesAutoresizingMaskIntoConstraints = false

        let document = FlippedAlertBodyView()
        document.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(bodyStack)

        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = document
        scroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        scroll.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        copyButton.target = self
        copyButton.action = #selector(copyDiagnostics(_:))
        copyButton.bezelStyle = .rounded
        copyButton.identifier = NSUserInterfaceItemIdentifier(problem.diagnostics)

        recheckButton.target = self
        recheckButton.action = #selector(recheck)
        recheckButton.bezelStyle = .rounded

        quitButton.target = self
        quitButton.action = #selector(quit)
        quitButton.bezelStyle = .rounded

        let buttons = NSStackView(views: [copyButton, recheckButton, quitButton])
        buttons.orientation = .horizontal
        buttons.spacing = 8
        buttons.setContentCompressionResistancePriority(.required, for: .vertical)

        let stack = NSStackView(views: [scroll, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 20),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -20),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -20),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor),
            scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 80),
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            bodyStack.topAnchor.constraint(equalTo: document.topAnchor),
            bodyStack.leadingAnchor.constraint(equalTo: document.leadingAnchor),
            bodyStack.trailingAnchor.constraint(equalTo: document.trailingAnchor),
            bodyStack.bottomAnchor.constraint(equalTo: document.bottomAnchor),
        ])
        updateLanguage(language)
        content.layoutSubtreeIfNeeded()
        let naturalHeight = bodyStack.fittingSize.height + buttons.fittingSize.height + 58
        window.setContentSize(NSSize(width: 520, height: min(560, max(240, ceil(naturalHeight)))))
        window.center()
    }

    func updateLanguage(_ language: String) {
        self.language = language
        window.title = L("没能准备好", "Startup Check Failed", language)
        remedyTitleLabel.stringValue = L("怎么办", "How to fix", language)
        copyButton.title = copied
            ? L("已复制", "Copied", language)
            : L("复制诊断信息", "Copy Diagnostics", language)
        recheckButton.title = L("重新检查", "Check Again", language)
        quitButton.title = L("退出", "Quit", language)
    }

    func show() {
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    @objc private func copyDiagnostics(_ sender: NSButton) {
        let text = sender.identifier?.rawValue ?? ""
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        copied = true
        sender.title = L("已复制", "Copied", language)
    }

    @objc private func recheck() {
        onRecheck?()
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }
}
