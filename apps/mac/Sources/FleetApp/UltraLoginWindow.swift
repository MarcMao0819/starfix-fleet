import AppKit
import SwiftTerm

/// 登录专用的可见终端，不接入成员窗、看板、会话记录或终端预览。
@MainActor
final class UltraLoginWindow: NSObject, LocalProcessTerminalViewDelegate, NSWindowDelegate {
    let window: NSWindow
    private let terminal: LocalProcessTerminalView
    private var finished: (() -> Void)?
    private var running = false

    init(client: APIAllowanceClient, language: String, finished: @escaping () -> Void) {
        let rect = NSRect(x: 0, y: 0, width: 760, height: 460)
        window = NSWindow(contentRect: rect, styleMask: [.titled, .closable, .resizable],
                          backing: .buffered, defer: false)
        terminal = LocalProcessTerminalView(frame: rect)
        self.finished = finished
        super.init()
        window.isReleasedWhenClosed = false
        window.title = L("登录 Ultra", "Log in to Ultra", language)
        window.contentView = terminal
        window.delegate = self
        terminal.processDelegate = self
        window.center()
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(terminal)
        var env = client.environment
        env["TERM"] = "xterm-256color"
        running = true
        terminal.startProcess(
            executable: "/usr/bin/python3",
            args: ["-I", "-B", client.scripts.appendingPathComponent("opencode/opencode").path,
                   "login", "--standalone", "--profile", "google-ultra"],
            environment: env.map { $0.key + "=" + $0.value },
            execName: nil, currentDirectory: client.home
        )
    }

    func windowWillClose(_ notification: Notification) {
        terminal.processDelegate = nil
        if running { terminal.terminate() }
        finished?()
        finished = nil
    }

    func sizeChanged(source: LocalProcessTerminalView, newCols: Int, newRows: Int) {}
    func setTerminalTitle(source: LocalProcessTerminalView, title: String) {}
    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}

    func processTerminated(source: TerminalView, exitCode: Int32?) {
        running = false
        if exitCode == 0 { window.close() }
    }
}
