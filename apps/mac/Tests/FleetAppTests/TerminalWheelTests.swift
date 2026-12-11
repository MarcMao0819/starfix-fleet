import AppKit
import Testing
@testable import FleetApp
@testable import SwiftTerm

@Suite @MainActor
struct TerminalWheelTests {
    private func wheelEvent(pixels: Int32? = nil, lines: Int32 = 1, flags: CGEventFlags = []) throws -> NSEvent {
        let event: CGEvent?
        if let pixels {
            event = CGEvent(
                scrollWheelEvent2Source: nil,
                units: .pixel,
                wheelCount: 1,
                wheel1: pixels,
                wheel2: 0,
                wheel3: 0
            )
        } else {
            event = CGEvent(
                scrollWheelEvent2Source: nil,
                units: .line,
                wheelCount: 1,
                wheel1: lines,
                wheel2: 0,
                wheel3: 0
            )
        }
        let cg = try #require(event)
        cg.flags = flags
        return try #require(NSEvent(cgEvent: cg))
    }

    @Test func preciseWheelAccumulatesByCellHeightAndKeepsDirectionWithShift() throws {
        _ = NSApplication.shared
        let up = try wheelEvent(pixels: 8)
        let down = try wheelEvent(pixels: -8)
        let shifted = try wheelEvent(pixels: 8, flags: .maskShift)
        #expect(up.hasPreciseScrollingDeltas)
        #expect(down.hasPreciseScrollingDeltas)
        #expect(shifted.modifierFlags.contains(.shift))
        let upDelta = up.scrollingDeltaY
        let downDelta = down.scrollingDeltaY
        #expect(upDelta != 0)
        #expect(downDelta.sign != upDelta.sign)

        let cell = abs(upDelta) * 2
        var slow = TerminalWheel()
        #expect(slow.consume(up, cellHeight: cell) == 0)
        let second = try wheelEvent(pixels: 8)
        let lines = slow.consume(second, cellHeight: cell)
        #expect(lines == (upDelta > 0 ? 1 : -1))
        #expect((lines > 0) == (upDelta > 0))

        var shiftedWheel = TerminalWheel()
        let shiftedLines = shiftedWheel.consume(shifted, cellHeight: abs(shifted.scrollingDeltaY))
        var plain = TerminalWheel()
        let plainLines = plain.consume(up, cellHeight: abs(upDelta))
        #expect(shiftedLines == plainLines)
        #expect(shiftedLines != 0)

        var reversed = TerminalWheel()
        let turnCell = abs(upDelta) * 2
        #expect(reversed.consume(up, cellHeight: turnCell) == 0)
        #expect(reversed.consume(down, cellHeight: turnCell) == 0)
        let turned = reversed.consume(down, cellHeight: turnCell)
        #expect(turned != 0)
        #expect(abs(turned) == 1)
        #expect((turned > 0) == (downDelta > 0))

        let notch = try wheelEvent(lines: 1)
        #expect(!notch.hasPreciseScrollingDeltas)
        var mouse = TerminalWheel()
        let notchLines = mouse.consume(notch, cellHeight: 100)
        #expect(notchLines != 0)
        #expect((notchLines > 0) == (notch.scrollingDeltaY > 0))
    }

    @Test func nativeCopyStillWritesTheSelectionWhileMouseReportingStaysOff() throws {
        _ = NSApplication.shared
        let frame = NSRect(x: 0, y: 0, width: 480, height: 320)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        let board = NSPasteboard(name: NSPasteboard.Name("starfix-wheel-\(UUID().uuidString)"))
        terminal.selectionPasteboard = board
        terminal.feed(text: "wheel-copy-token\r\n")
        terminal.selectAll(nil)
        terminal.copy(terminal)
        #expect(board.string(forType: .string)?.contains("wheel-copy-token") == true)
        #expect(terminal.terminalInputStateSnapshot()?.mouseMode == .off)
        board.clearContents()
    }

    private final class ScrollLog {
        var lines: [Int] = []
    }

