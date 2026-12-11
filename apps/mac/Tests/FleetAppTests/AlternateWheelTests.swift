import AppKit
import FleetCore
import Testing
@testable import FleetApp

@Suite(.serialized) @MainActor
struct AlternateWheelTests {
    @Test(arguments: ["codex", "opencode"])
    func nativePagesPreserveDraft(program: String) async throws {
        try await withPane(program) { host in
            let half = host.threshold
            try host.wheel(lines: half - 1)
            try await host.check(bytes: "", page: 0)
            try host.wheel(lines: 1)
            try await host.check(bytes: "\u{1b}[5~", page: 1)

            // Both an oversized event and several fast events spend at most one page.
            try host.wheel(lines: half * 4, after: 0.03)
            try await host.check(bytes: "\u{1b}[5~", page: 1)
            try host.wheel(lines: -half * 4, after: 0.11)
            try await host.check(bytes: "\u{1b}[5~\u{1b}[6~", page: 0)
            try host.wheel(lines: half * 2 - 1, after: 0.11)
            try host.wheel(lines: 1, after: 0.11)
            try await host.check(bytes: "\u{1b}[5~\u{1b}[6~\u{1b}[5~\u{1b}[5~", page: 2)
            #expect(!host.harness.paneMode(session: host.session).inMode)
            #expect(!host.term.pinnedComposerOverlay.isPinnedVisible)
        }
    }

    @Test func resetsAndMomentumBudget() async throws {
        try await withPane("codex") { host in
            let half = host.threshold
            try host.wheel(lines: half - 1)
            try host.wheel(lines: -1)
            try host.wheel(lines: 1)
            try host.wheel(lines: half - 2)
            try host.wheel(lines: 1, after: 0.25)
            try await host.check(bytes: "", page: 0)

            try host.wheel(lines: half - 2)
            try host.wheel(lines: 1, outside: true)
            try host.wheel(lines: 1)
            try await host.check(bytes: "", page: 0)

            let near = Int32((host.cellHeight * CGFloat(half) - 1).rounded(.down))
            let one = Int32(host.cellHeight.rounded(.up))
            try host.wheel(pixels: near, phase: 1)
            try host.wheel(pixels: 0, phase: 4)
            try host.wheel(pixels: one, phase: 1)
            try await host.check(bytes: "", page: 0)
            try host.wheel(pixels: near, phase: 2)
            try await host.check(bytes: "\u{1b}[5~", page: 1)
            try host.wheel(pixels: 0, phase: 4)
            try host.wheel(pixels: near + one, momentum: 1, after: 0.12)
            try host.wheel(pixels: near + one, momentum: 2, after: 0.12)
            try host.wheel(pixels: near + one, momentum: 3)
            try await host.check(bytes: "\u{1b}[5~\u{1b}[5~", page: 2)
        }
    }

    @Test func negotiatedMouseOnly() async throws {
        try await withPane("opencode", mouse: "\u{1b}[?1003h\u{1b}[?1006h") { host in
            try await waitFor("attached client negotiated mouse") {
                host.term.terminalInputStateSnapshot().map { $0.mouseMode != .off } == true
            }
            try host.wheel(lines: 1, passes: true)
            try host.wheel(lines: -1, passes: true)
            try await waitFor("both reports reached the application PTY") {
                try Data(contentsOf: host.log).filter { $0 == 0x4d }.count >= 2
            }
            try await host.checkpoint(page: 0)
            let raw = try String(contentsOf: host.log, encoding: .utf8)
            let pattern = #"^\x1b\[<64;\d+;\d+M\x1b\[<65;\d+;\d+M$"#
            #expect(raw.range(of: pattern, options: .regularExpression) != nil, "PTY bytes \(Array(raw.utf8))")
        }
        try await withPane("opencode") { host in
            try host.command(["set-option", "-t", host.target, "mouse", "on"])
            try await waitFor("only outer tmux client negotiated mouse") {
                host.term.terminalInputStateSnapshot().map { $0.mouseMode != .off } == true
            }
            try host.wheel(lines: host.threshold)
            try await host.check(bytes: "\u{1b}[5~", page: 1)
        }
    }

    @Test func ordinaryOpencodeMiniUsesTmuxHistory() async throws {
        try await withPane("opencode", alternate: false) { host in
            try host.wheel(lines: host.threshold)
            try await waitFor("ordinary opencode reached history") {
                let mode = host.harness.paneMode(session: host.session)
                return mode.inMode && !mode.alternateOn && mode.scrollPosition > 0
            }
            try host.wheel(lines: -100)
            try await waitFor("ordinary opencode returned to bottom") {
                !host.harness.paneMode(session: host.session).inMode
            }
            try await host.check(bytes: "", page: 0)
        }
    }

    @Test func unknownForegroundIsSwallowed() async throws {
        try await withPane("pager") { host in
            try host.wheel(lines: host.threshold * 2)
            host.term.flushWheel()
            try await waitFor("unknown wheel batch drained") { host.term.copyModeMayBeActive?() == false }
            try await host.check(bytes: "", page: 0)
            #expect(!host.harness.paneMode(session: host.session).inMode)
        }
    }

