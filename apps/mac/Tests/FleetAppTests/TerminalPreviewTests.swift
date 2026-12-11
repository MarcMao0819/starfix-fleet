import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@Suite @MainActor
struct TerminalPreviewTests {
    private func tabs(in view: NSView?) -> [TerminalTab] {
        guard let view else { return [] }
        if let tab = view as? TerminalTab { return [tab] }
        return view.subviews.flatMap { tabs(in: $0) }
    }

    @Test func openPreviewFollowsSelectionUntilClosed() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        // No window is ordered on screen; neither fictitious session can start a reader.
        try Data(#"{"lead":{"backend":"iterm","iterm":"one"},"crew":{"backend":"iterm","iterm":"two"},"other":{"backend":"tmux"}}"#.utf8)
            .write(to: env.fleetTable)
        let window = ClientWindow(env: env)
        defer { window.teardown() }
        func keys() -> [String] { tabs(in: window.contentView).map(\.memberKey) }
        window.bridge.onMemberOpened?("lead")
        #expect(keys().isEmpty)
        window.openTerminalTab(key: "lead")
        #expect(keys() == ["lead"])
        let firstTab = try #require(tabs(in: window.contentView).first)
        #expect(firstTab.frame.width > 0 && firstTab.frame.height > 0)
        #expect(firstTab.appearance?.name == .aqua)
        window.bridge.onMemberOpened?("crew")
        #expect(keys() == ["crew"])
        let oldTab = try #require(tabs(in: window.contentView).first)
        try Data(#"{"lead":{"backend":"iterm","iterm":"one"},"crew":{"backend":"iterm","iterm":"new"},"other":{"backend":"tmux"}}"#.utf8)
            .write(to: env.fleetTable)
        window.refreshPreviewBinding()
        let rebound = try #require(tabs(in: window.contentView).first)
        #expect(rebound !== oldTab && rebound.connectedMember?.iterm == "new")
        window.bridge.onMemberOpened?("other")
        #expect(keys() == ["other"])
        window.bridge.onMemberOpened?(nil)
        #expect(keys().isEmpty)
        window.bridge.onMemberOpened?("lead")
        #expect(keys() == ["lead"])
        window.closePreview()
        window.bridge.onMemberOpened?("crew")
        #expect(keys().isEmpty)
    }

    @Test func zeroBoundsInitialTabLaysOutMirrorBelowToolbarAfterResize() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        try Data(#"{"lead":{"backend":"iterm","iterm":"A1B2C3D4"}}"#.utf8).write(to: env.fleetTable)
        let tab = TerminalTab(env: env, key: "lead", name: "舰长", frame: .zero)
        defer { tab.closeTab() }
        tab.frame = NSRect(x: 0, y: 0, width: 420, height: 500)
        tab.layoutSubtreeIfNeeded()
        let scroll = try #require(tab.subviews.compactMap { $0 as? NSScrollView }.first)
        #expect(scroll.frame.width == 420)
        #expect(scroll.frame.height == 468)
        #expect(scroll.backgroundColor == .white)
    }

    @Test func terminalInputKeepsUnicodeControlAndArrowBytes() throws {
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        let grid = ITermGrid(pasteboard: pasteboard)
        var sent: [String] = []
        grid.send = { sent.append($0) }
        grid.insertText("宽字符", replacementRange: NSRange(location: NSNotFound, length: 0))
        for (key, chars, flags): (UInt16, String, NSEvent.ModifierFlags) in
            [(36, "\r", []), (8, "\u{03}", .control), (123, "\u{f702}", []), (126, "\u{f700}", [])] {
            let event = try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags,
                timestamp: 0, windowNumber: 0, context: nil, characters: chars,
                charactersIgnoringModifiers: chars, isARepeat: false, keyCode: key))
            grid.keyDown(with: event)
        }
        pasteboard.setString("第一行\n第二行", forType: .string)
        grid.paste(nil)
        #expect(sent == ["宽字符", "\r", "\u{03}", "\u{1b}[D", "\u{1b}[A", "第一行\n第二行"])
    }

    @Test func tallPreviewShowsOnlyTheSourceScreenUntilScrolled() throws {
        let view = NSScrollView(frame: NSRect(x: 0, y: 0, width: 500, height: 450))
        let grid = ITermGrid()
        view.documentView = grid
        var fetched: [Int] = []
        grid.fetch = { fetched.append($0) }
        let newTop = 160
        let frame = PreviewUpdate(token: "sample", kind: "screen", top: newTop, floor: 0,
                                  bg: 0, cursorX: 0, cursorY: 0, rows: [[], []])
        grid.apply(frame)
        #expect(view.contentView.bounds.minY == CGFloat(newTop) * 16)
        #expect(fetched.isEmpty)
    }

    @Test func hideITermIsOptInAndUsesTheSettingsSwitch() throws {
        let name = "fleet.test." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let preferences = DisplayPreferences(defaults)
        var active = true
        var hides = 0
        let background = ITermBackground(preferences: preferences, isFleetActive: { active }, hide: { hides += 1 })
        let settings = SettingsController(language: "zh", preferences: preferences)
        settings.onITermPreferenceChanged = { background.preferenceChanged() }
        func findButton(_ view: NSView?) -> NSButton? {
            guard let view else { return nil }
            if let button = view as? NSButton, button.title == DisplayChoice.hideITerm.title("zh") { return button }
            return view.subviews.lazy.compactMap(findButton).first
        }
        let button = try #require(findButton(settings.window.contentView))
        background.start()
        defer { background.stop() }
        #expect(button.state == .off)
        #expect(hides == 0)
        button.performClick(nil)
        #expect(preferences.hideITerm && hides == 1)
        settings.updateLanguage("en")
        #expect(button.title == "Hide iTerm2 in the background")
        active = false
        background.preferenceChanged()
        #expect(hides == 1)
        active = true
        background.fleetActivated()
        #expect(hides == 2)
        let nextLaunch = ITermBackground(preferences: DisplayPreferences(defaults), hide: { hides += 1 })
        nextLaunch.start()
        nextLaunch.stop()
        #expect(hides == 3)
        button.performClick(nil)
        background.fleetActivated()
        #expect(!preferences.hideITerm && hides == 3)
    }
}

