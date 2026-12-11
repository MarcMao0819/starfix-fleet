import AppKit
import FleetCore
import Testing
@testable import FleetApp

extension PinnedComposerAppTests {
    @Test("离屏宿主改尺寸后用滚轮进出历史，钉住完整输入框和底栏，窗格零输入")
    func resizedPaneWheelRoundTrip() async throws {
        try await verifyWheelRoundTrip(resized: true)
    }

    @Test("同尺寸启动的普通屏翻历史时钉住八行自定义底栏，回底撤层且零输入")
    func sameSizePaneWheelRoundTrip() async throws {
        try await verifyWheelRoundTrip(resized: false)
    }

    @Test("启动只允许三种完整、互不重复的终端回包")
    func startupReplyRecognition() {
        let da1 = Array("\u{1b}[?65;4;1;2;6;21;22;17;28c".utf8)
        let da2 = Array("\u{1b}[>65;20;1c".utf8)
        let version = Array("\u{1b}P>|SwiftTerm 1.99.4+v1.99.4:\u{1b}\\".utf8)
        let recorded = da1 + da2 + version
        #expect(recorded.count == 68)
        #expect(Self.startupReplies(in: recorded) == [.da1, .da2, .version])
        #expect(Self.startupReplies(in: version + da2 + da1) == [.da1, .da2, .version])
        #expect(Self.startupReplies(in: da1) == [.da1])
        #expect(Self.startupReplies(in: da2) == [.da2])
        #expect(Self.startupReplies(in: version) == [.version])
        #expect(Self.startupReplies(in: []) == [])

        let ordinaryKey = Array("a".utf8)
        let otherEscape = Array("\u{1b}[6n".utf8)
        for invalid in [
            ordinaryKey, [0x0d], da1 + ordinaryKey + da2, version + ordinaryKey,
            Array(da1.dropLast()), Array(da2.dropLast()), Array(version.dropLast()),
            da1 + da2 + da1, da2 + da2, version + version, otherEscape, da1 + otherEscape,
            Array("\u{1b}P>|\u{7f}\u{1b}\\".utf8),
        ] {
            #expect(Self.startupReplies(in: invalid) == nil, "Unexpected startup bytes: \(invalid)")
        }
    }

