import AppKit
import FleetCore

@MainActor
private final class FlippedStackDocumentView: NSView {
    override var isFlipped: Bool { true }
}

@MainActor
final class IdleMembersWindow: NSObject {
    enum RowState: Equatable {
        case waiting
        case restarting
        case alreadyRunning
        case restarted
        case pending
        case probe
        case failed
    }

    let window: NSWindow
    var onRestart: (() -> Void)?
    private let members: [IdleMember]
    private var language: String
    private var rows: [String: NSTextField] = [:]
    private var rowStates: [String: RowState] = [:]
    private let titleLabel = NSTextField(wrappingLabelWithString: "")
    private let hintLabel = NSTextField(wrappingLabelWithString: "")
    private let restartButton = NSButton(title: "", target: nil, action: nil)
    private(set) var isRestarting = false

    init(members: [IdleMember], language: String = "zh") {
        self.members = members
        self.language = language
        let height = min(520, max(210, 196 + CGFloat(members.count) * 26))
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: height),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        super.init()
        window.isReleasedWhenClosed = false
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 420, height: height))
        window.contentView = content

        titleLabel.font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        titleLabel.preferredMaxLayoutWidth = 380
        titleLabel.setContentCompressionResistancePriority(.required, for: .vertical)

        hintLabel.textColor = .secondaryLabelColor
        hintLabel.preferredMaxLayoutWidth = 380
        hintLabel.setContentCompressionResistancePriority(.required, for: .vertical)

        let list = NSStackView()
        list.orientation = .vertical
        list.alignment = .leading
        list.spacing = 4
        list.translatesAutoresizingMaskIntoConstraints = false
        for member in members {
            let row = NSTextField(labelWithString: "")
            row.font = NSFont.systemFont(ofSize: 13)
            row.lineBreakMode = .byTruncatingTail
            rows[member.key] = row
            rowStates[member.key] = .waiting
            list.addArrangedSubview(row)
        }

        let document = FlippedStackDocumentView()
        document.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(list)

        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = document
        scroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        scroll.setContentCompressionResistancePriority(.defaultLow, for: .vertical)

        restartButton.target = self
        restartButton.action = #selector(restart)
        restartButton.bezelStyle = .rounded
        restartButton.keyEquivalent = "\r"
        restartButton.setContentCompressionResistancePriority(.required, for: .vertical)

        let stack = NSStackView(views: [titleLabel, hintLabel, scroll, restartButton])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 16),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -20),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -16),
            scroll.widthAnchor.constraint(equalTo: stack.widthAnchor),
            scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 24),
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            list.topAnchor.constraint(equalTo: document.topAnchor),
            list.leadingAnchor.constraint(equalTo: document.leadingAnchor),
            list.trailingAnchor.constraint(equalTo: document.trailingAnchor),
            list.bottomAnchor.constraint(equalTo: document.bottomAnchor),
        ])
        updateLanguage(language)
        window.center()
    }

    func show(userInitiated: Bool) {
        window.center()
        if userInitiated { window.makeKeyAndOrderFront(nil) }
        else { window.orderFront(nil) }
    }

    func setRestarting(_ active: Bool) {
        isRestarting = active
        restartButton.isEnabled = !active && !members.isEmpty
        restartButton.title = active
            ? L("正在重新开…", "Reopening…", language)
            : L("全部重新开", "Reopen All", language)
    }

    func setRowState(_ state: RowState, for key: String) {
        rowStates[key] = state
        guard let member = members.first(where: { $0.key == key }) else { return }
        rows[key]?.stringValue = formattedRow(name: member.name, state: state)
    }

    func update(key: String, text: String) {
        rowStates.removeValue(forKey: key)
        rows[key]?.stringValue = text
    }

    func updateLanguage(_ language: String) {
        self.language = language
        window.title = L("有成员没在跑", "Inactive Members", language)
        titleLabel.stringValue = language == "en"
            ? (members.count == 1 ? "1 member is not running" : "\(members.count) members are not running")
            : "\(members.count) 个成员没在跑"
        hintLabel.stringValue = L(
            "电脑重新开过之后，会话不会自己回来。可以一次全部重新开。",
            "Terminal sessions do not restore automatically after a reboot. You can reopen them all at once.",
            language
        )
        restartButton.isEnabled = !isRestarting && !members.isEmpty
        restartButton.title = isRestarting
            ? L("正在重新开…", "Reopening…", language)
            : L("全部重新开", "Reopen All", language)
        for member in members {
            if let state = rowStates[member.key] {
                rows[member.key]?.stringValue = formattedRow(name: member.name, state: state)
            }
        }
    }

    private func formattedRow(name: String, state: RowState) -> String {
        let separator = language == "en" ? " — " : "　"
        let status: String
        switch state {
        case .waiting:
            status = L("等着重开", "Waiting to reopen", language)
        case .restarting:
            status = L("正在重新开", "Reopening…", language)
        case .alreadyRunning:
            status = L("本来就在跑", "Already running", language)
        case .restarted:
            status = L("已重新开", "Reopened", language)
        case .pending:
            status = L("待恢复", "Needs a verified session", language)
        case .probe:
            status = L("没能确认是否在跑", "Could not tell whether it is running", language)
        case .failed:
            status = L("没能重新开", "Failed to reopen", language)
        }
        return name + separator + status
    }

    @objc private func restart() {
        guard !isRestarting else { return }
        onRestart?()
    }
}