@Suite(.serialized) @MainActor
struct TerminalFocusTests {
    private func isolatedWindow(display: RailDisplay? = nil) throws -> (ClientWindow, URL, UserDefaults, String) {
        try #require(DisplayEnvironment.suite != nil)
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let domain = "termfocus-" + UUID().uuidString
        let prefs = try #require(UserDefaults(suiteName: domain))
        let screen = display ?? RailDisplay(frame: CGRect(x: 0, y: 0, width: 1000, height: 800),
                                 visible: CGRect(x: 0, y: 0, width: 1000, height: 800), id: "built-in")
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
            "FLEET_TMUX_SOCKET": root.appendingPathComponent("sock").path,
        ])
        let window = ClientWindow(env: env, moduleDefaults: prefs, moduleDisplays: { [screen] },
                                  pointer: { CGPoint(x: 500, y: 400) })
        return (window, root, prefs, domain)
    }

    /// Wait until the slide task has committed, not until a wall clock expires.
    /// One long turn on the main actor used to burn the whole budget before the animation ran.
    private func waitUntil(_ predicate: () -> Bool, seconds: Double = 2) async -> Bool {
        let turns = max(1, Int(seconds / 0.016))
        for _ in 0..<turns {
            if predicate() { return true }
            await Task.yield()
            try? await Task.sleep(for: .milliseconds(16))
        }
        return predicate()
    }

    @Test func switchToTerminalRaisesTheClientWindow() async throws {
        let (window, root, prefs, domain) = try isolatedWindow()
        defer {
            window.teardown()
            prefs.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
        #expect(!window.isVisible)
        window.openTerminalTab(key: "crew")
        #expect(window.isVisible)
        window.orderOut(nil)
        #expect(!window.isVisible)
        window.openTerminalTab(key: "crew")
        #expect(window.isVisible)
    }

    @Test func switchToTerminalOrdersAndUntucksADetachedPanel() async throws {
        let (window, root, prefs, domain) = try isolatedWindow()
        defer {
            window.teardown()
            prefs.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
        let panel = ModulePanel(view: NSView())
        window.modules.install(panel, id: "terminal",
                                frame: CGRect(x: 0, y: 280, width: 320, height: 240), name: "终端")
        panel.orderOut(nil)
        #expect(!panel.isVisible)
        window.openTerminalTab(key: "crew")
        #expect(panel.isVisible)

        let edge = window.modules.edgeController(for: "terminal")
        edge.restore("left", sleeping: true)
        #expect(await waitUntil { edge.slideSettled && edge.tucked && panel.alphaValue == 0 })
        window.openTerminalTab(key: "crew")
        #expect(await waitUntil {
            edge.slideSettled && !edge.tucked && panel.alphaValue > 0.9
                && panel.frame.intersects(CGRect(x: 0, y: 0, width: 1000, height: 800))
        })
    }

    @Test func detachedChatButtonOpensMemberTerminalBesideChat() async throws {
        let display = try #require(DisplayEnvironment.screens.first?.display)
        let (window, root, prefs, domain) = try isolatedWindow(display: display)
        defer {
            window.teardown()
            prefs.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
        try Data(#"{"crew-a":{"backend":"tmux","name":"演示舰员","role":"crew"}}"#.utf8)
            .write(to: window.env.fleetTable)
        try #require(await waitUntil { window.bridge.pageLoaded })
        let web = try #require(window.bridge.webView)
        let screen = display.visible
        let frame = CGRect(x: screen.minX, y: screen.midY - 160, width: 340, height: 320)
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'crew-a', name:'演示舰员'}); true")
        let layout = try JSONEncoder().encode(["member": ModulePlacement(frame, desktop: true)])
        window.modules.restoreTopologies([ScreenTopology.key(for: [display]): layout])
        try #require(await waitUntil { window.modules.panels["member"] != nil })
        let chat = try #require(window.modules.panels["member"])
        let popup = try #require(chat.moduleView as? WKWebView)
        window.orderOut(nil)
        func clickTerminal() async throws {
            let clicked = try await popup.evaluateJavaScript("""
                (() => {
                  const button = document.getElementById('desktopViewTerminal');
                  if (!button?.getBoundingClientRect().width) return false;
                  button.click();
                  return true;
                })()
                """)
            try #require(clicked as? Bool == true, "拆出的聊天窗应有可见的「看终端」按钮")
        }
        func memberWindow() -> NSWindow? {
            NSApp.windows.first { win in
                guard let tab = win.contentView as? TerminalTab else { return false }
                return tab.env.fleetHome == window.env.fleetHome && tab.memberKey == "crew-a"
            }
        }
        try await clickTerminal()
        try #require(await waitUntil { memberWindow()?.isVisible == true })
        let terminal = try #require(memberWindow())
        #expect(terminal.frame.minX >= chat.frame.maxX)
        #expect(screen.contains(terminal.frame))
        #expect(!window.isVisible && !window.terminalShown)

        chat.setFrameOrigin(CGPoint(x: screen.maxX - chat.frame.width, y: chat.frame.minY))
        #expect(await waitUntil { terminal.frame.maxX <= chat.frame.minX })
        terminal.orderOut(nil)
        try await clickTerminal()
        #expect(await waitUntil { terminal.isVisible })
        #expect(memberWindow() === terminal)
        #expect(screen.contains(terminal.frame))
    }

    @Test func terminalButtonInAPopupStillReachesNative() async throws {
        let (window, root, prefs, domain) = try isolatedWindow()
        defer {
            window.teardown()
            prefs.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
        var opened: [String] = []
        window.bridge.onOpenTerminal = { key, _ in opened.append(key) }
        #expect(await waitUntil { window.bridge.pageLoaded })
        window.modules.editing = true
        let web = try #require(window.bridge.webView)
        let main = try await web.evaluateJavaScript("""
            (() => {
              Fleet.setMembers([{key:'crew-a', name:'舰员甲', backend:'tmux'}]);
              FleetClient.openMember({key:'crew-a', name:'舰员甲'});
              const button = document.getElementById('viewTerminal');
              button.click();
              return button.textContent;
            })()
            """) as? String
        #expect(main == "看终端")
        #expect(await waitUntil { opened == ["crew-a"] })
        let popup = try await web.evaluateJavaScript("""
            (() => {
              const popup = window.open('', '_blank');
              if (!popup) return 'no-popup';
              const button = document.getElementById('viewTerminal');
              popup.document.body.append(button);
              button.click();
              return popup.document.getElementById('viewTerminal') ? 'clicked' : 'missing';
            })()
            """) as? String
        #expect(popup == "clicked")
        #expect(await waitUntil { opened == ["crew-a", "crew-a"] })
    }
}