    @Test(arguments: ["missing", "pane", "mode", "mouse_any_flag", "mouse_button_flag",
                      "mouse_standard_flag", "mouse_sgr_flag", "normal"])
    func rechecksActiveTargetBeforeWriting(change: String) async throws {
        let modes = ["mouse_any_flag": "1003", "mouse_button_flag": "1002",
                     "mouse_standard_flag": "1000", "mouse_sgr_flag": "1006"]
        try await withPane("codex", switchMouse: modes[change] ?? "1006") { host in
            let half = host.threshold
            let alternateLog = host.harness.dir.appendingPathComponent("second.bin")
            let other = change == "pane" ? try host.output([
                "new-window", "-d", "-P", "-F", "#{pane_id}", "-t", host.target,
                host.executable.path, alternateLog.path, "", "1006", "alternate",
            ]) : nil
            if let other { try await host.waitForScreen(pane: other, page: 0, check: 0) }

            try host.wheel(lines: half - 1)
            let write = try #require(host.term.sendWheelPage)
            var accepted: Bool?
            // Move the server exactly between the monitor's decision and its
            // real write. A newly negotiated mouse event is a different route.
            host.term.sendWheelPage = { sampled, up in
                do {
                    switch change {
                    case "missing": try host.command(["rename-session", "-t", host.target, "away"])
                    case "pane": try host.command(["select-window", "-t", try #require(other)])
                    case "mode": try host.command(["copy-mode", "-t", host.id])
                    default: try host.changeTerminalMode(change)
                    }
                    let sent = write(sampled, up)
                    accepted = sent
                    return sent
                } catch {
                    Issue.record(error)
                    return false
                }
            }
            try host.wheel(lines: 1)
            try #require(accepted == false)
            host.term.sendWheelPage = write
            if change == "missing" || change == "mode" {
                try host.wheel(lines: half, after: 0.25)
            }
            if change == "missing" { try host.command(["rename-session", "-t", "=away:", host.session]) }
            if change == "mode" { try host.command(["send-keys", "-t", host.id, "-X", "cancel"]) }
            try await host.check(bytes: "", page: 0)
            if let other {
                try host.command(["send-keys", "-t", other, "-H", "1d"])
                try await host.waitForScreen(pane: other, page: 0, check: 1)
                #expect(try Data(contentsOf: alternateLog).isEmpty)
            }
        }
    }

    @Test func ordinaryClaudeConsumesNotchesTrackpadAndMomentum() async throws {
        let h = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { h.cleanup() }
        let name = "ordinary"
        let files = try h.startFakeClaudeSession(name: name, initialDraft: "ordinary draft")
        let frame = NSRect(x: 0, y: 0, width: 680, height: 440)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: h.env, key: name, name: name, frame: frame)
        window.contentView = tab
        defer { tab.closeTab(); window.contentView = nil }
        let term = try #require(tab.terminalView as? TmuxTerminalView)
        let watch = term.scrollMonitor()
        let up = try scrollUpSign()
        try await waitFor("ordinary raw pane ready") {
            FileManager.default.fileExists(atPath: files.stdinLog.path) &&
                h.capturePlainLive(session: name).contains { $0.contains("ordinary draft") }
        }
        func position() -> Int { h.paneMode(session: name).scrollPosition }
        try #require(watch(scrollEvent(in: window, at: term, lines: up * 4)) == nil)
        try await waitFor("mouse entered copy mode and moved") {
            h.paneMode(session: name).inMode && position() > 0
        }
        let mousePosition = position()
        for phase: Int64 in [1, 2, 4] {
            try #require(watch(scrollEvent(in: window, at: term, pixels: up * 32, phase: phase)) == nil)
        }
        try await waitFor("drag moved further") { position() > mousePosition }
        let dragPosition = position()
        for momentum: Int64 in [1, 2, 3] {
            try #require(watch(scrollEvent(in: window, at: term, pixels: up * 32, momentum: momentum)) == nil)
        }
        try await waitFor("momentum moved further") { position() > dragPosition }
        try #require(watch(scrollEvent(in: window, at: term, lines: -up * 100)) == nil)
        try await waitFor("returned to live pane") { !h.paneMode(session: name).inMode }
        #expect(try Data(contentsOf: files.stdinLog).isEmpty)
    }

    private func withPane(_ program: String, mouse: String = "", switchMouse: String = "1006", alternate: Bool = true,
                          body: (WheelHost) async throws -> Void) async throws {
        let h = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { h.cleanup() }
        let host = try WheelHost(h, program: program, mouse: mouse, switchMouse: switchMouse, alternate: alternate)
        defer { host.tab.closeTab(); host.window.contentView = nil }
        try await host.ready()
        try await body(host)
    }
}

@MainActor
private final class WheelHost {
    let harness: IsolatedTmuxHarness
    let session = "wheel"
    var target: String { "=\(session):" }
    let window: NSWindow
    let tab: TerminalTab
    let term: TmuxTerminalView
    let executable: URL
    let log: URL
    let id: String
    private var checks = 0
    private var now: TimeInterval = 1000
    private var sign: Int32
    private(set) var threshold: Int32 = 0
    var cellHeight: CGFloat { term.bounds.height / CGFloat(term.terminalDimensions.rows) }

