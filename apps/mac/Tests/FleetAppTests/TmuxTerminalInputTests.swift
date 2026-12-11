import AppKit
import FleetCore
import Testing
@testable import SwiftTerm
@testable import FleetApp

@Suite @MainActor
struct TmuxTerminalInputTests {
    private let frame = NSRect(x: 0, y: 0, width: 480, height: 320)
    private let noRange = NSRange(location: NSNotFound, length: 0)

    @Test func composingAndCommittingWritesOnlyTheChosenText() async throws {
        _ = NSApplication.shared
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let received = directory.appendingPathComponent("received")
        // Create the file after configuring the PTY, so its existence signals readiness.
        terminal.startProcess(executable: "/bin/sh", args: ["-c", "stty raw -echo && exec /bin/cat > received"],
                              currentDirectory: directory.path)
        defer {
            terminal.terminate()
            try? FileManager.default.removeItem(at: directory)
        }
        let clock = ContinuousClock()
        let startupDeadline = clock.now + .seconds(5)
        while !FileManager.default.fileExists(atPath: received.path), clock.now < startupDeadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        try #require(FileManager.default.fileExists(atPath: received.path))
        for preedit in ["n", "ni", "ni'hao"] {
            let selection = NSRange(location: preedit.utf16.count, length: 0)
            terminal.setMarkedText(NSAttributedString(string: preedit), selectedRange: selection, replacementRange: noRange)
            #expect(terminal.hasMarkedText())
            #expect(terminal.markedRange() == NSRange(location: 0, length: preedit.utf16.count))
            #expect(terminal.selectedRange() == selection)
        }
        #expect(try Data(contentsOf: received).isEmpty)
        terminal.insertText(NSAttributedString(string: "你好"), replacementRange: terminal.markedRange())
        #expect(!terminal.hasMarkedText())
        terminal.unmarkText()
        terminal.setMarkedText("取消", selectedRange: NSRange(location: 0, length: 2), replacementRange: noRange)
        terminal.unmarkText()
        terminal.insertText("，世界", replacementRange: noRange)
        let expected = Data("你好，世界".utf8)
        let deliveryDeadline = clock.now + .seconds(5)
        while try Data(contentsOf: received).count < expected.count, clock.now < deliveryDeadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(try Data(contentsOf: received) == expected)
    }

    @Test func composingTextTracksACursorMoveBetweenKeystrokes() throws {
        _ = NSApplication.shared
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        window.contentView = terminal
        defer { window.contentView = nil }
        terminal.feed(text: "\u{1b}[2;3H")
        terminal.frameTick() // Offscreen windows have no display-link ticks.
        let initialCaret = terminal.caretFrame
        let selection = NSRange(location: 2, length: 1)
        terminal.setMarkedText("ni'hao", selectedRange: selection, replacementRange: noRange)
        let overlay = try #require(terminal.subviews.compactMap { $0 as? NSTextView }.first)
        terminal.feed(text: "\u{1b}[4;10H")
        terminal.frameTick()
        #expect(terminal.caretFrame.origin != initialCaret.origin)
        #expect(overlay.frame.maxY == terminal.caretFrame.maxY)
        #expect(overlay.textContainer?.exclusionPaths.first?.bounds.width == terminal.caretFrame.minX)
        #expect(terminal.selectedRange() == selection)
        let anchor = terminal.firstRect(forCharacterRange: terminal.markedRange(), actualRange: nil)
        #expect(anchor == window.convertToScreen(terminal.convert(terminal.caretFrame, to: nil)))
    }

