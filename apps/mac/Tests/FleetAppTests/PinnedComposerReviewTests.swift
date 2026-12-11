import AppKit
import FleetCore
import Testing
@testable import FleetApp

extension PinnedComposerAppTests {
    private typealias ReviewViewport = (width: Int, height: Int, hostSize: NSSize)
    private static let wideViewport: ReviewViewport = (114, 35, NSSize(width: 800, height: 590))
    private static let tallViewport: ReviewViewport = (93, 44, NSSize(width: 653, height: 734))
    private static let reviewRule = String(repeating: "─", count: 114)

    @Test("长尾空只钉可见编辑光标，隐藏的旧框或框外光标撤层")
    func reviewLongTailCaret() async throws {
        let rule = Self.reviewRule
        let gray = "\u{1b}[90m" + rule + "\u{1b}[0m"
        let old = [gray, "\u{1b}[39m❯\u{a0}recorded draft\u{1b}[0m", gray, "  status"]
        let live = [rule, "❯ live multiline", "  continuation", "", rule]
        let soft = [rule, "❯\u{a0}\u{1b}[7m \u{1b}[0m", rule]
        try await exerciseFrames([
            ReviewFrame("visible continuation", live, top: 12, row: 15, column: 2, expected: 5),
            ReviewFrame("painted editor caret", soft, top: 13, row: 14, column: 2, visible: false, expected: 3),
            ReviewFrame("hidden cursor on old frame", old, top: 13, row: 14, column: 2, visible: false, expected: 0),
            ReviewFrame("cursor outside same old frame", old, top: 13, row: 34, column: 2, visible: false, expected: 0),
            ReviewFrame("cursor beyond draft", old, top: 13, row: 14, column: 90, expected: 0),
        ])
    }

    @Test("正文单列表格与缩进题注不钉，框内编辑的方框仍钉")
    func reviewBoxCaption() async throws {
        let edge = String(repeating: "─", count: 112)
        func box(_ text: String) -> [String] {
            ["┌" + edge + "┐", "│ " + text + String(repeating: " ", count: 110 - text.count) + " │",
             "└" + edge + "┘", "  review-ready: table caption"]
        }
        try await exerciseFrames([
            ReviewFrame("caption of a one-column table", box("> example in a one-column table"),
                        top: 31, row: 34, column: 2, expected: 0),
            ReviewFrame("boxed editor with unrelated caption", box("❯ draft"),
                        top: 31, row: 32, column: 5, expected: 3),
        ])
    }

    @Test("滚轮保留多行编号草稿并拒绝权限选项")
    func reviewNumberedDraft() async throws {
        let rule = Self.reviewRule
        let choices = [rule, "❯ 1. Yes, allow", "  2. No (review-ready)", rule]
        try await exerciseFrames([
            ReviewFrame("numbered draft", [rule, "❯ 1. Summarize the notes", "  2. List gaps (review-ready)", rule],
                        top: 31, row: 33, column: 2, expected: 4),
            ReviewFrame("permission choices", choices, top: 31, row: 32, column: 2, expected: 0),
            ReviewFrame("editing first option as text", choices, top: 31, row: 32, column: 12, expected: 4),
            ReviewFrame("editing second option as text", choices, top: 31, row: 33, column: 2, expected: 4),
            ReviewFrame("picker with cancel hint", [rule, "❯ 1. Once", "  2. Always", rule, "  Esc to cancel"],
                        top: 30, row: 31, column: 2, expected: 0),
        ])
    }

