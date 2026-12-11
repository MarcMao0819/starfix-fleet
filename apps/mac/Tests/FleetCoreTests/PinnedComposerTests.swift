import Foundation
import Testing
@testable import FleetCore

@Suite("输入框识别与活屏抓取")
struct PinnedComposerTests {
    @Test("识别 Claude 圆角和直角方框输入框并保留底栏")
    func detectsClaudeBoxedComposers() throws {
        var rounded: [String] = (1...18).map { "Assistant line \($0)" }
        let top = "╭" + String(repeating: "─", count: 78) + "╮"
        let body = "│ ❯ 请帮我检查最近的提交记录" + String(repeating: " ", count: 50) + "│"
        let bottom = "╰" + String(repeating: "─", count: 78) + "╯"
        let footer = "  ? for shortcuts · normal"
        rounded.append(contentsOf: [top, body, bottom, footer])

        let region = try #require(PinnedComposerDetector.detect(ansiLines: rounded, paneHeight: 22, paneWidth: 80))
        #expect(region.style == .claude)
        #expect(region.startRow == 18)
        #expect(region.rowCount == 4)
        #expect(region.plainLines == [top, body, bottom, footer])

        var square: [String] = (1...16).map { "History line \($0)" }
        let sqTop = "┌" + String(repeating: "─", count: 78) + "┐"
        let sqBody1 = "│ > first line" + String(repeating: " ", count: 65) + "│"
        let sqBody2 = "│   second line" + String(repeating: " ", count: 64) + "│"
        let sqBottom = "└" + String(repeating: "─", count: 78) + "┘"
        let sqFooter = "  ? for shortcuts"
        square.append(contentsOf: [sqTop, sqBody1, sqBody2, sqBottom, sqFooter, ""])

        let sqRegion = try #require(PinnedComposerDetector.detect(ansiLines: square, paneHeight: 22, paneWidth: 80))
        #expect(sqRegion.style == .claude)
        #expect(sqRegion.startRow == 16)
        #expect(sqRegion.rowCount == 6)
        #expect(sqRegion.plainLines.last == "")
    }

    @Test("识别 Claude 2.1.x 横线输入框并延续截断点前的 SGR 颜色")
    func detectsClaudeRuledComposerAndLeadingSGR() throws {
        let rule = String(repeating: "─", count: 80)
        var lines: [String] = (1...19).map { "Output line \($0)" }
        lines[18] = "\u{1b}[38;5;244mLast conversation line without reset"
        lines.append(contentsOf: [
            rule,
            "\u{1b}[39m❯\u{00a0}draft message with color",
            "\u{1b}[38;5;244m" + rule,
            "\u{1b}[39m  ⏸ manual mode on · ? for shortcuts\u{1b}[0m",
        ])

        let region = try #require(PinnedComposerDetector.detect(ansiLines: lines, paneHeight: 23, paneWidth: 80))
        #expect(region.style == .claude)
        #expect(region.startRow == 19)
        #expect(region.rowCount == 4)
        #expect(region.leadingSGR == "\u{1b}[38;5;244m")
        #expect(region.plainLines[0] == rule)
        #expect(region.plainLines[1] == "❯\u{00a0}draft message with color")
        #expect(region.plainLines[3] == "  ⏸ manual mode on · ? for shortcuts")

        // 上横线带简短标签也能识别。
        var labeled = (1...19).map { "Row \($0)" }
        let labeledTop = String(repeating: "─", count: 28) + " Claude " + String(repeating: "─", count: 28)
        let bottomRule = String(repeating: "─", count: 64)
        labeled.append(contentsOf: [labeledTop, "❯ check build", bottomRule, "  ? for shortcuts"])
        let labeledRegion = try #require(PinnedComposerDetector.detect(ansiLines: labeled, paneHeight: 23, paneWidth: 64, cursorRow: 20))
        #expect(labeledRegion.style == .claude)
        #expect(labeledRegion.startRow == 19)
    }

    @Test("两道横线夹一句 > 或 › 不出叠层")
    func rejectsDoubleRuleWrappingGreaterThanOrAngleQuote() throws {
        let rule = String(repeating: "─", count: 80)
        let prefix = (1...18).map { "Output line \($0)" }

        for falsePrompt in [
            "> markdown blockquote inside two rules",
            ">",
            "› single right-pointing angle quote",
            "›\u{00a0}quoted continuation",
        ] {
            let lines = prefix + [rule, falsePrompt, rule, "  footer note"]
            #expect(PinnedComposerDetector.detect(ansiLines: lines, paneHeight: 22, paneWidth: 80) == nil)
        }

        // 同结构改为真正的 Claude 2.1.x `❯` 提示符仍可识别。
        let realClaude = prefix + [rule, "❯ actual draft prompt", rule, "  ? for shortcuts"]
        let matched = try #require(PinnedComposerDetector.detect(ansiLines: realClaude, paneHeight: 22, paneWidth: 80, cursorRow: 19))
        #expect(matched.style == .claude)
        #expect(matched.startRow == 18)
        #expect(matched.rowCount == 4)
    }

