import AppKit
import Foundation
import Testing
@testable import FleetApp
@testable import FleetCore
@testable import SwiftTerm

@Suite("翻历史钉住输入框叠层", .serialized)
@MainActor
struct PinnedComposerAppTests {
    // MARK: - 视图与控制器单元测试

    @Test("叠层 hitTest 恒为 nil，不抢焦点、不吃滚轮也不吃键盘")
    func overlayIsNonInteractiveAndPassesThroughEvents() throws {
        _ = NSApplication.shared
        let frame = NSRect(x: 0, y: 0, width: 640, height: 400)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        window.contentView = terminal
        defer { window.contentView = nil }

        #expect(window.makeFirstResponder(terminal))
        let region = try #require(sampleClaudeRegion())
        terminal.pinnedComposerOverlay.reduceMotion = { true }
        terminal.showPinnedComposer(region, bottomStatusRows: 0)

        let overlay = terminal.pinnedComposerOverlay
        #expect(overlay.isPinnedVisible)
        #expect(!overlay.isHidden)
        #expect(!overlay.acceptsFirstResponder)
        #expect(window.firstResponder === terminal)
        func descendants(of view: NSView) -> [NSView] {
            view.subviews.flatMap { [$0] + descendants(of: $0) }
        }
        #expect(descendants(of: overlay).allSatisfy { !$0.acceptsFirstResponder })

        // 叠层自身和父视图在叠层区域内的 hitTest 都落到下层终端。
        let overlayPoint = NSPoint(x: overlay.bounds.midX, y: overlay.bounds.midY)
        #expect(overlay.hitTest(overlayPoint) == nil)
        let hostPoint = NSPoint(x: overlay.frame.midX, y: overlay.frame.midY)
        #expect(terminal.hitTest(hostPoint) === terminal)

        // 落在叠层区域上的滚轮仍由下层终端接收并触发翻页。
        var scrolledLines: [Int] = []
        terminal.scrollSession = { scrolledLines.append($0) }
        let event = try scrollEvent(in: window, at: terminal, localPoint: hostPoint, lines: 3)
        #expect(terminal.scrollMonitor()(event) == nil)
        #expect(window.firstResponder === terminal)
    }

    @Test("叠层的 SwiftTerm 留在不可聚焦的离屏窗口，随叠层销毁")
    func offscreenRendererCannotTakeFocusAndIsReleased() throws {
        _ = NSApplication.shared
        weak var offscreenWindow: NSWindow?
        try autoreleasepool {
            let frame = NSRect(x: 0, y: 0, width: 640, height: 400)
            let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
            let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
            window.contentView = terminal
            defer { window.contentView = nil }

            let overlay = terminal.pinnedComposerOverlay
            overlay.reduceMotion = { true }
            terminal.showPinnedComposer(try #require(sampleClaudeRegion()), bottomStatusRows: 0)
            try #require(overlay.isPinnedVisible)
            let offscreen = try #require(overlay.offscreenWindow)
            offscreenWindow = offscreen
            #expect(offscreen !== window)
            #expect(offscreen.contentView is TerminalView)
            #expect(!offscreen.canBecomeKey)
            #expect(!offscreen.isVisible)
            #expect(!offscreen.isKeyWindow)
        }
        #expect(offscreenWindow == nil)
    }

    @Test("减少动态效果时直接到位，正常淡入淡出不超过 150ms")
    func reduceMotionSnapsImmediatelyAndFadeStaysWithinLimit() throws {
        _ = NSApplication.shared
        #expect(PinnedComposerOverlay.fadeDuration <= 0.15)
        #expect(PinnedComposerController.defaultPollInterval >= 0.5)

        let frame = NSRect(x: 0, y: 0, width: 640, height: 400)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        window.contentView = terminal
        defer { window.contentView = nil }

        let overlay = terminal.pinnedComposerOverlay
        let region = try #require(sampleClaudeRegion())

        // 减少动态效果：0ms 直接到位。
        overlay.reduceMotion = { true }
        terminal.showPinnedComposer(region, bottomStatusRows: 1)
        #expect(overlay.isPinnedVisible)
        #expect(!overlay.isHidden)
        #expect(overlay.alphaValue == 1)
        #expect(overlay.lastTransitionDuration == 0)

        terminal.hidePinnedComposer()
        #expect(!overlay.isPinnedVisible)
        #expect(overlay.isHidden)
        #expect(overlay.alphaValue == 0)
        #expect(overlay.lastTransitionDuration == 0)

        // 开启淡入淡出：时长 <= 150ms。
        overlay.reduceMotion = { false }
        terminal.showPinnedComposer(region, bottomStatusRows: 0)
        #expect(overlay.isPinnedVisible)
        #expect(!overlay.isHidden)
        #expect(overlay.lastTransitionDuration == PinnedComposerOverlay.fadeDuration)
        #expect(overlay.lastTransitionDuration <= 0.15)
        terminal.hidePinnedComposer()
        #expect(!overlay.isPinnedVisible)
        #expect(overlay.lastTransitionDuration <= 0.15)
    }

    // MARK: - 隔离 tmux 真会话端到端测试

    @Test("隔离 tmux 真会话：向叠层派 keyDown，窗格收到 0 字节")
    func overlayKeyDownDoesNotWriteToPane() async throws {
        let tmux = try #require(installedTmux())
        _ = NSApplication.shared
        let harness = try IsolatedTmuxHarness(tmux: tmux)
        defer { harness.cleanup() }
        let claude = try harness.startFakeClaudeSession(name: "claude", initialDraft: "draft-alpha-1999")

        let frame = NSRect(x: 0, y: 0, width: 680, height: 420)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: "claude", name: "Claude", frame: frame)
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }

        let term = try #require(tab.terminalView as? TmuxTerminalView)
        try await harness.waitForClientAndReady(session: "claude", readyFile: claude.readyFile)
        // 在普通屏直接显示叠层，确保 tmux 不会因复制模式吞掉可能漏出的方向键。
        try #require(!harness.paneMode(session: "claude").inMode)
        let region = try #require(sampleClaudeRegion())
        let overlay = term.pinnedComposerOverlay
        overlay.reduceMotion = { true }
        term.showPinnedComposer(region, bottomStatusRows: 0)
        try #require(overlay.isPinnedVisible)

        let upArrow = "\u{f700}"
        let event = try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0,
            windowNumber: window.windowNumber, context: nil, characters: upArrow,
            charactersIgnoringModifiers: upArrow, isARepeat: false, keyCode: 126
        ))
        overlay.keyDown(with: event)

        try await Task.sleep(for: .milliseconds(150))
        let receivedBytes = try Data(contentsOf: claude.stdinLog)
        #expect(receivedBytes.isEmpty, "子进程收到多余字节: \(hex(receivedBytes))")
    }

    @Test("隔离 tmux 真会话：Claude 上滚钉底、活屏更新同步、退复制模式消失、0 字节按键、邻居全局不变")
    func liveTmuxClaudeComposerPinnedUpdatedAndDismissed() async throws {
        guard let tmux = installedTmux() else { return }
        _ = NSApplication.shared

        let harness = try IsolatedTmuxHarness(tmux: tmux)
        defer { harness.cleanup() }

        // 邻居会话：用于验证绝不被触碰。
        try harness.startNeighborSession(name: "neighbor")

        // Claude 样式假程序（普通屏：60 行历史 + 底部 ╭─╮│…│╰─╯ 输入框 + 底栏，记录 stdin 所有字节）。
        let claude = try harness.startFakeClaudeSession(name: "claude", initialDraft: "draft-alpha-1999")
        let beforeGlobal = try harness.globalSnapshot(target: "claude", neighbor: "neighbor")

        // 挂真 pty 客户端（TerminalTab + TmuxTerminalView）到离屏窗口。
        let frame = NSRect(x: 0, y: 0, width: 680, height: 420)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: "claude", name: "Claude", frame: frame)
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }

        let term = try #require(tab.terminalView as? TmuxTerminalView)
        term.pinnedComposerOverlay.reduceMotion = { true }
        try await harness.waitForClientAndReady(session: "claude", readyFile: claude.readyFile)
        // 等客户端挂上后的 SIGWINCH 重绘完成，确保活屏里已经画出完整方框。
        try await waitUntil(timeout: .seconds(4)) {
            let live = harness.capturePlainLive(session: "claude")
            return live.contains { $0.contains("draft-alpha-1999") } && live.contains { $0.contains("╭") }
        }

        let upSign = try scrollUpSign()

        // 1. 经进程内 NSApp.sendEvent 往上滚：进入复制模式，叠层出现，文字与 capture-pane 逐行原样相等。
        try await dispatchWheel(to: term, in: window, lines: upSign * 6)
        try await waitUntil(timeout: .seconds(4)) {
            harness.paneMode(session: "claude").inMode && term.pinnedComposerOverlay.isPinnedVisible
        }
        let modeAfterUp = harness.paneMode(session: "claude")
        #expect(modeAfterUp.inMode)
        #expect(modeAfterUp.scrollPosition > 0)
        #expect(term.pinnedComposerOverlay.isPinnedVisible)
        #expect(!term.pinnedComposerOverlay.isHidden)
        #expect(tab.pinnedComposer?.isPolling == true)

        let liveLinesV1 = harness.capturePlainLive(session: "claude")
        let regionV1 = try #require(term.pinnedComposerOverlay.currentRegion)
        let expectedV1 = Array(liveLinesV1.suffix(regionV1.rowCount)).map(trimTrailingSpaces)
        let renderedV1 = term.pinnedComposerOverlay.renderedPlainLines()
        #expect(renderedV1 == expectedV1)
        #expect(renderedV1.contains { $0.contains("draft-alpha-1999") })

        // 2. 活屏底部变了（假程序改输入框里的字），叠层在 <= 1 秒内跟着变。
        try "draft-beta-updated".write(to: claude.draftFile, atomically: true, encoding: .utf8)
        let updateStart = ContinuousClock().now
        try harness.signalProcess(pidFile: claude.pidFile, signal: SIGUSR1)
        try await waitUntil(timeout: .seconds(1)) {
            term.pinnedComposerOverlay.renderedPlainLines().contains { $0.contains("draft-beta-updated") }
        }
        let elapsed = ContinuousClock().now - updateStart
        #expect(elapsed <= .seconds(1))

        let liveLinesV2 = harness.capturePlainLive(session: "claude")
        let regionV2 = try #require(term.pinnedComposerOverlay.currentRegion)
        let expectedV2 = Array(liveLinesV2.suffix(regionV2.rowCount)).map(trimTrailingSpaces)
        #expect(term.pinnedComposerOverlay.renderedPlainLines() == expectedV2)

        // 3. 在 tmux 里发 send-keys -X cancel 退出复制模式：叠层自动消失、定时器停止。
        _ = try harness.runTmux(["send-keys", "-t", "=claude:", "-X", "cancel"])
        try await waitUntil(timeout: .seconds(2)) {
            !harness.paneMode(session: "claude").inMode
                && !term.pinnedComposerOverlay.isPinnedVisible
                && tab.pinnedComposer?.isPolling == false
        }
        #expect(!term.pinnedComposerOverlay.isPinnedVisible)
        #expect(term.pinnedComposerOverlay.isHidden)
        #expect(tab.pinnedComposer?.isPolling == false)

        // 4. 再上滚出现叠层，然后往下滚到底（-e 自动退复制模式）：叠层消失、定时器停止。
        try await dispatchWheel(to: term, in: window, lines: upSign * 6)
        try await waitUntil(timeout: .seconds(4)) {
            harness.paneMode(session: "claude").inMode && term.pinnedComposerOverlay.isPinnedVisible
        }
        for _ in 0..<4 {
            try await dispatchWheel(to: term, in: window, lines: -upSign * 40)
            if !harness.paneMode(session: "claude").inMode { break }
        }
        try await waitUntil(timeout: .seconds(3)) {
            !harness.paneMode(session: "claude").inMode
                && !term.pinnedComposerOverlay.isPinnedVisible
                && tab.pinnedComposer?.isPolling == false
        }
        #expect(!harness.paneMode(session: "claude").inMode)
        #expect(!term.pinnedComposerOverlay.isPinnedVisible)
        #expect(tab.pinnedComposer?.isPolling == false)

        // 5. 0 按键：检查标准输入记录，子进程收到的字节里 0 方向键、0 多余字节。
        try await Task.sleep(for: .milliseconds(150))
        let receivedBytes = (try? Data(contentsOf: claude.stdinLog)) ?? Data()
        #expect(arrowKeys(in: receivedBytes).isEmpty, "收到方向键 \(arrowKeys(in: receivedBytes))")
        #expect(receivedBytes.isEmpty, "子进程收到多余字节: \(hex(receivedBytes))")

        // 6. 邻居会话和全局选项前后逐字不变。
        #expect(!harness.paneMode(session: "neighbor").inMode)
        let afterGlobal = try harness.globalSnapshot(target: "claude", neighbor: "neighbor")
        #expect(afterGlobal == beforeGlobal)
    }

    @Test("隔离 tmux 真会话：纯输出无输入框不出叠层，备用屏不进复制模式、0 字节按键")
    func liveTmuxPlainOutputAndAlternateScreen() async throws {
        guard let tmux = installedTmux() else { return }
        _ = NSApplication.shared

        let harness = try IsolatedTmuxHarness(tmux: tmux)
        defer { harness.cleanup() }

        let plain = try harness.startPlainOutputSession(name: "plain")
        let alt = try harness.startAlternateScreenSession(name: "alt")
        let upSign = try scrollUpSign()

        // A. 纯输出（无输入框）：正常进复制模式，但不出叠层，行为同 1060。
        let frame = NSRect(x: 0, y: 0, width: 640, height: 400)
        let plainWindow = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let plainTab = TerminalTab(env: harness.env, key: "plain", name: "Plain", frame: frame)
        plainWindow.contentView = plainTab
        defer {
            plainTab.closeTab()
            plainWindow.contentView = nil
        }
        let plainTerm = try #require(plainTab.terminalView as? TmuxTerminalView)
        plainTerm.pinnedComposerOverlay.reduceMotion = { true }
        try await harness.waitForClientAndReady(session: "plain", readyFile: plain.readyFile)

        try await dispatchWheel(to: plainTerm, in: plainWindow, lines: upSign * 6)
        try await waitUntil(timeout: .seconds(4)) {
            harness.paneMode(session: "plain").inMode
        }
        try await Task.sleep(for: .milliseconds(250))
        #expect(harness.paneMode(session: "plain").scrollPosition > 0)
        #expect(!plainTerm.pinnedComposerOverlay.isPinnedVisible)
        #expect(plainTerm.pinnedComposerOverlay.isHidden)
        #expect(plainTab.pinnedComposer?.isPolling == false)

        // 下滚到底退回活屏。
        for _ in 0..<4 {
            try await dispatchWheel(to: plainTerm, in: plainWindow, lines: -upSign * 40)
            if !harness.paneMode(session: "plain").inMode { break }
        }
        try await waitUntil(timeout: .seconds(3)) {
            !harness.paneMode(session: "plain").inMode
        }
        let plainBytes = (try? Data(contentsOf: plain.stdinLog)) ?? Data()
        #expect(plainBytes.isEmpty, "纯输出子进程收到多余字节: \(hex(plainBytes))")

        // B. 备用屏（如 Codex）：触控板手势 + 鼠标滚轮均不进复制模式、不出叠层、0 按键。
        let altWindow = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let altTab = TerminalTab(env: harness.env, key: "alt", name: "Alt", frame: frame)
        altWindow.contentView = altTab
        defer {
            altTab.closeTab()
            altWindow.contentView = nil
        }
        let altTerm = try #require(altTab.terminalView as? TmuxTerminalView)
        altTerm.pinnedComposerOverlay.reduceMotion = { true }
        try await harness.waitForClientAndReady(session: "alt", readyFile: alt.readyFile)
        try await waitUntil(timeout: .seconds(4)) {
            harness.paneMode(session: "alt").alternateOn
        }

        try await dispatchTrackpadAndWheel(to: altTerm, in: altWindow, upSign: upSign)
        try await Task.sleep(for: .milliseconds(250))
        let altMode = harness.paneMode(session: "alt")
        #expect(altMode.alternateOn)
        #expect(!altMode.inMode)
        #expect(!altTerm.pinnedComposerOverlay.isPinnedVisible)
        #expect(altTab.pinnedComposer?.isPolling == false)

        let altBytes = (try? Data(contentsOf: alt.stdinLog)) ?? Data()
        #expect(arrowKeys(in: altBytes).isEmpty, "备用屏漏出方向键: \(arrowKeys(in: altBytes))")
        #expect(altBytes.isEmpty, "备用屏子进程收到多余字节: \(hex(altBytes))")
    }

    // MARK: - 辅助

    private func sampleClaudeRegion() -> PinnedComposerRegion? {
        var lines = (1...20).map { "Conversation row \($0)" }
        let top = "╭" + String(repeating: "─", count: 74) + "╮"
        let body = "│ ❯ draft text" + String(repeating: " ", count: 61) + "│"
        let bottom = "╰" + String(repeating: "─", count: 74) + "╯"
        let footer = "  ? for shortcuts"
        lines.append(contentsOf: [top, body, bottom, footer])
        return PinnedComposerDetector.detect(ansiLines: lines, paneHeight: 24, paneWidth: 76)
    }

    private func dispatchWheel(to view: NSView, in window: NSWindow, lines: Int32) async throws {
        let event = try scrollEvent(in: window, at: view, lines: lines)
        NSApp.sendEvent(event)
        try await Task.sleep(for: .milliseconds(90))
    }

    private func dispatchTrackpadAndWheel(to view: NSView, in window: NSWindow, upSign: Int32) async throws {
        let steps: [(Int64, Int64)] = [
            (1, 0), (2, 0), (2, 0), (4, 0),
            (0, 1), (0, 2), (0, 3),
        ]
        for (phase, momentum) in steps {
            let ev = try scrollEvent(in: window, at: view, pixels: upSign * 30, phase: phase, momentum: momentum)
            NSApp.sendEvent(ev)
        }
        NSApp.sendEvent(try scrollEvent(in: window, at: view, lines: upSign * 4))
        NSApp.sendEvent(try scrollEvent(in: window, at: view, lines: -upSign * 4))
        try await Task.sleep(for: .milliseconds(120))
    }

    private func waitUntil(timeout: Duration, condition: @MainActor () -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        while !condition(), clock.now < deadline {
            try await Task.sleep(for: .milliseconds(25))
        }
        #expect(condition())
    }

    private func arrowKeys(in data: Data) -> [String] {
        let patterns: [(String, [UInt8])] = [
            ("ESC O A", [0x1b, 0x4f, 0x41]),
            ("ESC O B", [0x1b, 0x4f, 0x42]),
            ("ESC [ A", [0x1b, 0x5b, 0x41]),
            ("ESC [ B", [0x1b, 0x5b, 0x42]),
        ]
        return patterns.compactMap { name, bytes in
            data.range(of: Data(bytes)) == nil ? nil : name
        }
    }

    private func hex(_ data: Data) -> String {
        data.prefix(48).map { String(format: "%02x", $0) }.joined(separator: " ")
    }

    private func trimTrailingSpaces(_ line: String) -> String {
        var result = line
        while result.last == " " { result.removeLast() }
        return result
    }
}