    @Test("真 Claude 输出时窗格光标隐藏在输入行，滚轮钉住原样输入框")
    func bottomAttachedOutput() async throws {
        struct Sample: Decodable {
            let width, height, start, x, y, timeMs, number, payload: Int
            let visible: Bool
        }
        struct Fixture: Decodable {
            let samples: [Sample]
            let payloads: [[String]]
        }
        let file = try #require(Bundle.module.url(forResource: "claude-streaming", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: file))
        for viewport in [Self.wideViewport, Self.tallViewport] {
            let width = viewport.width
            var hostFrames: [ReviewFrame] = []
            let group = fixture.samples.filter { $0.width == width }
            try #require(group.count == 4)
            var previousNumber = -1
            var previousTime = 0
            for sample in group {
                #expect(sample.number > previousNumber && sample.timeMs > previousTime)
                previousNumber = sample.number
                previousTime = sample.timeMs
                try #require(fixture.payloads.indices.contains(sample.payload))
                let frame = fixture.payloads[sample.payload]
                let tail = sample.height - sample.start - frame.count
                try #require(sample.start >= 0 && tail >= 0)
                let padding = Array(repeating: "", count: tail)
                let rows = Array(repeating: "", count: sample.start) + frame + padding
                let pinned = frame + (tail <= 3 ? padding : [])
                let pane = TmuxLivePaneSnapshot(inMode: true, alternateOn: false, paneHeight: sample.height,
                                                paneWidth: width, bottomStatusRows: 1, ansiLines: rows,
                                                cursorRow: sample.y, cursorColumn: sample.x, cursorVisible: sample.visible)
                #expect(!sample.visible)
                let region = try #require(PinnedComposerDetector.detect(livePane: pane))
                #expect(region.startRow == sample.start)
                #expect(region.ansiLines == pinned)
                print("stream replay \(width)x\(sample.height) output=\(sample.number) expected=\(pinned.count) actual=\(region.rowCount)")
                hostFrames.append(ReviewFrame("measured streaming editor \(width)x\(sample.height) output=\(sample.number)",
                                              pinned, top: sample.start, row: sample.y, column: sample.x,
                                              visible: sample.visible, expected: pinned.count))
            }
            try await exerciseFrames(hostFrames, logRows: true, viewport: viewport)
        }
    }

    @Test("旧版大于号方框保留五行，表格题注仍拒绝")
    func recheckLegacyBox() async throws {
        let rule = String(repeating: "─", count: 112)
        func framed(_ text: String) -> String {
            "│ " + text.padding(toLength: 110, withPad: " ", startingAt: 0) + " │"
        }
        func editor(_ prompt: String, rounded: Bool = false) -> [String] {
            [(rounded ? "╭" : "┌") + rule + (rounded ? "╮" : "┐"), framed(prompt + " first line"),
             framed("  continuation"), (rounded ? "╰" : "└") + rule + (rounded ? "╯" : "┘"),
             "  ? for shortcuts"]
        }
        try await exerciseFrames([
            ReviewFrame("legacy boxed editor", editor(">"), top: 30, row: 32, column: 5, expected: 5),
            ReviewFrame("square chevron editor", editor("❯"), top: 30, row: 32, column: 5, expected: 5),
            ReviewFrame("rounded chevron editor", editor("❯", rounded: true), top: 30, row: 32, column: 5, expected: 5),
            ReviewFrame("table cursor on caption", ["┌" + rule + "┐", framed("> quoted column"), "└" + rule + "┘",
                                                    "  table caption"], top: 31, row: 34, column: 2, expected: 0),
        ], logRows: true)
    }

    @Test("紧凑权限选择不论有无取消提示都不钉")
    func recheckCompactPermissions() async throws {
        let rule = Self.reviewRule
        let options = [rule, "❯ 1. Allow once", "  2. Deny (review-ready)", rule]
        try await exerciseFrames([
            ReviewFrame("compact Allow/Deny", options, top: 31, row: 32, column: 2, visible: false, expected: 0),
            ReviewFrame("Allow/Deny with cancel hint", options + ["  Esc to cancel"],
                        top: 30, row: 31, column: 2, visible: false, expected: 0),
            ReviewFrame("compact Yes/No", [rule, "❯ 1. Yes, allow", "  2. No (review-ready)", rule],
                        top: 31, row: 32, column: 2, visible: false, expected: 0),
        ], logRows: true)
    }

