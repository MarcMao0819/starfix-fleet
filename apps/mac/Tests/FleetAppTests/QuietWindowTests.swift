import AppKit
import CoreGraphics
import FleetCore
import QuartzCore
import QuietTestWindows
import Testing
import WebKit
@testable import FleetApp

@MainActor
@Suite(.enabled(if: ProcessInfo.processInfo.environment["FLEET_TEST_QUIET_WINDOWS"] == "1"))
struct QuietWindowTests {
    @Test func candidateEscapeAndStatusRefreshPreserveComposerResponder() throws {
        let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let screens = [RailDisplay(frame: screen, visible: screen)]
        let name = "candidate-focus-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens })
        defer { owner.teardown() }
        let editor = NSTextView()
        let composer = ModulePanel(view: editor)
        let rect = CGRect(x: 260, y: 340, width: 470, height: 130)
        owner.install(composer, id: "composer", frame: rect, name: "Message")
        #expect(composer.makeFirstResponder(editor))
        editor.setMarkedText("候", selectedRange: NSRange(location: 1, length: 0),
                             replacementRange: NSRange(location: NSNotFound, length: 0))
        let status = ModulePanel(view: NSView())
        let composerRequests = FleetWindowKeyRequests(composer)
        let statusRequests = FleetWindowKeyRequests(status)
        owner.install(status, id: "status", frame: rect.offsetBy(dx: 0, dy: 160), name: "Status")
        owner.fitContent("composer", size: CGSize(width: 470, height: 150))
        owner.composerOrb.handleOutsideClick(screenPoint: .zero, window: nil)
        owner.handleEscape(in: composer)
        #expect(!owner.composerOrb.collapsed)
        #expect(composer.firstResponder === editor)
        #expect(FleetWindowKeyRequests(composer) == composerRequests)
        #expect(FleetWindowKeyRequests(status) == statusRequests)
        #expect(editor.hasMarkedText())
    }

    @Test func passivePromptsOrderWithoutRequestingTheKeyboard() throws {
        let name = "prompt-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let idle = IdleMembersWindow(members: [])
        let permissions = PermissionsWindow(defaults: defaults)
        defer { idle.window.orderOut(nil); permissions.window?.orderOut(nil) }
        idle.show(userInitiated: false)
        permissions.present(userInitiated: false)
        let guide = try #require(permissions.window)
        for window in [idle.window, guide] {
            #expect(window.isVisible)
            #expect(FleetWindowKeyRequests(window) == 0)
        }
        idle.show(userInitiated: true)
        permissions.present(userInitiated: true)
        #expect(FleetWindowKeyRequests(idle.window) > 0)
        #expect(FleetWindowKeyRequests(guide) > 0)
    }

    @Test func reopenRestoresOnlyTheInitiatingTerminalResponder() throws {
        let window = NSWindow(contentRect: .zero, styleMask: .titled, backing: .buffered, defer: false)
        let root = NSView(), terminal = NSView()
        let chat = NSTextView(), terminalEditor = NSTextView()
        window.contentView = root
        root.addSubview(chat)
        root.addSubview(terminal)
        terminal.addSubview(terminalEditor)
        func capture() -> TerminalTab.ReopenFocus? { TerminalTab.ReopenFocus(terminal: terminal, key: true) }
        try #require(window.makeFirstResponder(chat))
        #expect(capture() == nil)
        try #require(window.makeFirstResponder(terminalEditor))
        let focus = try #require(capture())
        #expect(focus.stillOwns(terminal, key: true))
        #expect(!focus.stillOwns(terminal, key: false))
        try #require(window.makeFirstResponder(chat))
        #expect(!focus.stillOwns(terminal, key: true))
        try #require(window.makeFirstResponder(terminalEditor))
        #expect(!focus.stillOwns(terminal, key: true))
        try #require(window.makeFirstResponder(nil))
        #expect(capture() == nil)
        window.contentView = terminal
        let standalone = try #require(capture())
        #expect(standalone.stillOwns(terminal, key: true))
        NotificationCenter.default.post(name: NSWindow.didResignKeyNotification, object: window)
        #expect(!standalone.stillOwns(terminal, key: true))
    }

    @Test func orderedWindowsAreTransparentAtTheWindowServer() throws {
        let rect = CGRect(x: 100, y: 180, width: 320, height: 240)
        let window = NSWindow(contentRect: rect, styleMask: .titled, backing: .buffered, defer: false)
        let panel = ModulePanel(view: WKWebView(frame: .zero))
        panel.moduleID = "composer"
        defer {
            panel.orderOut(nil)
            window.orderOut(nil)
        }

        for item in [window, panel] {
            try #require(FleetWindowActuallyIgnoresMouseEvents(item))
            #expect(!item.ignoresMouseEvents)
            for requested in [true, false] {
                item.ignoresMouseEvents = requested
                try #require(FleetWindowActuallyIgnoresMouseEvents(item))
                #expect(item.ignoresMouseEvents == requested)
            }
            item.setFrame(rect, display: true)
            item.alphaValue = 0.75
            let requests = FleetWindowKeyRequests(item)
            item.makeKeyAndOrderFront(nil)
            #expect(FleetWindowKeyRequests(item) > requests)
            item.orderFrontRegardless()
            NSApp.activate()
            let deadline = Date().addingTimeInterval(2)
            var info: [[String: Any]]?
            while info?.first == nil, Date() < deadline {
                CATransaction.flush()
                let number = item.windowNumber
                if number > 0 {
                    info = CGWindowListCopyWindowInfo(.optionIncludingWindow, CGWindowID(number))
                        as? [[String: Any]]
                }
                if info?.first == nil {
                    RunLoop.current.run(until: Date().addingTimeInterval(0.02))
                }
            }
            let row = try #require(info?.first)
            #expect(FleetWindowActuallyIgnoresMouseEvents(item))
            #expect(row[kCGWindowAlpha as String] as? Double == 0)
            #expect(item.frame == rect && item.isVisible && item.alphaValue == 0.75)
            #expect(item.isExcludedFromWindowsMenu && !item.isKeyWindow)
            #expect(NSApp.activationPolicy() == .prohibited && !NSApp.isActive)
        }
    }
}