    @Test("识别 opencode mini 与 full 两种输入框样式")
    func detectsOpencodeComposers() throws {
        // opencode mini（普通屏）：竖条输入槽 + 空行 + Build 底栏。
        var mini = (1...19).map { "Message \($0)" }
        mini.append(contentsOf: [
            "\u{1b}[48;5;236m┃ Ask anything, / for commands, @ for context\u{1b}[0m",
            "\u{1b}[48;5;236m┃ second draft line\u{1b}[0m",
            "",
            "  Build · model-x · ctrl+p menu",
        ])
        let miniRegion = try #require(PinnedComposerDetector.detect(ansiLines: mini, paneHeight: 23, paneWidth: 80))
        #expect(miniRegion.style == .opencode)
        #expect(miniRegion.startRow == 19)
        #expect(miniRegion.rowCount == 4)
        #expect(miniRegion.plainLines.first?.hasPrefix("┃ Ask anything") == true)

        // opencode full：多行竖条槽 + ╹▀▀▀ 底边 + 快捷键提示 + 版本号。
        var full = (1...17).map { "Log \($0)" }
        full.append(contentsOf: [
            "  ┃",
            "  ┃  Explain the terminal scroll flow",
            "  ┃",
            "  ┃  Build · model-y",
            "  ╹" + String(repeating: "▀", count: 60),
            "                  shift+tab agents  ctrl+p commands",
            "                                              2.2.6",
        ])
        let fullRegion = try #require(PinnedComposerDetector.detect(ansiLines: full, paneHeight: 24, paneWidth: 80))
        #expect(fullRegion.style == .opencode)
        #expect(fullRegion.startRow == 17)
        #expect(fullRegion.rowCount == 7)
    }

    @Test("无框、确认弹框、离底太远或超过 40% 高度时不出叠层")
    func rejectsMissingTooTallOrNonBottomComposers() {
        // 纯输出无输入框。
        let plain = (1...24).map { "build log line \($0)" }
        #expect(PinnedComposerDetector.detect(ansiLines: plain, paneHeight: 24, paneWidth: 80) == nil)

        // 单独竖条没有 opencode 底栏锚点，不应误判。
        var strayGutter = (1...21).map { "line \($0)" }
        strayGutter.append(contentsOf: ["┃ quoted line 1", "┃ quoted line 2", "plain tail"])
        #expect(PinnedComposerDetector.detect(ansiLines: strayGutter, paneHeight: 24, paneWidth: 80) == nil)

        // 权限确认弹框（无底横线、首行非 ❯），不应误判。
        var dialog = (1...14).map { "history \($0)" }
        dialog.append(contentsOf: [
            String(repeating: "─", count: 80),
            " Bash command",
            " Do you want to proceed?",
            " ❯ 1. Yes",
            "   2. No",
            "",
            " Esc to cancel",
        ])
        #expect(PinnedComposerDetector.detect(ansiLines: dialog, paneHeight: 21, paneWidth: 80) == nil)

        // 尾随空行超过 3 行（输入框不在底部），不钉。
        var floating = (1...12).map { "chat \($0)" }
        floating.append(contentsOf: [
            "╭" + String(repeating: "─", count: 78) + "╮",
            "│ ❯ floating box" + String(repeating: " ", count: 63) + "│",
            "╰" + String(repeating: "─", count: 78) + "╯",
            "", "", "", "",
        ])
        #expect(PinnedComposerDetector.detect(ansiLines: floating, paneHeight: 19, paneWidth: 80) == nil)

        // 框太高：20 行终端里占 9 行（45% > 40%）→ nil；占 8 行（40%）→ 命中。
        let top = "╭" + String(repeating: "─", count: 78) + "╮"
        let body = "│ line" + String(repeating: " ", count: 73) + "│"
        let bottom = "╰" + String(repeating: "─", count: 78) + "╯"
        let footer = "  ? for shortcuts"
        let promptBody = "│ ❯ draft" + String(repeating: " ", count: 70) + "│"

        let tooTall = Array(repeating: "chat", count: 11) + [top, promptBody] + Array(repeating: body, count: 5) + [bottom, footer]
        #expect(tooTall.count == 20)
        #expect(PinnedComposerDetector.detect(ansiLines: tooTall, paneHeight: 20, paneWidth: 80) == nil)

        let exactLimit = Array(repeating: "chat", count: 12) + [top, promptBody] + Array(repeating: body, count: 4) + [bottom, footer]
        #expect(exactLimit.count == 20)
        let exact = PinnedComposerDetector.detect(ansiLines: exactLimit, paneHeight: 20, paneWidth: 80)
        #expect(exact?.rowCount == 8)
    }