    @Test("无取消提示的 Allow / Deny 菜单在可见选择位不钉", .serialized, arguments: [114, 93], [
        ("Allow once", "Deny", true),
        ("Allow for this session", "Deny", true),
        ("Allow once", "Deny", false),
        ("Allow always", "Deny this action", false),
    ])
    func visiblePermissionSelector(width: Int, options: (String, String, Bool)) async throws {
        let viewport = width == 114 ? Self.wideViewport : Self.tallViewport
        let (allow, deny, hasShortcuts) = options
        let rule = String(repeating: "─", count: width)
        let upperRule = width == 114 ? rule : String(repeating: "─", count: 16) + " Permission request "
            + String(repeating: "─", count: width - 36)
        var lines = ["Permission request · use ↑/↓, then Enter to select an action", upperRule,
                     "❯ 1. " + allow, "  2. " + deny, rule]
        if hasShortcuts {
            lines += ["  Keyboard shortcuts", rule, "❯ 1. F1 help", "  2. F2 clear", rule, "  review-ready"]
        }
        let top = viewport.height - lines.count
        let name = "\(width)x\(viewport.height) \(allow)/\(deny) " + (hasShortcuts ? "stacked" : "standalone")
        try await exerciseFrames([ReviewFrame(name, lines, top: top, row: top + 2, column: 2, expected: 0)],
                                 logRows: true, viewport: viewport)
    }

    @Test("Allow 草稿的第二项、正文光标与单格反显保留编辑证据")
    func allowDraftEvidence() async throws {
        let rule = Self.reviewRule
        let first = "❯ 1. Allow once"
        let painted = "❯ \u{1b}[7m1\u{1b}[0m. Allow once"
        let note = "  2. Compare the notes (review-ready)"
        let deny = "  2. Deny"
        let footer = ["  Keyboard shortcuts", rule, "❯ 1. F1 help", "  2. F2 clear", rule, "  review-ready"]
        try await exerciseFrames([
            ReviewFrame("allow-once-editor", [rule, first, note, rule], top: 31, row: 32, column: 2, expected: 4),
            ReviewFrame("allow-once-painted-editor", [rule, painted, note, rule], top: 31, row: 32, column: 2,
                        visible: false, expected: 4),
            ReviewFrame("literal-draft-cursor-inside", [rule, first, deny, rule] + footer,
                        top: 25, row: 26, column: 8, expected: 10),
            ReviewFrame("literal-draft-painted-selector", [rule, painted, deny, rule] + footer,
                        top: 25, row: 26, column: 2, expected: 10),
        ], logRows: true)
    }

    @Test("编号草稿在行首、行尾、续行和反显插入点均钉四行")
    func recheckNumberedEditor() async throws {
        let rule = Self.reviewRule
        let first = "❯ 1. Yes, summarize the data"
        let second = "  2. No, keep original (review-ready)"
        let lines = [rule, first, second, rule]
        let painted = first.replacingOccurrences(of: "1.", with: "\u{1b}[7m1\u{1b}[0m.")
        try await exerciseFrames([
            ReviewFrame("numbered draft start", lines, top: 31, row: 32, column: 2, expected: 4),
            ReviewFrame("numbered draft end", lines, top: 31, row: 32, column: first.count, expected: 4),
            ReviewFrame("numbered draft continuation", lines, top: 31, row: 33, column: 2, expected: 4),
            ReviewFrame("numbered painted caret", [rule, painted, second, rule], top: 31, row: 32,
                        column: 2, visible: false, expected: 4),
        ], logRows: true)
    }

    @Test("输入框下方的编号快捷键随有编辑证据的输入框一起钉住")
    func nestedNumberedFooter() async throws {
        let rule = Self.reviewRule
        func lines(_ option: String, painted: Bool = false) -> [String] {
            let draft = painted ? "❯\u{a0}real\u{1b}[7m \u{1b}[0mdraft" : "❯\u{a0}real draft"
            return [rule, draft, rule, "current key assignments", rule, option, "  2. F2 clear", rule, "review-ready"]
        }
        let marked = "❯ 1. F1 help"
        let unmarked = "  1. F1 help"
        try await exerciseFrames([
            ReviewFrame("numbered footer", lines(marked), top: 26, row: 27, column: 6, expected: 9),
            ReviewFrame("unmarked footer", lines(unmarked), top: 26, row: 27, column: 6, expected: 9),
            ReviewFrame("numbered footer with painted editor", lines(marked, painted: true),
                        top: 26, row: 27, column: 6, visible: false, expected: 9),
            ReviewFrame("numbered footer without editing caret", lines(marked),
                        top: 26, row: 27, column: 6, visible: false, expected: 0),
            ReviewFrame("unmarked footer without editing caret", lines(unmarked),
                        top: 26, row: 27, column: 6, visible: false, expected: 0),
            ReviewFrame("menu below stale editor", lines(marked), top: 26, row: 31, column: 2, visible: false, expected: 0),
        ], logRows: true)
    }

