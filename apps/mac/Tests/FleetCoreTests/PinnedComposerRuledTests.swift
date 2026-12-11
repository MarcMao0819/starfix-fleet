import Foundation
import Testing
@testable import FleetCore

struct PinnedComposerRuledTests {
    private let rule = String(repeating: "─", count: 93)

    @Test("93 列带色输入框的底栏与高度矩阵", arguments: [20, 30, 44], [0, 1, 2, 3, 4, 5, 6, 7, 8])
    func footerMatrix(height: Int, footerCount: Int) throws {
        let grayRule = "\u{1b}[38;5;244m" + rule
        let frame = [grayRule, "\u{1b}[39m❯\u{a0}\u{1b}[0m", grayRule]
        let footers = (0..<footerCount).map { "  \u{1b}[34mcustom status \($0)\u{1b}[0m" }
        let tail = frame + footers + [""]
        let screen = Array(repeating: "history", count: height - tail.count) + tail
        let expected = tail.count * 10 > height * 4 ? frame : tail
        for cursor: Int? in [nil, height - tail.count + 1] {
            let region = try #require(PinnedComposerDetector.detect(
                ansiLines: screen, paneHeight: height, paneWidth: 93, cursorRow: cursor
            ))
            #expect(region.ansiLines == expected)
            #expect(region.startRow == height - tail.count)
            #expect(region.paneHeight == height)
        }
    }

    @Test("自定义底栏可有分隔线，扫描按窗高设限，不复活历史输入框或权限菜单")
    func boundedCustomFooters() {
        let frame = [rule, "❯ live", rule]
        let footers = ["arbitrary", rule, "one", "two", "three", "four"]
        let prefix = Array(repeating: "history", count: 21)
        let screen = prefix + frame + footers
        let live = PinnedComposerDetector.detect(ansiLines: screen, cursorRow: 22)
        #expect(live?.plainLines == frame + footers)
        #expect(PinnedComposerDetector.detect(ansiLines: screen, cursorRow: 29) == nil)
        #expect(PinnedComposerDetector.detect(ansiLines: screen) == nil)
        // At a fixed height, measure every physical footer row, including an empty row
        // and a decorative separator. Exactly 40% is allowed; one more row is not.
        for height in [20, 30, 44] {
            let limit = height * 4 / 10
            for count in 0...(limit + 1) {
                let custom = (0..<count).map { $0 == 2 && $0 + 1 < count ? "" : "custom \($0)" }
                let top = height - frame.count - count
                let lines = Array(repeating: "history", count: top) + frame + custom
                let found = PinnedComposerDetector.detect(ansiLines: lines, cursorRow: top + 1)
                if count > limit {
                    #expect(found == nil)
                } else {
                    #expect(found?.plainLines == (frame.count + count <= limit ? frame + custom : frame))
                }
            }
        }
        for body in [["> quote"], ["› prompt"], ["-----"], ["❯ 1. Yes", "  2. No"]] {
            let menu = prefix + [rule] + body + [rule] + footers
            #expect(PinnedComposerDetector.detect(ansiLines: menu, cursorRow: 22) == nil)
        }
    }

    @Test("只钉双横线框时仍受 40% 上限约束")
    func compactHeightLimit() {
        for bodyRows in [6, 7] {
            let frame = [rule, "❯ draft"] + Array(repeating: "  continued", count: bodyRows - 1) + [rule]
            let tail = frame + ["  footer", ""]
            let screen = Array(repeating: "history", count: 20 - tail.count) + tail
            let region = PinnedComposerDetector.detect(ansiLines: screen, cursorRow: 20 - tail.count + 1)
            #expect(region?.plainLines == (bodyRows == 6 ? frame : nil))
        }
    }

    @Test("长尾空只接受同一活屏完整双横线框内的光标")
    func resizedLiveCursor() throws {
        let frame = [rule, "❯ draft", "  continuation", rule, "  footer"]
        let screen = Array(repeating: "history", count: 10) + frame + Array(repeating: "", count: 16)
        func sample(_ row: Int?, _ col: Int? = 2, _ visible: Bool? = true) -> PinnedComposerRegion? {
            PinnedComposerDetector.detect(livePane: TmuxLivePaneSnapshot(
                inMode: true, alternateOn: false, paneHeight: screen.count, paneWidth: 93, bottomStatusRows: 1,
                ansiLines: screen, cursorRow: row, cursorColumn: col, cursorVisible: visible
            ))
        }
        for cursor in [11, 12] {
            let region = try #require(sample(cursor))
            #expect(region.startRow == 10)
            #expect(region.paneHeight == screen.count)
            #expect(region.plainLines == frame)
        }
        #expect(sample(11, nil) == nil)
        #expect(sample(11, 2, nil) == nil)
        #expect(sample(11, 2, false) == nil)
        #expect(PinnedComposerDetector.detect(ansiLines: screen, cursorRow: 11) == nil)
        for cursor: Int? in [nil, -1, 9, 10, 13, 14, 20, screen.count] {
            #expect(sample(cursor) == nil)
            #expect(PinnedComposerDetector.detect(ansiLines: screen, cursorRow: cursor) == nil)
        }
    }

    @Test("隐藏终端光标仅接受插入点上单格反显，兼容中英文与组合字符")
    func paintedInsertionPoint() {
        let reverse = "\u{1b}[7m"
        let normal = "\u{1b}[0m"
        let prefix = "❯ 中文e\u{301}🙂"
        for (highlight, column, expected) in [(" ", 9, true), ("z", 9, true), ("  ", 9, false), (" ", 8, false)] {
            let lines = [rule, prefix + reverse + highlight + normal, rule] + Array(repeating: "", count: 20)
            let pane = TmuxLivePaneSnapshot(inMode: true, alternateOn: false, paneHeight: lines.count,
                                            paneWidth: 93, bottomStatusRows: 1, ansiLines: lines,
                                            cursorRow: 1, cursorColumn: column, cursorVisible: false)
            #expect((PinnedComposerDetector.detect(livePane: pane) != nil) == expected)
        }
    }

    @Test("输出时颜色控制不打断单格反显，也不能把颜色数值当反显标志")
    func streamingInsertionPoint() {
        // These pairs and coordinates are from the first partially numbered
        // response frame at each size. Preserve the last occupied status row.
        for (width, height, top, y) in [(114, 35, 30, 31), (93, 44, 28, 29)] {
            let edge = "\u{1b}[38;5;244m" + String(repeating: "─", count: width)
            for (cell, expected) in [
                ("\u{1b}[7m\u{1b}[39m \u{1b}[0m", true),
                ("\u{1b}[7;39m \u{1b}[27m", true),
                ("\u{1b}[7m\u{1b}[38;5;0m \u{1b}[m", true),
                ("\u{1b}[7m\u{1b}[39m  \u{1b}[0m", false),
                ("\u{1b}[7m\u{1b}[27m \u{1b}[0m", false),
                ("\u{1b}[38;2;7;0;0m \u{1b}[0m", false),
            ] {
                let prompt = "\u{1b}[38;5;246m❯\u{a0}" + cell
                var rows = Array(repeating: "", count: height)
                rows.replaceSubrange(top...top + 3, with: [edge, prompt, edge, "  status"])
                let pane = TmuxLivePaneSnapshot(inMode: true, alternateOn: false, paneHeight: height, paneWidth: width,
                                                bottomStatusRows: 1, ansiLines: rows, cursorRow: y,
                                                cursorColumn: 2, cursorVisible: false)
                let region = PinnedComposerDetector.detect(livePane: pane)
                #expect(region?.rowCount == (expected ? (height == 35 ? 5 : 4) : nil))
                if expected { #expect(region?.ansiLines[1] == prompt) }
            }
        }
    }

    @Test("隔离真 Claude 的空闲、跨尺寸空闲和折行草稿保留单格反显插入点")
    func measuredNormalScreenFrames() throws {
        struct Sample: Decodable {
            let name: String
            let width, height, start, x, y: Int
            let cursorVisible: Bool
            let frame: [String]
        }
        let file = try #require(Bundle.module.url(forResource: "claude-composers", withExtension: "json"))
        let samples = try JSONDecoder().decode([Sample].self, from: Data(contentsOf: file))
        #expect(samples.map(\.name) == ["idle", "resized", "multiline"])
        for (sample, count) in zip(samples, [4, 4, 5]) {
            var screen = Array(repeating: "", count: sample.height)
            screen.replaceSubrange(sample.start..<(sample.start + sample.frame.count), with: sample.frame)
            func detect() -> PinnedComposerRegion? {
                PinnedComposerDetector.detect(livePane: TmuxLivePaneSnapshot(
                    inMode: true, alternateOn: false, paneHeight: sample.height, paneWidth: sample.width,
                    bottomStatusRows: 0, ansiLines: screen, cursorRow: sample.y, cursorColumn: sample.x,
                    cursorVisible: sample.cursorVisible
                ))
            }
            let region = try #require(detect())
            #expect(!sample.cursorVisible)
            #expect(region.rowCount == count)
            #expect(region.startRow == sample.start)
            #expect(region.ansiLines == sample.frame)
            screen[sample.y] = screen[sample.y].replacingOccurrences(of: "\u{1b}[7m", with: "")
            #expect(detect() == nil)
        }
    }

    @Test("贴底和长尾空的完整双横线框均须有同批编辑证据")
    func attachedFrameBoundary() {
        for prompt in ["❯", "❯\u{a0}", "❯\u{a0}draft"] {
            for tail in 0...4 {
                let frame = [rule, prompt, rule, "any footer"]
                let top = 30 - frame.count - tail
                let lines = Array(repeating: "output", count: top) + frame + Array(repeating: "", count: tail)
                func detect(row: Int?, column: Int?, visible: Bool?) -> PinnedComposerRegion? {
                    PinnedComposerDetector.detect(livePane: TmuxLivePaneSnapshot(
                        inMode: true, alternateOn: false, paneHeight: lines.count, paneWidth: 93,
                        bottomStatusRows: 1, ansiLines: lines, cursorRow: row, cursorColumn: column, cursorVisible: visible
                    ))
                }
                for row: Int? in [nil, 0, lines.count - 1] {
                    #expect(detect(row: row, column: 2, visible: true) == nil)
                }
                #expect(detect(row: top + 1, column: nil, visible: nil) == nil)
                #expect(detect(row: top + 1, column: 2, visible: false) == nil)
                #expect(detect(row: top + 1, column: 2, visible: true)?.rowCount == (tail <= 3 ? 4 + tail : 4))
            }
        }
    }

    @Test("恢复终端提示符后，贴底引用和分隔线不随尾空复活")
    func attachedTranscript() {
        for prompt in ["❯ example in plain transcript", "> quote", "› example"] {
            for padding in 0...3 {
                let frame = [rule, prompt, rule, "shell $"]
                let lines = Array(repeating: "", count: 30 - frame.count - padding)
                    + frame + Array(repeating: "", count: padding)
                let snap = TmuxLivePaneSnapshot(inMode: true, alternateOn: false, paneHeight: lines.count,
                                                paneWidth: 93, bottomStatusRows: 1, ansiLines: lines)
                #expect(PinnedComposerDetector.detect(livePane: snap) == nil)
            }
        }
    }

    @Test("长尾空不放行引用、菜单、普通横线、单横线、方框或 opencode")
    func rejectsOtherFloatingFrames() {
        for rows in [
            [rule, "> quote", rule], [rule, "› draft", rule],
            [rule, "Do you want to proceed?", "❯ 1. Yes", "  2. No", rule],
            [rule, "", rule], [rule, "❯ draft"],
            ["╭" + rule + "╮", "│ ❯ draft │", "╰" + rule + "╯"],
            ["┃ draft", "┃  Build · demo", "ctrl+p commands"],
        ] {
            let screen = rows + Array(repeating: "", count: 20)
            #expect(PinnedComposerDetector.detect(ansiLines: screen, cursorRow: 1) == nil)
        }
    }

    @Test("正文双横线夹 ❯ 或 > 的段落、表格与分隔线都不钉")
    func rejectsTranscriptArtAtBottom() {
        let history = Array(repeating: "history", count: 18)
        for content in [
            [rule, "❯ an example in the transcript", rule],
            [rule, "> quoted output", rule, "more output"],
            [rule, "❯ prose", rule, "  indented continuation"],
            ["┌" + rule + "┐", "│ Item │ Value │", "└" + rule + "┘"],
            ["╭" + rule + "╮", "│ ❯ item │ total │", "╰" + rule + "╯"],
            ["┌" + rule + "┐", "│ only a table heading │", "└" + rule + "┘"],
            [rule, rule, "output", rule],
        ] {
            let lines = history + content
            for cursor: Int? in [nil, lines.count - 1] {
                #expect(PinnedComposerDetector.detect(ansiLines: lines, cursorRow: cursor) == nil)
            }
        }
    }

    @Test("中部旧框残影与长尾空中的完整仿框不能借用历史光标")
    func rejectsStaleFrameAndPinsOnlyCurrentEditor() throws {
        let frame = ["\u{1b}[90m" + rule, "\u{1b}[39m❯\u{a0}old draft", "\u{1b}[90m" + rule]
        let prefix = Array(repeating: "earlier output", count: 12)
        let old = prefix + frame + ["  custom footer", "  mode"]
        let stale = old + Array(repeating: "", count: 18)
        for cursor: Int? in [nil, 3, old.count - 1, stale.count - 1] {
            #expect(PinnedComposerDetector.detect(ansiLines: stale, cursorRow: cursor) == nil)
        }
        // A byte-identical old ANSI frame must not be accepted by the live host when
        // cursor metadata is missing or belongs to a footer instead of the editor.
        for cursor: Int? in [nil, old.count - 1, 0] {
            let snap = TmuxLivePaneSnapshot(inMode: true, alternateOn: false, paneHeight: old.count,
                                            paneWidth: 93, bottomStatusRows: 1, ansiLines: old, cursorRow: cursor)
            #expect(PinnedComposerDetector.detect(livePane: snap) == nil)
        }
        let resumed = old + ["later output", "new shell prompt"]
        #expect(PinnedComposerDetector.detect(ansiLines: resumed) == nil)
        #expect(PinnedComposerDetector.detect(ansiLines: resumed, cursorRow: resumed.count - 1) == nil)
        let current = resumed + [rule, "❯ current draft", rule]
        let actual = try #require(PinnedComposerDetector.detect(ansiLines: current, cursorRow: current.count - 2))
        #expect(actual.startRow == resumed.count)
        #expect(actual.plainLines == [rule, "❯ current draft", rule])
    }

    @Test("只有完整普通屏采样才采用有效的活屏光标行")
    func parsesLiveCursor() {
        let body = "\nfirst\n\nlast\n"
        for flag in ["0", "1", "bad"] {
            let snap = TmuxBridge.parseLivePaneOutput("1|0|3|93|on|bottom|1|" + flag + "|92" + body)
            #expect(snap?.cursorColumn == 92)
            #expect(snap?.cursorVisible == ["0": false, "1": true][flag])
        }
        #expect(TmuxBridge.parseLivePaneOutput("1|0|3|93|on|bottom|1|1|93" + body)?.cursorColumn == nil)
        for field in ["", "|", "|bad", "|-1", "|3"] {
            #expect(TmuxBridge.parseLivePaneOutput("1|0|3|93|on|bottom" + field + body)?.cursorRow == nil)
        }
        #expect(TmuxBridge.parseLivePaneOutput("1|0|3|93|on|bottom|1" + body)?.cursorRow == 1)
        #expect(TmuxBridge.parseLivePaneOutput("1|1|3|93|on|bottom|1" + body)?.cursorRow == nil)
        #expect(TmuxBridge.parseLivePaneOutput("1|0|2|93|on|bottom|1" + body)?.cursorRow == nil)
        #expect(TmuxBridge.parseLivePaneOutput("1|0|4|93|on|bottom|1" + body)?.cursorRow == nil)
    }

    @Test("普通屏无模式图标的 7、8、10 行底栏与搜索上限", arguments: [
        (30, 7, 11), (30, 8, 12), (30, 10, 3), (30, 12, 3), (30, 13, 0),
        (44, 7, 11), (44, 8, 12), (44, 10, 14), (44, 17, 3), (44, 18, 0),
    ])
    func iconFreeLiveFooters(height: Int, footers: Int, expectedRows: Int) throws {
        let frame = [rule, "❯ draft", rule]
        let tail = frame + (1...footers).map { "custom row \($0)" } + [""]
        let top = height - tail.count
        var ansiLines = Array(repeating: "history", count: top) + tail
        // The caret overlays the first draft character. The expected plain frame stays byte-identical.
        ansiLines[top + 1] = "❯ \u{1b}[7md\u{1b}[0mraft"
        let pane = TmuxLivePaneSnapshot(
            inMode: true, alternateOn: false, paneHeight: height, paneWidth: 93, bottomStatusRows: 1,
            ansiLines: ansiLines, cursorRow: top + 1, cursorColumn: 2, cursorVisible: false
        )
        let region = PinnedComposerDetector.detect(livePane: pane)
        if expectedRows == 0 {
            #expect(region == nil)
        } else {
            let pinned = try #require(region)
            #expect(pinned.startRow == top)
            #expect(pinned.plainLines == Array(tail.prefix(expectedRows)))
        }
    }
}