    private func verifyWheelRoundTrip(resized: Bool) async throws {
        _ = NSApplication.shared
        let harness = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { harness.cleanup() }
        let session = resized ? "resized" : "same-size"
        let initialWidth = resized ? 93 : 114
        let initialHeight = resized ? 18 : 35
        let footerCount = resized ? 2 : 8
        let footers = (1..<footerCount).map { "  custom row \($0)" } + ["  ready"]
        let script = harness.dir.appendingPathComponent("pane.py")
        let log = harness.dir.appendingPathComponent("stdin")
        let pidFile = harness.dir.appendingPathComponent("pid")
        let done = harness.dir.appendingPathComponent("done")
        try Self.scene.write(to: script, atomically: true, encoding: .utf8)
        let (rc, _) = try harness.runTmux([
            "-f", "/dev/null", "new-session", "-d", "-s", session, "-x", String(initialWidth), "-y", String(initialHeight),
            "/usr/bin/python3", script.path, log.path, pidFile.path, done.path, String(footerCount),
        ])
        try #require(rc == 0)

        func snapshot() async -> TmuxLivePaneSnapshot? {
            await Task.detached { TmuxBridge.captureLivePane(harness.env, key: session) }.value
        }
        let footer = "  ready"
        // The fixture publishes its PID only after flushing the initial frame.
        try await waitFor("替身已绘完挂载前的画面") {
            FileManager.default.fileExists(atPath: pidFile.path)
        }
        let initial = try #require(await snapshot())
        try #require(initial.paneWidth == initialWidth && initial.paneHeight == initialHeight && initial.ansiLines.last == footer)

        let frame = NSRect(x: 0, y: 0, width: 800, height: 590)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: session, name: session, frame: frame)
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }
        let terminal = try #require(tab.terminalView as? TmuxTerminalView)
        let overlay = terminal.pinnedComposerOverlay
        overlay.reduceMotion = { true }
        try await waitFor("宿主已画出普通屏输入框与最后一行底栏") {
            let rows = terminal.visibleRowsText(0..<terminal.terminalDimensions.rows)
            return rows.contains { $0.contains("❯ draft") } && rows.contains { $0.contains(footer) }
        }
        let attached = try #require(await snapshot())
        try #require(!attached.alternateOn && !attached.inMode)
        try #require(attached.ansiLines.count == attached.paneHeight)
        try #require(attached.ansiLines.lastIndex(of: footer) == initialHeight - 1)
        if resized {
            try #require(attached.paneWidth != initialWidth && attached.paneHeight > initialHeight + 3)
            let tailIsBlank = attached.ansiLines.dropFirst(initialHeight).allSatisfy(\.isEmpty)
            try #require(tailIsBlank)
        } else {
            try #require(attached.paneWidth == initialWidth && attached.paneHeight == initialHeight)
        }
        let startupBytes = try [UInt8](Data(contentsOf: log))
        #expect(Self.startupReplies(in: startupBytes) != nil)
        let monitor = terminal.scrollMonitor()
        let sign = try scrollUpSign()
        try #require(monitor(try scrollEvent(in: window, at: terminal, lines: 6 * sign)) == nil)
        try await waitFor("滚轮已使目标窗格翻到历史") {
            harness.paneMode(session: session).scrollPosition > 0
        }
        try await waitFor("上滚后应钉住输入框及 \(footerCount) 行底栏") {
            overlay.isPinnedVisible && overlay.currentRegion?.rowCount == 3 + footerCount
        }
        let rule = String(repeating: "─", count: try #require(await snapshot()).paneWidth)
        #expect(overlay.renderedPlainLines() == [rule, "❯ draft", rule] + footers)

        try #require(monitor(try scrollEvent(in: window, at: terminal, lines: -40 * sign)) == nil)
        try await waitFor("回到底部，已退出复制模式并撤层") {
            guard let snap = await snapshot() else { return false }
            return !snap.inMode && !overlay.isPinnedVisible && tab.pinnedComposer?.isPolling == false
        }
        try harness.signalProcess(pidFile: pidFile, signal: SIGUSR1)
        try await waitFor("替身已排空并关闭输入日志") {
            FileManager.default.fileExists(atPath: done.path)
        }
        let receivedBytes = try [UInt8](Data(contentsOf: log))
        #expect(receivedBytes == startupBytes)
    }

    private enum StartupReply: CaseIterable, Hashable {
        case da1, da2, version

        var prefix: [UInt8] {
            switch self {
            case .da1: Array("\u{1b}[?".utf8)
            case .da2: Array("\u{1b}[>".utf8)
            case .version: Array("\u{1b}P>|".utf8)
            }
        }

        var terminator: [UInt8] {
            self == .version ? [0x1b, 0x5c] : [UInt8(ascii: "c")]
        }

        func isPayloadByte(_ byte: UInt8) -> Bool {
            if self == .version { return (0x20...0x7e).contains(byte) }
            return (0x30...0x39).contains(byte) || byte == UInt8(ascii: ";")
        }
    }

    private static func startupReplies(in bytes: [UInt8]) -> Set<StartupReply>? {
        var remaining = bytes[...]
        var replies: Set<StartupReply> = []
        while !remaining.isEmpty {
            guard let reply = StartupReply.allCases.first(where: { remaining.starts(with: $0.prefix) }),
                  replies.insert(reply).inserted else { return nil }
            let payload = remaining.dropFirst(reply.prefix.count)
            let suffix = payload.drop(while: reply.isPayloadByte)
            guard suffix.startIndex > payload.startIndex,
                  suffix.starts(with: reply.terminator) else { return nil }
            remaining = suffix.dropFirst(reply.terminator.count)
        }
        return replies
    }

    private func waitFor(_ phase: String, condition: @MainActor () async -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(4)
        while await !condition() {
            try #require(clock.now < deadline, Comment(rawValue: phase))
            try await Task.sleep(for: .milliseconds(25))
        }
    }

    // Keep the original drawing height on resize, like a partially reflowed ordinary screen.
    private static let scene = #"""
    import os, select, signal, sys, tty
    from pathlib import Path

    log, pid, done = map(Path, sys.argv[1:4])
    footer_count = int(sys.argv[4])
    tty.setraw(0)
    original_height = os.get_terminal_size().lines
    def draw(*args):
        cols, rows = os.get_terminal_size()
        bottom = min(rows, original_height)
        rule = "─" * cols
        footers = [f"  custom row {n}" for n in range(1, footer_count)] + ["  ready"]
        frame = [rule, "❯ draft", rule] + footers
        sys.stdout.write("\033[2J")
        for row, text in enumerate(frame, bottom - len(frame) + 1):
            sys.stdout.write(f"\033[{row};1H{text}")
        sys.stdout.write(f"\033[{bottom - footer_count - 1};3H")
        sys.stdout.flush()

    finishing = False
    def finish(*args):
        global finishing
        finishing = True

    signal.signal(signal.SIGWINCH, draw)
    signal.signal(signal.SIGUSR1, finish)
    for n in range(75):
        sys.stdout.write(f"history {n}\r\n")
    draw()
    with log.open("wb", buffering=0) as received:
        pid.write_text(str(os.getpid()))
        while True:
            if select.select([0], [], [], 0 if finishing else 0.05)[0]:
                received.write(os.read(0, 4096))
            elif finishing:
                break
    done.touch()
    """#
}
