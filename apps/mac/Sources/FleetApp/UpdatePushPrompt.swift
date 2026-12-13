import AppKit
import Foundation
import FleetCore

/// Wording of the pushed-update prompt, from section 5 of the contract.
enum UpdatePushCopy {
    /// The upstream names itself, so its 8-character fingerprint always follows the name.
    static func title(_ prompt: UpdatePushCoordinator.Prompt, language: String) -> String {
        let target = UpdateVersion.display(prompt.version, build: prompt.build, language: language)
        let local = prompt.local.map { UpdateVersion.display(prompt.localVersion, build: $0, language: language) }
            ?? (language == "en" ? "unknown" : "未知")
        let fp8 = HostSendStatus.fp8(prompt.fingerprint)
        return language == "en"
            ? "\(prompt.alias) (\(fp8)) pushed a new build \(target) (this Mac: \(local))."
            : "\(prompt.alias)（\(fp8)）推送了新版 \(target)（本机 \(local)）。"
    }

    static func detail(language: String) -> String {
        language == "en"
            ? "Updating restarts Starfix. Members in tmux will be reattached."
            : "更新会重启 Starfix，tmux 里的成员会被重新续接。"
    }

    static func countdown(_ seconds: Int, language: String) -> String {
        language == "en" ? "Installing automatically in \(seconds) s." : "\(seconds) 秒后自动安装。"
    }

    static func install(language: String) -> String { language == "en" ? "Update now" : "现在更新" }
    static func later(automatic: Bool, language: String) -> String {
        automatic ? (language == "en" ? "Cancel" : "取消") : (language == "en" ? "Later" : "稍后")
    }
    static func windowTitle(language: String) -> String { language == "en" ? "Pushed update" : "推送的更新" }
}

/// The prompt's own content view, so it can be drawn off screen and tested without a modal alert.
@MainActor
final class UpdatePushPromptView: NSView {
    let titleLabel = NSTextField(wrappingLabelWithString: "")
    let detailLabel = NSTextField(wrappingLabelWithString: "")
    let countdownLabel = NSTextField(labelWithString: "")
    let installButton = NSButton(title: "", target: nil, action: nil)
    let laterButton = NSButton(title: "", target: nil, action: nil)
    var onChoice: ((UpdatePushChoice) -> Void)?
    static let width: CGFloat = 420

    init(prompt: UpdatePushCoordinator.Prompt, language: String, remaining: Int?) {
        super.init(frame: NSRect(x: 0, y: 0, width: Self.width, height: 160))
        titleLabel.stringValue = UpdatePushCopy.title(prompt, language: language)
        titleLabel.font = .boldSystemFont(ofSize: 13)
        titleLabel.lineBreakMode = .byTruncatingMiddle
        titleLabel.maximumNumberOfLines = 2
        detailLabel.stringValue = UpdatePushCopy.detail(language: language)
        detailLabel.textColor = .secondaryLabelColor
        countdownLabel.textColor = .systemOrange
        countdownLabel.isHidden = !prompt.automatic
        setRemaining(remaining ?? Int(UpdatePushCoordinator.countdown), language: language)
        installButton.title = UpdatePushCopy.install(language: language)
        installButton.bezelStyle = .rounded
        installButton.keyEquivalent = "\r"
        laterButton.title = UpdatePushCopy.later(automatic: prompt.automatic, language: language)
        laterButton.bezelStyle = .rounded
        laterButton.keyEquivalent = "\u{1b}"
        installButton.target = self
        installButton.action = #selector(choseInstall)
        laterButton.target = self
        laterButton.action = #selector(choseLater)
        let buttons = NSStackView(views: [laterButton, installButton])
        buttons.orientation = .horizontal
        buttons.spacing = 8
        let column = NSStackView(views: [titleLabel, detailLabel, countdownLabel, buttons])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 10
        column.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 18, right: 20)
        column.setCustomSpacing(16, after: countdownLabel)
        column.translatesAutoresizingMaskIntoConstraints = false
        addSubview(column)
        NSLayoutConstraint.activate([
            column.leadingAnchor.constraint(equalTo: leadingAnchor),
            column.trailingAnchor.constraint(equalTo: trailingAnchor),
            column.topAnchor.constraint(equalTo: topAnchor),
            column.bottomAnchor.constraint(equalTo: bottomAnchor),
            widthAnchor.constraint(equalToConstant: Self.width),
            titleLabel.widthAnchor.constraint(equalToConstant: Self.width - 40),
            detailLabel.widthAnchor.constraint(equalToConstant: Self.width - 40),
        ])
        setAccessibilityLabel(UpdatePushCopy.windowTitle(language: language))
        frame.size = fittingSize
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    func setRemaining(_ seconds: Int, language: String) {
        countdownLabel.stringValue = UpdatePushCopy.countdown(max(0, seconds), language: language)
    }

    @objc private func choseInstall() { onChoice?(.install) }
    @objc private func choseLater() { onChoice?(.later) }
}

/// Shows the prompt in a small floating panel without activating the App or taking the keyboard from another program.
@MainActor
final class UpdatePushPanel {
    private let language: () -> String
    private var panel: NSPanel?
    private var ticker: Timer?

    init(language: @escaping () -> String) {
        self.language = language
    }

    func show(_ prompt: UpdatePushCoordinator.Prompt, choose: @escaping @MainActor (UpdatePushChoice) -> Void) -> (@MainActor () -> Void) {
        close()
        let language = language()
        let content = UpdatePushPromptView(prompt: prompt, language: language, remaining: nil)
        let panel = NSPanel(contentRect: NSRect(origin: .zero, size: content.frame.size),
                            styleMask: [.titled, .nonactivatingPanel, .utilityWindow], backing: .buffered, defer: false)
        panel.title = UpdatePushCopy.windowTitle(language: language)
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.level = .floating
        panel.contentView = content
        panel.center()
        content.onChoice = { choice in choose(choice) }
        panel.orderFrontRegardless()
        self.panel = panel
        if let deadline = prompt.deadline {
            ticker = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak content] _ in
                MainActor.assumeIsolated {
                    content?.setRemaining(Int(deadline.timeIntervalSinceNow.rounded(.up)), language: language)
                }
            }
        }
        return { [weak self] in self?.close() }
    }

    private func close() {
        ticker?.invalidate()
        ticker = nil
        panel?.orderOut(nil)
        panel = nil
    }
}
