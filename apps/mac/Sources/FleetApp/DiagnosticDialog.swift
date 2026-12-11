import AppKit
import FleetCore

@MainActor
enum DiagnosticDialog {
    static func confirm(_ report: DiagnosticReport, lang: String) -> Bool {
        let alert = makeAlert(report, lang: lang)
        alert.layout()
        alert.window.center()
        return alert.runModal() == .alertSecondButtonReturn
    }

    static func makeAlert(_ report: DiagnosticReport, lang: String) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = L("把诊断发给舰长？", "Send diagnostics to the captain?", lang)
        alert.informativeText = L("请核对下方将发送的内容。会话只统计文件数，看板日志最多取末尾二百千字节，隐去自由文本和密钥。",
                                  "Review what will be sent below. Only session files are counted. The last 200 kilobytes of the board log are filtered to hide free text and secrets.", lang)
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 420, height: 240))
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        let view = NSTextView(frame: scroll.contentView.bounds)
        view.isEditable = false
        view.isRichText = false
        view.font = .systemFont(ofSize: NSFont.systemFontSize)
        view.textContainerInset = NSSize(width: 6, height: 6)
        view.autoresizingMask = [.width]
        view.string = preview(report, lang: lang)
        scroll.documentView = view
        alert.accessoryView = scroll
        let cancel = alert.addButton(withTitle: L("取消", "Cancel", lang))
        let send = alert.addButton(withTitle: L("发送", "Send", lang))
        send.keyEquivalent = ""
        cancel.keyEquivalent = "\r"
        alert.window.defaultButtonCell = cancel.cell as? NSButtonCell
        return alert
    }

    static func preview(_ r: DiagnosticReport, lang: String) -> String {
        func l(_ zh: String, _ en: String) -> String { L(zh, en, lang) }
        let unknown = l("无法读取", "Unavailable")
        let none = l("无", "None")
        let names = ["codex": "Codex", "claude": "Claude", "cursor-agent": "Cursor", "opencode": "OpenCode", "agy": "Antigravity"]
        func program(_ key: String) -> String { names[key.lowercased()] ?? key }
        let tools = r.tools.map { "\(program($0.program))  \($0.version ?? unknown)  \($0.path)" }
        let stores = r.stores.map {
            let count = $0.fileCount.map { "\($0)" } ?? unknown
            return "\(program($0.program))  " + ($0.exists ? l("有目录，文件数 \(count)", "Folder present, file count \(count)") : l("无目录", "Folder absent"))
        }
        let members = r.members?.map {
            let location = switch $0.backend {
            case "tmux": l("后台终端", "Background terminal")
            case "iTerm2": "iTerm2"
            default: l("别处", "Elsewhere")
            }
            return "\($0.key)  \(program($0.vendor))  \(location)  " + ($0.hasSession ? l("有会话号", "Session linked") : l("无会话号", "No session linked"))
        } ?? [unknown]
        let chip = r.chip == "Apple silicon" ? l("苹果芯片", "Apple silicon") : l("英特尔芯片", "Intel")
        return [
            [l("电脑名称　", "Computer   ") + r.computerName,
             "Starfix  \(r.version) (\(r.build))", l("提交号　", "Revision   ") + r.commit,
             l("系统版本　", "System version   ") + r.system, l("芯片　", "Chip   ") + chip],
            [l("对话程序、版本与位置", "Conversation programs, versions and locations")] + (tools.isEmpty ? [none] : tools),
            [l("会话目录与文件份数", "Session folders and file counts"),
             l("Codex 主目录　", "Codex home folder   ") + (r.codexHomeExists ? l("存在", "Present") : l("缺失", "Absent"))] + stores,
            [l("成员标识、程序、打开位置与会话绑定", "Member keys, programs, locations and session links")] + (members.isEmpty ? [none] : members),
            [l("已脱敏的看板日志", "Redacted board log"), r.boardLog.map { $0.isEmpty ? none : $0 } ?? unknown]
        ].map { $0.joined(separator: "\n") }.joined(separator: "\n\n")
    }
}