    @Test func legacyNewlineOnlyHandlesShiftReturnInTheFocusedAgent() throws {
        _ = NSApplication.shared
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: true)
        window.contentView = terminal
        defer { window.contentView = nil }
        try #require(window.makeFirstResponder(terminal))
        func key(_ code: UInt16, _ flags: NSEvent.ModifierFlags) throws -> NSEvent {
            try #require(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: flags,
                                          timestamp: 0, windowNumber: window.windowNumber, context: nil,
                                          characters: "\r", charactersIgnoringModifiers: "\r", isARepeat: false, keyCode: code))
        }
        let shiftReturn = try key(36, .shift)
        #expect(terminal.handleAgentNewline(shiftReturn))
        #expect(try terminal.handleAgentNewline(key(76, [.shift, .numericPad])))
        #expect(try !terminal.handleAgentNewline(key(36, [])))
        #expect(try !terminal.handleAgentNewline(key(36, [.command, .shift])))
        #expect(try !terminal.handleAgentNewline(key(49, .shift)))
        terminal.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0), replacementRange: noRange)
        #expect(!terminal.handleAgentNewline(shiftReturn))
        terminal.unmarkText()
        window.makeFirstResponder(nil)
        #expect(!terminal.handleAgentNewline(shiftReturn))
        window.makeFirstResponder(terminal)
        terminal.feed(text: "\u{1b}[>1u")
        try #require(!terminal.keyboardEnhancementFlags.isEmpty)
        #expect(!terminal.handleAgentNewline(shiftReturn))
        let shell = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        window.contentView = shell
        try #require(window.makeFirstResponder(shell))
        #expect(!shell.handleAgentNewline(shiftReturn))
    }

    @Test func terminalUsesMatchedCJKFallbackForTightChineseSpacing() throws {
        _ = NSApplication.shared
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        #expect(terminal.font.fontName == TmuxTerminalView.defaultTerminalFont.fontName)
        #expect(terminal.lineSpacing == TmuxTerminalView.defaultLineSpacing)
        let provider = try #require(terminal.glyphFallbackProvider as? CJKGlyphFallbackProvider)

        // Wide Hanzi/Kana/Hangul use explicit 2-cell fallback; ASCII & CJK punctuation stay on baseline fallback.
        for ch in ["测", "试", "忙", "一", "下", "あ", "한"] {
            let scalar = try #require(ch.unicodeScalars.first)
            let policy = try #require(provider.placementPolicy(for: scalar))
            #expect(policy.placement == .explicitWidth)
        }
        for ch in ["Q", "1", "：", "，", "。", "「", "」"] {
            let scalar = try #require(ch.unicodeScalars.first)
            #expect(provider.placementPolicy(for: scalar) == nil)
        }

        // Memoized fallback font scales smoothly to fill the 2-cell slot (gap < 3pt vs ~4.9pt before).
        let fallbackA = try #require(provider.fallbackFont(forPointSize: terminal.font.pointSize))
        let fallbackB = try #require(provider.fallbackFont(forPointSize: terminal.font.pointSize))
        #expect(fallbackA === fallbackB)
        #expect(CTFontGetSize(fallbackA) > terminal.font.pointSize)

        var uni: [UniChar] = [0x6D4B] // 测
        var glyph: [CGGlyph] = [0]
        try #require(CTFontGetGlyphsForCharacters(fallbackA, &uni, &glyph, 1))
        let ink = CTFontGetBoundingRectsForGlyphs(fallbackA, .horizontal, &glyph, nil, 1)
        let slotWidth = terminal.cellDimension.width * 2
        let gap = slotWidth - ink.width
        #expect(gap > 0.5 && gap < 3.0)
    }

    @Test func agentNewlineCoversWrapperVendorsAndLiveVendorOverrides() {
        #expect(TerminalTab.usesAgentNewline(for: Member(key: "a", name: "A", vendor: "Claude")))
        #expect(TerminalTab.usesAgentNewline(for: Member(key: "b", name: "B", vendor: "codex")))
        #expect(TerminalTab.usesAgentNewline(for: Member(key: "c", name: "C", vendor: "Glm")))
        #expect(TerminalTab.usesAgentNewline(for: Member(key: "d", name: "D", vendor: "Minimax")))
        #expect(!TerminalTab.usesAgentNewline(for: Member(key: "e", name: "E", vendor: "opencode")))
        #expect(TerminalTab.usesAgentNewline(
            for: Member(key: "e", name: "E", vendor: "opencode"),
            liveVendor: "claude"
        ))
        #expect(!TerminalTab.usesAgentNewline(
            for: Member(key: "a", name: "A", vendor: "Claude"),
            liveVendor: "opencode"
        ))
    }

    @Test func companionGeometryHookDoesNotClobberModulePanelGeometryChanged() {
        _ = NSApplication.shared
        let panel = ModulePanel(view: NSView(frame: frame))
        var primaryCalls = 0
        var companionCalls = 0
        panel.geometryChanged = { _ in primaryCalls += 1 }
        panel.companionGeometryChanged = { _ in companionCalls += 1 }
        panel.setFrame(NSRect(x: 40, y: 50, width: 360, height: 260), display: false)
        #expect(primaryCalls == 1)
        #expect(companionCalls == 1)
    }

    @Test func companionTerminalReplacesPreviousOwnedWindowAndClearsHookOnClose() throws {
        _ = NSApplication.shared
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("n11-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {
          "a":{"name":"成员甲","role":"crew","vendor":"Claude","backend":"tmux","session":"sa"},
          "b":{"name":"成员乙","role":"crew","vendor":"Codex","backend":"tmux","session":"sb"}
        }
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let env = FleetEnv(
            fleetHome: dir,
            scriptsDir: dir,
            askInbox: dir.appendingPathComponent("ask.jsonl"),
            ownerChat: dir.appendingPathComponent("chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil
        )
        let suite = "n11-suite-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let client = ClientWindow(env: env, moduleDefaults: defaults)
        defer { client.teardown() }

        let memberPanel = ModulePanel(view: NSView(frame: frame))
        client.modules.install(memberPanel, id: "member", frame: NSRect(x: 100, y: 120, width: 420, height: 500), name: "成员对话")

        client.presentTerminalWindow("a", besideChat: true)
        #expect(memberPanel.companionGeometryChanged != nil)

        client.syncChatTerminalSelection("b")
        #expect(memberPanel.companionGeometryChanged != nil)

        client.syncChatTerminalSelection("")
        #expect(memberPanel.companionGeometryChanged == nil)
    }
}
