import AppKit

/// Shared by add and edit. The sheet stays open until the exact checked values are saved.
@MainActor
final class RemoteHostForm: NSObject, NSTextFieldDelegate {
    struct Values: Equatable {
        let alias: String
        let address: String
        let sshPort: Int
        let boardPort: Int
    }

    let alert = NSAlert()
    let alias = NSTextField()
    let address = NSTextField()
    let sshPort = NSTextField()
    let port = NSTextField()
    let status = NSTextField(wrappingLabelWithString: "")
    static let fieldWidth: CGFloat = 300
    static let changed = "这个地址上的主机钥匙和原来记下的不一样，可能不是同一台电脑。请先跟对方核对"
    static let unreachable = "现在连不上这个地址，仍然保存吗？"

    private let editing: Bool
    private var confirmation: Values?
    private var closed = false
    private var checking = false
    private var submitTitle: String { FormCopy.text(editing ? "保存" : "选择钥匙…") }
    var check: ((Values) async -> PeerCommandResult?)?
    var save: ((Values, Bool) throws -> Void)?
    var onClose: (() -> Void)?

    init(boardPort: Int, alias label: String = "", address destination: String = "", sshPort number: Int = 22,
         editing: Bool = false) {
        self.editing = editing
        super.init()
        alert.messageText = FormCopy.text(editing ? "编辑远程主机" : "添加远程主机")
        if !editing { alert.informativeText = FormCopy.text("填写远程主机的连接信息，再选择这台电脑上的 SSH 私钥。") }
        alias.stringValue = label
        alias.placeholderString = FormCopy.text("选填，例如：旁边那台 Mac")
        address.stringValue = destination
        address.placeholderString = FormCopy.text("用户@主机")
        sshPort.stringValue = String(number)
        port.stringValue = String(boardPort)
        let fields = [alias, address, sshPort, port]
        let labels = ["称呼", "SSH 地址", "SSH 端口", "看板端口"]
        var rows: [[NSView]] = zip(labels, fields).map { key, field in
            let title = FormCopy.text(key)
            let label = NSTextField(labelWithString: title)
            label.alignment = .right
            field.delegate = self
            field.setAccessibilityLabel(title)
            field.widthAnchor.constraint(equalToConstant: Self.fieldWidth).isActive = true
            return [label, field]
        }
        status.preferredMaxLayoutWidth = Self.fieldWidth
        status.textColor = .systemRed
        status.heightAnchor.constraint(greaterThanOrEqualToConstant: 64).isActive = true
        rows.append([NSGridCell.emptyContentView, status])
        let grid = NSGridView(views: rows)
        grid.columnSpacing = 10
        grid.rowSpacing = 8
        grid.rowAlignment = .firstBaseline
        grid.column(at: 0).xPlacement = .trailing
        grid.frame.size = grid.fittingSize
        alert.accessoryView = grid
        let choose = alert.addButton(withTitle: submitTitle)
        choose.keyEquivalent = "\r"
        let cancel = alert.addButton(withTitle: FormCopy.text("取消"))
        cancel.keyEquivalent = "\u{1b}"
        alert.window.initialFirstResponder = alias
        alias.nextKeyView = address
        address.nextKeyView = sshPort
        sshPort.nextKeyView = port
        port.nextKeyView = choose
        choose.nextKeyView = cancel
        cancel.nextKeyView = alias
    }

    func present(on parent: NSWindow) {
        alert.layout()
        alert.buttons[0].target = self
        alert.buttons[0].action = #selector(start)
        alert.buttons[1].target = self
        alert.buttons[1].action = #selector(close)
        parent.beginSheet(alert.window) { [weak self] _ in self?.onClose?() }
    }

    private func portNumber(_ field: NSTextField) -> Int? {
        let value = field.stringValue
        guard value.utf8.allSatisfy({ (48...57).contains($0) }), let n = Int(value),
              (1...65535).contains(n) else { return nil }
        return n
    }

    private func validate() -> Values? {
        let name = address.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let pattern = #"\A(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*\z"#
        guard name.range(of: pattern, options: .regularExpression) != nil else {
            status.stringValue = FormCopy.text("请填写有效的 SSH 地址")
            return nil
        }
        guard let ssh = portNumber(sshPort), let board = portNumber(port) else {
            status.stringValue = FormCopy.text("端口必须是 1 到 65535 的整数")
            return nil
        }
        status.stringValue = ""
        return Values(alias: alias.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
                      address: name, sshPort: ssh, boardPort: board)
    }

    func controlTextDidChange(_ notification: Notification) {
        confirmation = nil
        alert.buttons[0].title = submitTitle
        _ = validate()
    }

    @objc private func start() { Task { await submit() } }

    func submit() async {
        guard !closed, !checking, let values = validate() else { return }
        let offline = confirmation == values
        if !offline {
            checking = true
            for field in [alias, address, sshPort, port] { field.isEnabled = false }
            alert.buttons[0].isEnabled = false
            let result = await check?(values)
            for field in [alias, address, sshPort, port] { field.isEnabled = true }
            alert.buttons[0].isEnabled = true
            checking = false
            guard !closed, let result else { return }
            switch result.code {
            case "OK", "HOST_KEY_UNKNOWN": break
            case "UNREACHABLE":
                confirmation = values
                status.stringValue = FormCopy.text(Self.unreachable)
                alert.buttons[0].title = FormCopy.text("仍然保存")
                return
            case "HOST_KEY_CHANGED":
                status.stringValue = FormCopy.text(Self.changed)
                return
            default:
                status.stringValue = FormCopy.text("地址检查失败，请核对连接信息后重试")
                return
            }
        }
        do {
            try save?(values, offline)
            close()
        } catch {
            status.stringValue = FormCopy.text("未能保存远程主机，请重试")
        }
    }

    @objc private func close() {
        closed = true
        if let parent = alert.window.sheetParent { parent.endSheet(alert.window) }
        alert.window.orderOut(nil)
    }
}
