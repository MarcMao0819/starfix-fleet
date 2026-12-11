import AppKit

@MainActor
enum TerminalAnswerInput {
    private(set) static var modalActive = false
    /// Test seam replacing the modal alert. Nil presents the native NSAlert.
    static var prompt: (@MainActor (String, String) -> String?)?

    static func read(_ title: String, language: String) -> String? {
        modalActive = true
        defer { modalActive = false }
        if let prompt {
            let text = prompt(title, language)?.trimmingCharacters(in: .whitespacesAndNewlines)
            return text?.isEmpty == false ? text : nil
        }
        let alert = NSAlert()
        alert.messageText = title
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.placeholderString = L("填写答案", "Your answer", language)
        alert.accessoryView = field
        alert.addButton(withTitle: L("确认", "Confirm", language))
        alert.addButton(withTitle: L("取消", "Cancel", language))
        alert.window.initialFirstResponder = field
        alert.window.level = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue + 2)
        if !PreviewCapture.requested { NSApp.activate() }
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}