    init(_ h: IsolatedTmuxHarness, program: String, mouse: String, switchMouse: String, alternate: Bool) throws {
        harness = h
        executable = h.dir.appendingPathComponent(program)
        log = h.dir.appendingPathComponent("input.bin")
        let source = try #require(Bundle.module.url(forResource: "alternate-wheel", withExtension: "c"))
        let compiler = Process()
        compiler.executableURL = URL(fileURLWithPath: "/usr/bin/cc")
        compiler.arguments = [source.path, "-o", executable.path]
        try compiler.run()
        compiler.waitUntilExit()
        try #require(compiler.terminationStatus == 0)
        let (rc, output) = try h.runTmux(["-f", "/dev/null", "new-session", "-d", "-P", "-F", "#{pane_id}",
                                         "-s", session, executable.path, log.path, mouse, switchMouse, alternate ? "alternate" : "ordinary"])
        try #require(rc == 0)
        id = output.trimmingCharacters(in: .newlines)
        let frame = NSRect(x: 0, y: 0, width: 680, height: 440)
        window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        tab = TerminalTab(env: h.env, key: session, name: program, frame: frame)
        window.contentView = tab
        term = try #require(tab.terminalView as? TmuxTerminalView)
        term.suspendsRenderingWhenNotVisible = false
        try #require(window.makeFirstResponder(term))
        sign = try scrollUpSign()
        term.wheelUptime = { [weak self] in self?.now ?? 0 }
    }

    func ready() async throws {
        try await waitFor("offscreen client attached and sized") {
            let height = try output(["display", "-p", "-t", id, "#{pane_height}"])
            return term.terminalInputStateSnapshot()?.isAlternateBuffer == true &&
                (Int(height) ?? 0) == term.terminalDimensions.rows - 1
        }
        try await waitForScreen(pane: id, page: 0, check: 0)
        let height = try #require(Int32(output(["display", "-p", "-t", id, "#{pane_height}"])))
        threshold = (height + 1) / 2
        try #require(threshold > 3)
    }

    func output(_ args: [String]) throws -> String {
        let (rc, text) = try harness.runTmux(args)
        try #require(rc == 0)
        return text.trimmingCharacters(in: .newlines)
    }

    func command(_ args: [String]) throws { _ = try output(args) }

    func wheel(lines: Int32 = 1, pixels: Int32? = nil, phase: Int64 = 0, momentum: Int64 = 0,
               after: Double = 0.005, outside: Bool = false, passes: Bool = false) throws {
        now += after
        let event = try scrollEvent(in: window, at: term, localPoint: outside ? NSPoint(x: -10, y: -10) : nil,
                                    pixels: pixels.map { $0 * sign }, lines: lines * sign, phase: phase,
                                    momentum: momentum, timestamp: now)
        let returned = term.scrollMonitor()(event)
        if outside { try #require(returned === event); return }
        if passes {
            try #require(returned === event)
            term.scrollWheel(with: event)
        } else {
            try #require(returned == nil)
        }
    }

    func changeTerminalMode(_ change: String) throws {
        let pid = try #require(Int32(output(["display", "-p", "-t", id, "#{pane_pid}"])))
        try #require(kill(pid, change == "normal" ? SIGUSR2 : SIGUSR1) == 0)
        let flag = change == "normal" ? "#{alternate_on}" : "#{\(change)}"
        let expected = change == "normal" ? "0" : "1"
        let limit = ContinuousClock.now + .seconds(2)
        while try output(["display", "-p", "-t", id, flag]) != expected {
            try #require(ContinuousClock.now < limit, "stand-in did not change \(flag)")
            Thread.sleep(forTimeInterval: 0.01)
        }
    }

    func waitForScreen(pane: String, page: Int, check: Int) async throws {
        let expected = "page=\(page) check=\(check) draft=pending draft"
        var actual = ""
        do {
            try await waitFor("pane \(pane), \(expected)") {
                actual = try output(["capture-pane", "-p", "-t", pane])
                return actual.contains(expected)
            }
        } catch {
            print("Stand-in screen: \(actual.trimmingCharacters(in: .whitespacesAndNewlines))")
            throw error
        }

    }

    func checkpoint(page: Int) async throws {
        checks += 1
        try command(["send-keys", "-t", id, "-H", "1d"])
        try await waitForScreen(pane: id, page: page, check: checks)
    }

    func check(bytes: String, page: Int) async throws {
        try await checkpoint(page: page)
        #expect(try Data(contentsOf: log) == Data(bytes.utf8))
    }
}

@MainActor
private func waitFor(_ description: String, _ condition: () throws -> Bool) async throws {
    let limit = ContinuousClock.now + .seconds(2)
    while try !condition(), ContinuousClock.now < limit { try await Task.sleep(for: .milliseconds(15)) }
    try #require(try condition(), "\(description)")
}