    @Test("无取消提示的编号底栏随活草稿钉住，失去编辑光标时撤层")
    func stackedNumberedFrames() async throws {
        let rule = Self.reviewRule
        let draft = [rule, "❯ 1. Outline the review", "  2. Summarize changes", rule]
        let menu = [rule, "❯ 1. Allow once", "  2. Deny", rule]
        let stacked = draft + ["current key assignments"] + menu
        let separated = [rule, "❯\u{a0}real draft", rule, "current key assignments", "text about the shortcuts",
                         "use the arrows to choose", rule, "❯ 1. F1 help", "  2. F2 clear", rule, "review-ready"]
        try await exerciseFrames([
            ReviewFrame("stacked-numbered-plain", stacked + ["  review-ready"],
                        top: 25, row: 26, column: 8, expected: 10),
            ReviewFrame("separated-menu-live-editor", separated, top: 24, row: 25, column: 6, expected: 11),
            ReviewFrame("separated-menu-stale-editor", separated, top: 24, row: 33, column: 2,
                        visible: false, expected: 0),
        ], logRows: true)
    }

    private static var allowDenyMenu: [String] {
        [reviewRule, "❯ 1. Allow once", "  2. Deny", reviewRule]
    }

    @Test("菜单的取消提示可以隔着整宽或带标签的排版线", .serialized, arguments: [false, true])
    func menuHintAcrossDivider(labelled: Bool) async throws {
        let divider = labelled ? String(repeating: "─", count: 43) + " Keyboard shortcuts " + String(repeating: "─", count: 51)
                               : Self.reviewRule
        let rows = Self.allowDenyMenu + [divider, "  Esc to cancel (review-ready)", "  Type a number to choose"]
        try await exerciseFrames([
            ReviewFrame(labelled ? "menu-labelled-divider-and-cancel" : "menu-wide-divider-and-cancel",
                        rows, top: 28, row: 29, column: 2, expected: 0),
        ], logRows: true)
    }

    @Test("取消提示前的完整菜单、半框、说明和旧框都不钉")
    func menuHintFrameOwnership() async throws {
        let rule = Self.reviewRule
        let hint = "  Esc to cancel (review-ready)"
        let draft = [rule, "❯ 1. Outline the review", "  2. Summarize changes", rule]
        let menu = Self.allowDenyMenu
        let lower = [rule, "❯ 1. F1 help", "  2. F2 clear", rule]
        let unclosed = [rule, rule, "❯ 1. F1 help", "  2. F2 clear", hint]
        let prose = draft + [rule, "  shortcut reference", rule, hint]
        let stacked = menu + [rule] + lower + [hint]
        let triple = draft + lower + ["  current key assignments"] + menu + [hint]
        try await exerciseFrames([
            ReviewFrame("menu-above-complete-numbered-frame", stacked, top: 25, row: 26, column: 2, expected: 0),
            ReviewFrame("menu-above-unclosed-numbered-frame", menu + unclosed, top: 26, row: 27, column: 2, expected: 0),
            ReviewFrame("unclosed-frame-keeps-upper-hint", draft + unclosed, top: 26, row: 27, column: 8, expected: 0),
            ReviewFrame("two-dividers-around-prose", prose, top: 27, row: 28, column: 8, expected: 0),
            ReviewFrame("triple-stacked-top-stale", triple, top: 21, row: 22, column: 8, visible: false, expected: 0),
        ], logRows: true)
    }

    @Test("带标题的编号底栏和正文不误当作编辑框")
    func titledFooterControls() async throws {
        let rule = Self.reviewRule
        let upper = [rule, "❯ 1. Outline the review", "  2. Summarize changes", rule, "current key assignments"]
        let title = "  Choose a keyboard shortcut"
        func scene(_ name: String, body: [String], footer: String = "  Esc to cancel (review-ready)",
                   cursorOffset: Int = 1, expected: Int) -> ReviewFrame {
            let rows = upper + [rule] + body + [rule, footer]
            let top = 35 - rows.count
            return ReviewFrame(name, rows, top: top, row: top + cursorOffset, column: 8, expected: expected)
        }
        let menu = [title, "❯ 1. F1 help", "  2. F2 clear"]
        try await exerciseFrames([
            scene("lower-menu-with-title-no-cancel", body: menu, footer: "  review-ready", expected: 11),
            scene("titled-footer-is-not-an-editor", body: [title, "  reference", "❯ example prompt"],
                  footer: "  review-ready", cursorOffset: 8, expected: 0),
            scene("version-number-in-prose", body: [title, "  2.0 release notes", "  shortcuts"], expected: 0),
            scene("inline-number-in-prose", body: [title, "  See 2. Help", "  shortcuts"], expected: 0),
        ], logRows: true)
    }