    /// 落在视图中心、挂在这个窗口上的滚轮。直接交给处理函数，不投到系统。
    /// 公开的 CGEvent 构造器不带窗口；Quartz 的 y 从屏幕上沿起算。
    private func wheelEvent(in window: NSWindow, at view: NSView, lines: Int32 = 3) throws -> NSEvent {
        let center = NSPoint(x: view.bounds.midX, y: view.bounds.midY)
        let inWindow = view.convert(center, to: nil)
        let cocoa = window.convertToScreen(NSRect(origin: inWindow, size: .zero)).origin
        let screen = try #require(NSScreen.screens.first)
        let cg = try #require(CGEvent(
            scrollWheelEvent2Source: nil,
            units: .line,
            wheelCount: 1,
            wheel1: lines,
            wheel2: 0,
            wheel3: 0
        ))
        cg.location = CGPoint(x: cocoa.x, y: screen.frame.maxY - cocoa.y)
        let raw = try #require(NSEvent(cgEvent: cg))
        let retargeted = raw.perform(NSSelectorFromString("_eventRelativeToWindow:"), with: window)
        let event = try #require(retargeted?.takeUnretainedValue() as? NSEvent)
        try #require(event.window === window)
        return event
    }

    private func hostedTerminal(hideAncestor: Bool, cover: Bool) -> (NSWindow, TmuxTerminalView, ScrollLog) {
        let frame = NSRect(x: 0, y: 0, width: 480, height: 320)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let root = NSView(frame: frame)
        let pane = NSView(frame: frame)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        root.addSubview(pane)
        pane.addSubview(terminal)
        if cover {
            pane.addSubview(NSView(frame: frame))
        }
        window.contentView = root
        pane.isHidden = hideAncestor
        let log = ScrollLog()
        terminal.scrollSession = { log.lines.append($0) }
        return (window, terminal, log)
    }

    @Test func hiddenAncestorReturnsTheWheelAndDoesNotScroll() async throws {
        _ = NSApplication.shared
        let (window, terminal, log) = hostedTerminal(hideAncestor: true, cover: false)
        defer { window.contentView = nil }
        let event = try wheelEvent(in: window, at: terminal)
        #expect(terminal.scrollMonitor()(event) === event)
        try await Task.sleep(for: .milliseconds(120))
        #expect(log.lines.isEmpty)
    }

    @Test func coveringSiblingReturnsTheWheelAndDoesNotScroll() async throws {
        _ = NSApplication.shared
        let (window, terminal, log) = hostedTerminal(hideAncestor: false, cover: true)
        defer { window.contentView = nil }
        let event = try wheelEvent(in: window, at: terminal)
        #expect(terminal.scrollMonitor()(event) === event)
        try await Task.sleep(for: .milliseconds(120))
        #expect(log.lines.isEmpty)
    }

    @Test func visibleWheelIsSwallowedAndSendsLineCount() async throws {
        _ = NSApplication.shared
        let (window, terminal, log) = hostedTerminal(hideAncestor: false, cover: false)
        defer { window.contentView = nil }
        let event = try wheelEvent(in: window, at: terminal)
        #expect(terminal.scrollMonitor()(event) == nil)
        try await Task.sleep(for: .milliseconds(120))
        #expect(log.lines.count == 1)
        #expect(log.lines[0] != 0)
    }

    // 下面几条都走监听真正装上的那个闭包（scrollMonitor），不绕过它。
    @Test func alternateScreenWithoutMouseReportsIsSwallowedThroughTheMonitor() async throws {
        _ = NSApplication.shared
        let (window, terminal, log) = hostedTerminal(hideAncestor: false, cover: false)
        defer { window.contentView = nil }
        terminal.feed(text: "\u{1b}[?1049h")
        #expect(terminal.terminalInputStateSnapshot()?.isAlternateBuffer == true)
        #expect(terminal.terminalInputStateSnapshot()?.mouseMode == .off)
        let event = try wheelEvent(in: window, at: terminal)
        // 交还 AppKit 的话 SwiftTerm 会把滚轮转成 ↑／↓ 写进窗格。
        #expect(terminal.scrollMonitor()(event) == nil)
        try await Task.sleep(for: .milliseconds(120))
        // 窗格是不是备用屏由 TmuxBridge 判，备用屏那边什么都不发。
        #expect(log.lines.count == 1)
    }

    @Test func programMouseReportsLetSwiftTermSendTheWheel() async throws {
        _ = NSApplication.shared
        let (window, terminal, log) = hostedTerminal(hideAncestor: false, cover: false)
        defer { window.contentView = nil }
        terminal.feed(text: "\u{1b}[?1049h\u{1b}[?1003h\u{1b}[?1006h")
        #expect(terminal.terminalInputStateSnapshot()?.mouseMode != .off)
        let event = try wheelEvent(in: window, at: terminal)
        #expect(terminal.scrollMonitor()(event) === event)

        // 不许上报时 SwiftTerm 会退回方向键，这时仍由我们接管。
        terminal.allowMouseReporting = false
        let blocked = try wheelEvent(in: window, at: terminal)
        #expect(terminal.scrollMonitor()(blocked) == nil)
        try await Task.sleep(for: .milliseconds(120))
        #expect(log.lines.count == 1)
    }
}