    @Test("活屏抓取命令只读且不碰全局选项，解析保留空行和底部状态栏行数")
    func captureArgumentsAndParsing() throws {
        let dir = URL(fileURLWithPath: "/tmp/pin-args-\(ProcessInfo.processInfo.processIdentifier)")
        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": dir.path,
            "FLEET_TMUX": "/opt/homebrew/bin/tmux",
            "FLEET_TMUX_SOCKET": dir.appendingPathComponent("iso.sock").path,
        ])
        let args = TmuxBridge.captureLivePaneArguments(env, key: "demo")
        #expect(args.contains("-S"))
        #expect(args.contains("display-message"))
        #expect(args.contains("capture-pane"))
        #expect(args.contains("-e"))
        #expect(args.contains("=demo:"))
        #expect(!args.contains("-L"))
        #expect(!args.contains("-g"))
        #expect(!args.contains("-s"))
        #expect(!args.contains("set-option"))
        #expect(!args.contains("bind-key"))
        #expect(!args.contains("copy-command"))
        #expect(!args.contains("send-keys"))

        // 底部状态栏 on -> 1 行，保留中间和尾部空行。
        let rawBottom = "1|0|5|80|on|bottom\nline 0\n\nline 2\nline 3\n\n"
        let snapBottom = try #require(TmuxBridge.parseLivePaneOutput(rawBottom))
        #expect(snapBottom.inMode)
        #expect(!snapBottom.alternateOn)
        #expect(snapBottom.paneHeight == 5)
        #expect(snapBottom.paneWidth == 80)
        #expect(snapBottom.bottomStatusRows == 1)
        #expect(snapBottom.ansiLines == ["line 0", "", "line 2", "line 3", ""])

        // 顶部状态栏或关闭状态栏 -> bottomStatusRows == 0；双行底栏 -> 2。
        let snapTop = try #require(TmuxBridge.parseLivePaneOutput("0|1|24|80|on|top\nrow\n"))
        #expect(!snapTop.inMode)
        #expect(snapTop.alternateOn)
        #expect(snapTop.bottomStatusRows == 0)

        let snapTwo = try #require(TmuxBridge.parseLivePaneOutput("1|0|24|80|2|bottom\nrow\n"))
        #expect(snapTwo.bottomStatusRows == 2)

        let snapOff = try #require(TmuxBridge.parseLivePaneOutput("1|0|24|80|off|bottom\nrow\n"))
        #expect(snapOff.bottomStatusRows == 0)
    }

    @Test("抓活屏超时会终止慢进程并返回失败")
    func captureLivePaneTimesOutAndTerminatesSlowProcess() throws {
        #expect(TmuxBridge.defaultCaptureLivePaneTimeout == 2.0)

        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("pin-timeout-core-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let pidFile = dir.appendingPathComponent("slow.pid")
        let hangFlag = dir.appendingPathComponent("hang.flag")
        defer {
            if let text = try? String(contentsOf: pidFile, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
               let pid = Int32(text)
            {
                _ = kill(pid, SIGKILL)
            }
            try? FileManager.default.removeItem(at: dir)
        }

        let fakeTmux = dir.appendingPathComponent("fake-tmux.sh")
        let script = """
        #!/bin/sh
        if [ -f "\(hangFlag.path)" ]; then
          printf '%s\\n' "$$" > "\(pidFile.path).tmp"
          mv "\(pidFile.path).tmp" "\(pidFile.path)"
          exec /bin/sleep 30
        fi
        printf '1|0|5|80|off|bottom\\nline 0\\nline 1\\nline 2\\nline 3\\nline 4\\n'
        """
        try script.write(to: fakeTmux, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeTmux.path)

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": dir.path,
            "FLEET_TMUX": fakeTmux.path,
            "FLEET_TMUX_SOCKET": dir.appendingPathComponent("iso.sock").path,
        ])

        // 快速返回路径正常拿到快照。
        let fastSnap = try #require(TmuxBridge.captureLivePane(env, key: "demo", timeout: 1.0))
        #expect(fastSnap.inMode)
        #expect(fastSnap.ansiLines.count == 5)

        // 慢进程超过注入的短超时即被终止，返回 nil 且不真等 30 秒。
        try "1".write(to: hangFlag, atomically: true, encoding: .utf8)
        let start = ContinuousClock().now
        let slowSnap = TmuxBridge.captureLivePane(env, key: "demo", timeout: 0.35)
        let elapsed = ContinuousClock().now - start

        #expect(slowSnap == nil)
        #expect(elapsed < .seconds(2))

        let pidText = try String(contentsOf: pidFile, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        let pid = try #require(Int32(pidText))
        let deadline = ContinuousClock().now + .milliseconds(500)
        while kill(pid, 0) == 0 && ContinuousClock().now < deadline {
            Thread.sleep(forTimeInterval: 0.02)
        }
        #expect(kill(pid, 0) != 0)
    }
}