    @Test("权限菜单附带的只读命令示例与编号步骤不钉", .serialized, arguments: [
        ("readonly-help-literal-prompt", "❯ /help", true),
        ("readonly-help-first-step", "  1. Restart the shell after installing an update.", true),
        ("readonly-help-prefixed-prompt-control", "  Example command: ❯ /help", true),
        ("readonly-help-unboxed-prompt", "❯ /help", false),
        ("version-label-in-readonly-help", "  v2.1 is the tutorial version", true),
        ("inline-step-in-readonly-help", "  Before step 1. do x, save your draft", true),
    ])
    func readOnlyHelpBelowPermissionMenu(name: String, example: String, boxed: Bool) async throws {
        let rule = Self.reviewRule
        let rows = ["Permission request (select an action)", rule, "❯ 1. Allow for this session", "  2. Deny", rule,
                    "Read-only help follows", rule, "  Read-only documentation excerpt",
                    "  This example illustrates terminal syntax", example, "  End of documentation excerpt",
                    boxed ? rule : "  End of read-only help", "  Esc to cancel (review-ready)"]
        try await exerciseFrames([ReviewFrame(name, rows, top: 22, row: 24, column: 2, expected: 0)], logRows: true)
    }

    private static var helpTitle: String {
        String(repeating: "─", count: 41) + " Example from a terminal help page " + String(repeating: "─", count: 38)
    }

    @Test("贴底帮助示例的裸提示符和下方 shell 等待行不钉")
    func helpWithShellPrompt() async throws {
        try await exerciseFrames([
            ReviewFrame("help followed by shell prompt", [Self.helpTitle, "❯", Self.reviewRule, "review-ready $"],
                        top: 31, row: 34, column: 14, expected: 0),
        ], logRows: true)
    }

    @Test("帮助正文末尾一行空白、光标落在框下正文时不钉")
    func helpWithTrailingText() async throws {
        let lines = [Self.helpTitle, "❯ example in terminal documentation", Self.reviewRule,
                     "  transcript excerpt", "end of text (review-ready)", ""]
        try await exerciseFrames([
            ReviewFrame("help followed by plain text", lines, top: 29, row: 33, column: 2, expected: 0)
        ], logRows: true)
    }

    private struct ReviewFrame {
        let name: String
        let lines: [String]
        let top: Int
        let row: Int
        let column: Int
        let visible: Bool
        let expected: Int

        init(_ name: String, _ lines: [String], top: Int, row: Int, column: Int, visible: Bool = true, expected: Int) {
            self.name = name
            self.lines = lines
            self.top = top
            self.row = row
            self.column = column
            self.visible = visible
            self.expected = expected
        }

        var bytes: Data {
            var out = "\u{1b}[0m\u{1b}[2J\u{1b}[H"
            for (offset, text) in lines.enumerated() {
                out += "\u{1b}[\(top + offset + 1);1H" + text
            }
            out += visible ? "\u{1b}[?25h" : "\u{1b}[?25l"
            out += "\u{1b}[\(row + 1);\(column + 1)H"
            return Data(out.utf8)
        }
    }