// MARK: - 隔离 tmux 夹具

@MainActor
func scrollUpSign() throws -> Int32 {
    let cg = try #require(CGEvent(
        scrollWheelEvent2Source: nil,
        units: .line,
        wheelCount: 1,
        wheel1: 1,
        wheel2: 0,
        wheel3: 0
    ))
    let event = try #require(NSEvent(cgEvent: cg))
    return event.scrollingDeltaY > 0 ? 1 : -1
}

@MainActor
func scrollEvent(
    in window: NSWindow,
    at view: NSView,
    localPoint: NSPoint? = nil,
    pixels: Int32? = nil,
    lines: Int32 = 1,
    phase: Int64 = 0,
    momentum: Int64 = 0,
    timestamp: TimeInterval? = nil
) throws -> NSEvent {
    let point = localPoint ?? NSPoint(x: view.bounds.midX, y: view.bounds.midY)
    let inWindow = view.convert(point, to: nil)
    let cocoa = window.convertToScreen(NSRect(origin: inWindow, size: .zero)).origin
    let screen = try #require(NSScreen.screens.first)
    let cg = try #require(CGEvent(
        scrollWheelEvent2Source: nil,
        units: pixels == nil ? .line : .pixel,
        wheelCount: 1,
        wheel1: pixels ?? lines,
        wheel2: 0,
        wheel3: 0
    ))
    if let timestamp { cg.timestamp = UInt64(timestamp * 1_000_000_000) }
    if pixels != nil {
        cg.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
        cg.setIntegerValueField(.scrollWheelEventScrollPhase, value: phase)
        cg.setIntegerValueField(.scrollWheelEventMomentumPhase, value: momentum)
    }
    cg.location = CGPoint(x: cocoa.x, y: screen.frame.maxY - cocoa.y)
    let raw = try #require(NSEvent(cgEvent: cg))
    let retargeted = raw.perform(NSSelectorFromString("_eventRelativeToWindow:"), with: window)
    return try #require(retargeted?.takeUnretainedValue() as? NSEvent)
}

