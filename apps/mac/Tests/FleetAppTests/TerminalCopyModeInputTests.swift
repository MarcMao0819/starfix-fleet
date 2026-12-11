import AppKit
import Carbon.HIToolbox
import FleetCore
import Testing
@testable import FleetApp

@Suite("翻历史恢复窗格输入")
@MainActor
struct TerminalCopyModeInputTests {
    @Test("普通屏上滚后首键、连续输入、回车、删除和中文提交逐字节送达")
    func resumesOrdinaryPaneInputInOrder() async throws {
        _ = NSApplication.shared
        let harness = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { harness.cleanup() }
        let session = "copy-input"
        let pane = try harness.startFakeClaudeSession(name: session, initialDraft: "history-check")
        let neighbor = try harness.startFakeClaudeSession(name: "neighbor", initialDraft: "neighbor-check")
        let frame = NSRect(x: 0, y: 0, width: 680, height: 420)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: session, name: "Copy input", frame: frame)
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }
        let terminal = try #require(tab.terminalView as? TmuxTerminalView)
        let overlay = terminal.pinnedComposerOverlay
        overlay.reduceMotion = { true }
        try #require(window.makeFirstResponder(terminal))
        try await waitForPane(terminal, pane: pane, marker: "history-check")
        try await waitFor("目标窗格已重绘成当前客户端尺寸的完整输入框") {
            await Task.detached {
                guard let snapshot = TmuxBridge.captureLivePane(harness.env, key: session) else { return false }
                return PinnedComposerDetector.detect(ansiLines: snapshot.ansiLines, paneHeight: snapshot.paneHeight,
                                                      paneWidth: snapshot.paneWidth) != nil
            }.value
        }

        var expected = Data()
        func send(_ text: String, code: Int, flags: NSEvent.ModifierFlags = []) throws {
            deliver(try keyEvent(text, code: code, flags: flags, in: window), to: terminal)
        }
        func readBytes() throws -> Data { try Data(contentsOf: pane.stdinLog) }
        func expectLive(_ text: String, _ phase: String) async throws {
            expected.append(contentsOf: text.utf8)
            try await waitFor(phase) {
                guard try readBytes().count >= expected.count, !overlay.isPinnedVisible else { return false }
                return try await historyPosition(harness, session: session).first == "0"
            }
            let actual = try [UInt8](readBytes())
            try #require(actual == [UInt8](expected), Comment(rawValue: phase))
            #expect(overlay.isHidden)
            #expect(tab.pinnedComposer?.isPolling == false)
        }
        let upSign = try scrollUpSign()
        func scrollBack() async throws {
            let wheel = try scrollEvent(in: window, at: terminal, lines: upSign * 6)
            try #require(terminal.scrollMonitor()(wheel) == nil)
            try await waitFor("进入复制模式且叠层可见") {
                guard overlay.isPinnedVisible else { return false }
                return try await historyPosition(harness, session: session).first == "1"
            }
        }

        try send("z", code: kVK_ANSI_Z)
        try await expectLive("z", "普通屏直接输入")

        try await scrollBack()
        let shortcut = try keyEvent("a", code: kVK_ANSI_A, flags: .command, in: window)
        #expect(!terminal.handleKeyDown(shortcut))
        let beforeArrow = try await historyPosition(harness, session: session)
        try send("\u{f700}", code: kVK_UpArrow, flags: .function)
        try await waitFor("方向键在复制模式中移动") {
            let state = try await historyPosition(harness, session: session)
            return state.first == "1" && state != beforeArrow
        }
        let beforePage = try await historyPosition(harness, session: session)
        try send("\u{f72c}", code: kVK_PageUp, flags: .function)
        try await waitFor("PageUp 在复制模式中翻页") {
            let state = try await historyPosition(harness, session: session)
            return state.first == "1" && state != beforePage
        }
        #expect(try readBytes() == expected)
        #expect(overlay.isPinnedVisible)

        try send("a", code: kVK_ANSI_A)
        try send("b", code: kVK_ANSI_B)
        try send("c", code: kVK_ANSI_C)
        try send("\r", code: kVK_Return)
        try await expectLive("abc\r", "abc 和回车按原顺序到达")

        try await scrollBack()
        try send("x", code: kVK_ANSI_X)
        try await expectLive("x", "首键单独送达一次")

        try await scrollBack()
        let burst = "0123456789abcdefghij"
        let codes = [kVK_ANSI_0, kVK_ANSI_1, kVK_ANSI_2, kVK_ANSI_3, kVK_ANSI_4, kVK_ANSI_5,
                     kVK_ANSI_6, kVK_ANSI_7, kVK_ANSI_8, kVK_ANSI_9, kVK_ANSI_A, kVK_ANSI_B,
                     kVK_ANSI_C, kVK_ANSI_D, kVK_ANSI_E, kVK_ANSI_F, kVK_ANSI_G, kVK_ANSI_H,
                     kVK_ANSI_I, kVK_ANSI_J]
        for (character, code) in zip(burst, codes) { try send(String(character), code: code) }
        try await expectLive(burst, "连续 20 个 keyDown 无丢失、乱序或重复")

        try await scrollBack()
        try send("\u{7f}", code: kVK_Delete)
        try await expectLive("\u{7f}", "退格发送一个 DEL 字节")

        try await scrollBack()
        try send("\u{f728}", code: kVK_ForwardDelete, flags: .function)
        try await expectLive("\u{1b}[3~", "向前删除发送一个删除序列")

        try await scrollBack()
        let noRange = NSRange(location: NSNotFound, length: 0)
        terminal.setMarkedText("ni", selectedRange: NSRange(location: 2, length: 0), replacementRange: noRange)
        #expect(terminal.hasMarkedText())
        let preeditReturn = try keyEvent("\r", code: kVK_Return, in: window)
        #expect(!terminal.handleKeyDown(preeditReturn))
        #expect(try await historyPosition(harness, session: session).first == "1")
        #expect(try readBytes() == expected)
        terminal.insertText(NSAttributedString(string: "你好;"), replacementRange: terminal.markedRange())
        try await expectLive("你好;", "中文上屏只送已提交的 UTF-8 字节")
        #expect(!terminal.hasMarkedText())

        try send("z", code: kVK_ANSI_Z)
        try await expectLive("z", "回到底部后继续通过原输入路径")

        try await scrollBack()
        try send("\u{1b}", code: kVK_Escape)
        try await expectLive("", "Esc 仍可退出复制模式且不送字节")
        try send("z", code: kVK_ANSI_Z)
        try send("\r", code: kVK_Return)
        try await expectLive("z\r", "复制模式已由 Esc 退出时，字节仍与原输入路径一致")

        let wheel = try scrollEvent(in: window, at: terminal, lines: upSign * 6)
        try #require(terminal.scrollMonitor()(wheel) == nil)
        try send("x", code: kVK_ANSI_X)
        try await expectLive("x", "滚轮还在合批时首键不丢")
        #expect(try Data(contentsOf: neighbor.stdinLog).isEmpty)
    }

    @Test("备用屏滚轮继续被忽略，键盘沿原路径送入窗格")
    func alternateScreenKeepsOriginalInput() async throws {
        _ = NSApplication.shared
        let harness = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { harness.cleanup() }
        let session = "alt-copy-input"
        let pane = try harness.startAlternateScreenSession(name: session)
        let frame = NSRect(x: 0, y: 0, width: 680, height: 420)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: session, name: "Alt input", frame: frame)
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }
        let terminal = try #require(tab.terminalView as? TmuxTerminalView)
        try #require(window.makeFirstResponder(terminal))
        try await waitForPane(terminal, pane: pane, marker: "Ask anything")

        var wheelSubmitted = false
        let scroll = try #require(terminal.scrollSession)
        terminal.scrollSession = { lines in
            wheelSubmitted = true
            scroll(lines)
        }
        let wheel = try scrollEvent(in: window, at: terminal, lines: scrollUpSign() * 6)
        try #require(terminal.scrollMonitor()(wheel) == nil)
        terminal.flushWheel()
        try #require(wheelSubmitted)
        try await waitFor("已处理备用屏滚轮") {
            terminal.copyModeMayBeActive?() == false
        }
        let state = try await historyPosition(harness, session: session)
        #expect(state.first == "0")
        #expect(state.last == "1")
        #expect(!terminal.pinnedComposerOverlay.isPinnedVisible)

        var usedCopyInputPath = false
        let copyInput = try #require(terminal.sendCopyModeInput)
        terminal.sendCopyModeInput = { input, completion in
            usedCopyInputPath = true
            copyInput(input, completion)
        }
        deliver(try keyEvent("x", code: kVK_ANSI_X, in: window), to: terminal)
        try await waitFor("备用屏原路径收到输入") { try !Data(contentsOf: pane.stdinLog).isEmpty }
        let altBytes = try [UInt8](Data(contentsOf: pane.stdinLog))
        #expect(altBytes == [0x78])
        #expect(!usedCopyInputPath)
    }

    private func keyEvent(
        _ text: String, code: Int, flags: NSEvent.ModifierFlags = [], in window: NSWindow
    ) throws -> NSEvent {
        try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: flags, timestamp: 0,
            windowNumber: window.windowNumber, context: nil, characters: text,
            charactersIgnoringModifiers: text, isARepeat: false, keyCode: UInt16(code)
        ))
    }

    private func waitForPane(_ terminal: TmuxTerminalView, pane: FakeSessionFiles, marker: String) async throws {
        try await waitFor("隔离进程已接入并在终端绘出 \(marker)") {
            FileManager.default.fileExists(atPath: pane.readyFile.path) &&
                terminal.visibleRowsText(0..<terminal.terminalDimensions.rows).contains { $0.contains(marker) }
        }
        let initial = try [UInt8](Data(contentsOf: pane.stdinLog))
        try #require(initial.isEmpty)
    }

    private func deliver(_ event: NSEvent, to terminal: TmuxTerminalView) {
        // Exercise the local monitor's decision and responder delivery without making the window key.
        if !terminal.handleKeyDown(event) { terminal.keyDown(with: event) }
    }

    private func historyPosition(_ harness: IsolatedTmuxHarness, session: String) async throws -> [Substring] {
        let (status, output) = try await Task.detached {
            try harness.runTmux(["display-message", "-p", "-t", "=\(session):",
                                 "#{pane_in_mode}|#{scroll_position}|#{copy_cursor_y}|#{alternate_on}"])
        }.value
        try #require(status == 0)
        return output.trimmingCharacters(in: .newlines).split(separator: "|", omittingEmptySubsequences: false)
    }

    private func waitFor(_ phase: String, condition: @MainActor () async throws -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(4)
        while try await !condition() {
            try #require(clock.now < deadline, Comment(rawValue: phase))
            try await Task.sleep(for: .milliseconds(25))
        }
    }
}