    private func exerciseFrames(_ frames: [ReviewFrame], logRows: Bool = false,
                                viewport: ReviewViewport = PinnedComposerAppTests.wideViewport) async throws {
        _ = NSApplication.shared
        let harness = try IsolatedTmuxHarness(tmux: #require(installedTmux()))
        defer { harness.cleanup() }
        let scene = harness.dir.appendingPathComponent("scene")
        let log = harness.dir.appendingPathComponent("input")
        let script = harness.dir.appendingPathComponent("repaint.py")
        try Self.repaintFixture.write(to: script, atomically: true, encoding: .utf8)
        let (rc, _) = try harness.runTmux([
            "-f", "/dev/null", "new-session", "-d", "-s", "review", "-x", String(viewport.width), "-y", String(viewport.height),
            "/usr/bin/python3", script.path, scene.path, log.path,
        ])
        try #require(rc == 0)
        let bounds = NSRect(origin: .zero, size: viewport.hostSize)
        let window = NSWindow(contentRect: bounds, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: harness.env, key: "review", name: "review", frame: bounds)
        window.contentView = tab
        defer { tab.closeTab(); window.contentView = nil }
        let term = try #require(tab.terminalView as? TmuxTerminalView)
        let overlay = term.pinnedComposerOverlay
        overlay.reduceMotion = { true }
        let monitor = term.scrollMonitor()
        let sign = try scrollUpSign()
        func wheel(_ lines: Int32) throws {
            try #require(monitor(try scrollEvent(in: window, at: term, lines: sign * lines)) == nil)
        }
        func wait(_ phase: String, for condition: () -> Bool) async throws {
            let deadline = ContinuousClock.now + .seconds(4)
            while !condition() {
                try #require(ContinuousClock.now < deadline, Comment(rawValue: phase))
                try await Task.sleep(for: .milliseconds(25))
            }
        }
        let warmRule = String(repeating: "─", count: viewport.width)
        for (index, frame) in frames.enumerated() {
            // Establish a rendered frame before each target. An initially hidden overlay
            // cannot satisfy a rejection while its asynchronous capture is still pending.
            let marker = "warm \(index)"
            let warm = ReviewFrame(marker, [warmRule, "❯ " + marker, warmRule],
                                   top: viewport.height - 3, row: viewport.height - 2, column: 2, expected: 3)
            try warm.bytes.write(to: scene, options: .atomic)
            try await wait(marker) { term.visibleRowsText(0..<term.terminalDimensions.rows).contains { $0.contains(marker) } }
            try wheel(6)
            try await wait("warm overlay") { overlay.currentRegion?.plainLines.contains("❯ " + marker) == true }
            try frame.bytes.write(to: scene, options: .atomic)
            let plain = frame.lines.map(PinnedComposerDetector.stripANSI)
            try await wait(frame.name + " sampled") {
                guard let snap = TmuxBridge.captureLivePane(harness.env, key: "review"),
                      snap.cursorRow == frame.row else { return false }
                let live = snap.ansiLines.map(PinnedComposerDetector.stripANSI)
                let end = frame.top + plain.count
                return live.count >= end && live[frame.top..<end].elementsEqual(plain)
            }
            try wheel(1)
            let snapshot = try #require(TmuxBridge.captureLivePane(harness.env, key: "review"))
            try #require(snapshot.paneWidth == viewport.width && snapshot.paneHeight == viewport.height)
            try #require(snapshot.inMode && !snapshot.alternateOn && snapshot.cursorRow == frame.row)
            let expected = Array(plain.prefix(frame.expected))
            do {
                defer {
                    if logRows {
                        print("\(frame.name) expected=\(expected.count) actual=\(overlay.currentRegion?.rowCount ?? 0)")
                    }
                }
                try await wait(frame.name + " expected rows=\(frame.expected)") {
                    (overlay.currentRegion?.plainLines ?? []) == expected && overlay.isPinnedVisible == !expected.isEmpty
                }
            }
            try wheel(-40)
            try await wait("back to live") { !harness.paneMode(session: "review").inMode && !overlay.isPinnedVisible }
        }
        #expect(try Data(contentsOf: log).isEmpty)
    }

    private static let repaintFixture = #"""
    import os, select, sys, tty
    from pathlib import Path
    tty.setraw(0)
    scene, log = map(Path, sys.argv[1:])
    sys.stdout.write("history\r\n" * 80)
    sys.stdout.flush()
    painted = None
    with log.open("wb", buffering=0) as received:
        while True:
            if scene.exists():
                data = scene.read_bytes()
                if data != painted:
                    sys.stdout.buffer.write(data)
                    sys.stdout.flush()
                    painted = data
            if select.select([0], [], [], 0.04)[0]:
                received.write(os.read(0, 4096))
    """#
}