private struct GlobalTmuxSnapshot: Equatable {
    let globalMouse: String
    let neighborMouse: String
    let targetMouse: String
    let rootKeys: String
    let copyCommand: String
}

struct FakeSessionFiles {
    let pidFile: URL
    let readyFile: URL
    let draftFile: URL
    let stdinLog: URL
}

final class IsolatedTmuxHarness: Sendable {
    let tmux: String
    let dir: URL
    let socketPath: String
    let env: FleetEnv

    init(tmux: String) throws {
        self.tmux = tmux
        self.dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("pin-e2e-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        self.socketPath = dir.appendingPathComponent("iso.sock").path

        let scriptsDir = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("scripts")
        self.env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": scriptsDir.path,
            "FLEET_TMUX": tmux,
            "FLEET_TMUX_SOCKET": socketPath,
        ])
    }

    func cleanup() {
        _ = try? runTmux(["kill-server"])
        try? FileManager.default.removeItem(at: dir)
    }

    @discardableResult
    func runTmux(_ args: [String]) throws -> (Int32, String) {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: tmux)
        proc.arguments = ["-S", socketPath] + args
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "TMUX")
        environment.removeValue(forKey: "TMUX_PANE")
        environment.removeValue(forKey: "FLEET_TABLE")
        environment.removeValue(forKey: "FLEET_PREFERENCES_SUITE")
        environment["FLEET_HOME"] = dir.path
        proc.environment = environment
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        proc.waitUntilExit()
        return (proc.terminationStatus, text)
    }

    func startNeighborSession(name: String) throws {
        let (rc, _) = try runTmux(["new-session", "-d", "-s", name, "-x", "80", "-y", "24", "/bin/sh", "-c", "sleep 60"])
        try #require(rc == 0)
    }

    func startFakeClaudeSession(name: String, initialDraft: String) throws -> FakeSessionFiles {
        let files = makeFiles(prefix: name)
        try initialDraft.write(to: files.draftFile, atomically: true, encoding: .utf8)
        let script = dir.appendingPathComponent("\(name)-claude.py")
        try ("#!/usr/bin/python3\n" + Self.fakeClaudeScript).write(to: script, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: script.path)
        // 假程序入口用软链指向可执行脚本，绝不使用硬链。
        let entry = dir.appendingPathComponent("fake-\(name)")
        try FileManager.default.createSymbolicLink(atPath: entry.path, withDestinationPath: script.path)
        let (rc, _) = try runTmux([
            "new-session", "-d", "-s", name, "-x", "80", "-y", "24",
            entry.path,
            files.pidFile.path, files.readyFile.path, files.draftFile.path, files.stdinLog.path,
        ])
        try #require(rc == 0)
        return files
    }

    func startPlainOutputSession(name: String) throws -> FakeSessionFiles {
        let files = makeFiles(prefix: name)
        let script = dir.appendingPathComponent("\(name)-plain.py")
        try Self.fakePlainScript.write(to: script, atomically: true, encoding: .utf8)
        let (rc, _) = try runTmux([
            "new-session", "-d", "-s", name, "-x", "80", "-y", "24",
            "/usr/bin/python3", script.path,
            files.pidFile.path, files.readyFile.path, files.stdinLog.path,
        ])
        try #require(rc == 0)
        return files
    }

    func startAlternateScreenSession(name: String) throws -> FakeSessionFiles {
        let files = makeFiles(prefix: name)
        let script = dir.appendingPathComponent("\(name)-alt.py")
        try Self.fakeAltScript.write(to: script, atomically: true, encoding: .utf8)
        let (rc, _) = try runTmux([
            "new-session", "-d", "-s", name, "-x", "80", "-y", "24",
            "/usr/bin/python3", script.path,
            files.pidFile.path, files.readyFile.path, files.stdinLog.path,
        ])
        try #require(rc == 0)
        return files
    }

    func waitForClientAndReady(session: String, readyFile: URL) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(5)
        while clock.now < deadline {
            let ready = FileManager.default.fileExists(atPath: readyFile.path)
            let clients = (try? runTmux(["list-clients", "-t", "=\(session)"]).1) ?? ""
            if ready && !clients.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                try await Task.sleep(for: .milliseconds(120))
                return
            }
            try await Task.sleep(for: .milliseconds(30))
        }
        Issue.record("等待会话 \(session) 就绪并挂载客户端超时")
    }

    func signalProcess(pidFile: URL, signal: Int32) throws {
        let text = try String(contentsOf: pidFile, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        let pid = try #require(Int32(text))
        #expect(kill(pid, signal) == 0)
    }

    func paneMode(session: String) -> (inMode: Bool, alternateOn: Bool, scrollPosition: Int) {
        guard let (rc, out) = try? runTmux([
            "display-message", "-p", "-t", "=\(session):", "#{pane_in_mode}|#{alternate_on}|#{scroll_position}",
        ]), rc == 0 else {
            return (false, false, 0)
        }
        let parts = out.trimmingCharacters(in: .whitespacesAndNewlines)
            .split(separator: "|", omittingEmptySubsequences: false)
            .map(String.init)
        guard parts.count >= 3 else { return (false, false, 0) }
        return ((Int(parts[0]) ?? 0) > 0, parts[1] == "1", Int(parts[2]) ?? 0)
    }

    func capturePlainLive(session: String) -> [String] {
        guard let (rc, out) = try? runTmux(["capture-pane", "-p", "-t", "=\(session):", "-S", "0", "-E", "-"]),
              rc == 0 else {
            return []
        }
        var body = out
        if body.hasSuffix("\n") { body.removeLast() }
        return body.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
    }

    fileprivate func globalSnapshot(target: String, neighbor: String) throws -> GlobalTmuxSnapshot {
        GlobalTmuxSnapshot(
            globalMouse: try runTmux(["show-options", "-g", "mouse"]).1,
            neighborMouse: try runTmux(["show-options", "-t", "=\(neighbor):", "mouse"]).1,
            targetMouse: try runTmux(["show-options", "-t", "=\(target):", "mouse"]).1,
            rootKeys: try runTmux(["list-keys", "-T", "root"]).1,
            copyCommand: try runTmux(["show-options", "-s", "copy-command"]).1
        )
    }

    private func makeFiles(prefix: String) -> FakeSessionFiles {
        FakeSessionFiles(
            pidFile: dir.appendingPathComponent("\(prefix).pid"),
            readyFile: dir.appendingPathComponent("\(prefix).ready"),
            draftFile: dir.appendingPathComponent("\(prefix).draft"),
            stdinLog: dir.appendingPathComponent("\(prefix).stdin.bin")
        )
    }

    private static let fakeClaudeScript = """
    import os, select, shutil, signal, sys, termios, tty

    pid_path, ready_path, draft_path, stdin_log = sys.argv[1:5]
    with open(pid_path, "w") as f:
        f.write(str(os.getpid()))

    def draw_live():
        size = shutil.get_terminal_size((80, 24))
        cols = max(32, size.columns)
        rows = max(12, size.lines)
        try:
            with open(draft_path, "r", encoding="utf-8") as f:
                draft = f.read().strip()
        except OSError:
            draft = ""
        inner = cols - 2
        top = "╭" + ("─" * inner) + "╮"
        prompt = f" ❯ {draft}"
        if len(prompt) > inner:
            prompt = prompt[:inner]
        body = "│" + prompt + (" " * (inner - len(prompt))) + "│"
        bottom = "╰" + ("─" * inner) + "╯"
        footer = "  ? for shortcuts · normal"[:cols]

        buf = ["\\033[?25l"]
        chat_rows = rows - 4
        for idx in range(chat_rows):
            text = f"[turn {idx + 50:02d}] Assistant reply line for scroll verification"[:cols]
            buf.append(f"\\033[{idx + 1};1H\\033[2K{text}")
        buf.append(f"\\033[{rows - 3};1H\\033[2K{top}")
        buf.append(f"\\033[{rows - 2};1H\\033[2K{body}")
        buf.append(f"\\033[{rows - 1};1H\\033[2K{bottom}")
        buf.append(f"\\033[{rows};1H\\033[2K{footer}")
        buf.append(f"\\033[{rows - 2};5H")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()

    # 先往回滚缓冲区输出几十行历史，保证有充足历史可上滚。
    for i in range(1, 65):
        sys.stdout.write(f"[history {i:02d}] Earlier conversation line for scrolling up\\r\\n")
    sys.stdout.flush()
    draw_live()

    needs_redraw = False
    def handle_sig(signum, frame):
        global needs_redraw
        needs_redraw = True

    signal.signal(signal.SIGWINCH, handle_sig)
    signal.signal(signal.SIGUSR1, handle_sig)

    old = termios.tcgetattr(0)
    tty.setraw(0)
    log_fd = os.open(stdin_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with open(ready_path, "w") as f:
        f.write("READY\\n")

    try:
        while True:
            if needs_redraw:
                needs_redraw = False
                draw_live()
            try:
                r, _, _ = select.select([0], [], [], 0.05)
            except InterruptedError:
                continue
            if r:
                chunk = os.read(0, 1024)
                if not chunk:
                    break
                os.write(log_fd, chunk)
    finally:
        os.close(log_fd)
        termios.tcsetattr(0, termios.TCSADRAIN, old)
    """

    private static let fakePlainScript = """
    import os, select, sys, termios, tty

    pid_path, ready_path, stdin_log = sys.argv[1:4]
    with open(pid_path, "w") as f:
        f.write(str(os.getpid()))

    for i in range(1, 90):
        sys.stdout.write(f"plain output line {i:03d} without composer box\\r\\n")
    sys.stdout.flush()

    old = termios.tcgetattr(0)
    tty.setraw(0)
    log_fd = os.open(stdin_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with open(ready_path, "w") as f:
        f.write("READY\\n")

    try:
        while True:
            r, _, _ = select.select([0], [], [], 0.1)
            if r:
                chunk = os.read(0, 1024)
                if not chunk:
                    break
                os.write(log_fd, chunk)
    finally:
        os.close(log_fd)
        termios.tcsetattr(0, termios.TCSADRAIN, old)
    """

    private static let fakeAltScript = """
    import os, select, sys, termios, tty

    pid_path, ready_path, stdin_log = sys.argv[1:4]
    with open(pid_path, "w") as f:
        f.write(str(os.getpid()))

    sys.stdout.write("\\033[?1049h\\033[2J\\033[HAlternate screen app (Codex style)\\r\\n› Ask anything\\r\\n")
    sys.stdout.flush()

    old = termios.tcgetattr(0)
    tty.setraw(0)
    log_fd = os.open(stdin_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with open(ready_path, "w") as f:
        f.write("READY\\n")

    try:
        while True:
            r, _, _ = select.select([0], [], [], 0.1)
            if r:
                chunk = os.read(0, 1024)
                if not chunk:
                    break
                os.write(log_fd, chunk)
    finally:
        os.close(log_fd)
        termios.tcsetattr(0, termios.TCSADRAIN, old)
    """
}

func installedTmux() -> String? {
    let path = ProcessInfo.processInfo.environment["PATH"] ?? ""
    for dir in path.split(separator: ":") where !dir.isEmpty {
        let candidate = URL(fileURLWithPath: String(dir)).appendingPathComponent("tmux").path
        if FileManager.default.isExecutableFile(atPath: candidate) { return candidate }
    }
    for fallback in ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"]
        where FileManager.default.isExecutableFile(atPath: fallback)
    {
        return fallback
    }
    return nil
}
