import Foundation

public enum PinnedComposerStyle: String, Equatable, Sendable {
    case claude
    case opencode
}

public struct PinnedComposerRegion: Equatable, Sendable {
    public let style: PinnedComposerStyle
    /// 0-based row index inside the live pane where the pinned composer begins.
    public let startRow: Int
    /// Total height (in rows) of the live pane used for height-ratio validation.
    public let paneHeight: Int
    /// Cumulative SGR sequence active immediately before `startRow`.
    public let leadingSGR: String
    /// Raw ANSI lines from `startRow` through the last pinned row.
    public let ansiLines: [String]
    /// Visible plain text lines (ANSI stripped), aligned 1:1 with `ansiLines`.
    public let plainLines: [String]

    public var rowCount: Int { ansiLines.count }

    public init(
        style: PinnedComposerStyle,
        startRow: Int,
        paneHeight: Int,
        leadingSGR: String,
        ansiLines: [String],
        plainLines: [String]
    ) {
        self.style = style
        self.startRow = startRow
        self.paneHeight = paneHeight
        self.leadingSGR = leadingSGR
        self.ansiLines = ansiLines
        self.plainLines = plainLines
    }
}

/// 从目标窗格的活屏行里识别底部的输入框区域（Claude 与 opencode 两套样式）。
/// 认不出、或要钉的行数超过终端高度的 40% 时返回 nil，退回 1060 行为。
public enum PinnedComposerDetector {
    /// 要钉的行数上限：不超过终端高度的 40%（`count * 10 <= height * 4`）。
    public static let maxHeightNumerator = 4
    public static let maxHeightDenominator = 10

    private enum MatchResult {
        case matched(style: PinnedComposerStyle, startRow: Int, bottomRule: Int? = nil, clippedEnd: Int? = nil)
        case notFound

        func containsLiveCursor(_ cursor: Int?) -> Bool {
            guard case .matched(_, let top, let bottom?, _) = self, let cursor else { return false }
            return top < cursor && cursor < bottom
        }
    }

    public static func detect(livePane pane: TmuxLivePaneSnapshot) -> PinnedComposerRegion? {
        guard pane.inMode, !pane.alternateOn else { return nil }
        return detect(ansiLines: pane.ansiLines, paneHeight: pane.paneHeight, paneWidth: pane.paneWidth,
                      cursorRow: pane.cursorRow, livePane: pane)
    }

    public static func detect(
        ansiLines: [String],
        paneHeight: Int? = nil,
        paneWidth: Int? = nil,
        cursorRow: Int? = nil
    ) -> PinnedComposerRegion? {
        detect(ansiLines: ansiLines, paneHeight: paneHeight, paneWidth: paneWidth,
               cursorRow: cursorRow, livePane: nil)
    }

    private static func detect(
        ansiLines: [String], paneHeight: Int?, paneWidth: Int?, cursorRow: Int?, livePane: TmuxLivePaneSnapshot?
    ) -> PinnedComposerRegion? {
        guard !ansiLines.isEmpty else { return nil }
        let totalRows = max(paneHeight ?? ansiLines.count, ansiLines.count)
        guard totalRows >= 5 else { return nil }

        let plainLines = ansiLines.map(stripANSI)
        guard let lastNonEmpty = plainLines.lastIndex(where: { !trimmed($0).isEmpty }) else {
            return nil
        }
        let trailingBlank = (plainLines.count - 1) - lastNonEmpty

        let inferredWidth = plainLines.map(visibleWidth).max() ?? 0
        let effectiveWidth = max(paneWidth ?? 0, inferredWidth, 20)

        let match: MatchResult
        let maxRows = totalRows * maxHeightNumerator / maxHeightDenominator
        let claudeMatch = detectClaude(ansiLines: ansiLines, livePane: livePane, plainLines: plainLines, lastNonEmpty: lastNonEmpty,
                                       effectiveWidth: effectiveWidth, maxFooterRows: maxRows, cursorRow: cursorRow)
        if case .matched = claudeMatch {
            match = claudeMatch
        } else {
            match = detectOpencode(plainLines: plainLines, lastNonEmpty: lastNonEmpty)
        }

        guard case .matched(let style, let startRow, let bottomRule, let clippedEnd) = match else { return nil }
        guard startRow >= 0, startRow < plainLines.count else { return nil }

        // The ordinary-screen match has already verified the live insertion point.
        // Archive matches, open frames, boxed composers and opencode must remain bottom-attached.
        guard trailingBlank <= 3 || (livePane != nil && bottomRule != nil) else { return nil }
        var endRow = clippedEnd ?? (trailingBlank > 3 ? lastNonEmpty : plainLines.count - 1)
        if endRow - startRow + 1 > maxRows, let bottomRule {
            endRow = bottomRule
        }
        let pinnedCount = endRow - startRow + 1
        guard pinnedCount >= 2, pinnedCount <= maxRows else { return nil }

        let slicedAnsi = Array(ansiLines[startRow...endRow])
        let slicedPlain = Array(plainLines[startRow...endRow])
        let leadingSGR = activeSGRPrefix(in: ansiLines[..<startRow])
        return PinnedComposerRegion(
            style: style,
            startRow: startRow,
            paneHeight: totalRows,
            leadingSGR: leadingSGR,
            ansiLines: slicedAnsi,
            plainLines: slicedPlain
        )
    }

    private static func hasEditingCaret(in frame: MatchResult, pane: TmuxLivePaneSnapshot?, lines: [String]) -> Bool {
        guard let pane, let row = pane.cursorRow, frame.containsLiveCursor(row),
              let column = pane.cursorColumn, let visible = pane.cursorVisible,
              column >= 2, column < pane.paneWidth,
              column <= max(2, cellWidth(lines[row])) else { return false }
        return visible || hasPaintedCaret(in: pane.ansiLines[row], at: column)
    }

    // Claude hides the terminal cursor and paints one inverse cell at the insertion point.
    // A reversed selection or a marker elsewhere on the line is not an editing caret.
    private static func hasPaintedCaret(in line: String, at column: Int) -> Bool {
        let runs = line.components(separatedBy: "\u{1b}[")
        guard runs.count > 1 else { return false }
        var x = cellWidth(runs[0])
        var inverseStart: Int?
        var inverseCharacters = 0
        for run in runs.dropFirst() {
            guard let end = run.firstIndex(of: "m") else { return false }
            let params = run[..<end].split(separator: ";", omittingEmptySubsequences: false)
            var inverted = inverseStart != nil
            var i = 0
            while i < params.count {
                let field = params[i]
                // Colon-form colors occupy one field. Semicolon-form colors carry
                // a palette index or RGB components, which are data, not SGR modes.
                if field.contains(":") {
                    i += 1
                    continue
                }
                guard let code = field.isEmpty ? 0 : Int(field) else { return false }
                switch code {
                case 0, 27: inverted = false
                case 7: inverted = true
                case 38, 48, 58:
                    guard i + 1 < params.count else { return false }
                    switch params[i + 1] {
                    case "5": i += 2
                    case "2": i += 4
                    default: return false
                    }
                    guard i < params.count else { return false }
                default: break
                }
                i += 1
            }
            if !inverted {
                if inverseStart == column, x == column + 1, inverseCharacters == 1 { return true }
                inverseStart = nil
            } else if inverseStart == nil {
                inverseStart = x
                inverseCharacters = 0
            }
            let text = run[run.index(after: end)...]
            guard !text.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else { return false }
            if inverted { inverseCharacters += text.count }
            x += cellWidth(String(text))
        }
        return false
    }

    private static func cellWidth(_ line: String) -> Int {
        line.reduce(0) { width, character in
            let scalars = character.unicodeScalars
            if scalars.contains(where: { $0.properties.isEmojiPresentation || $0.value == 0xfe0f }) {
                return width + 2
            }
            let base = scalars.first { !$0.properties.isGraphemeExtend }
            return width + (base.map { visibleWidth(String($0)) } ?? 0)
        }
    }

    // MARK: - Claude（方框版 & 2.1.x 双横线版）

    private static func detectClaude(
        ansiLines: [String], livePane: TmuxLivePaneSnapshot?,
        plainLines: [String],
        lastNonEmpty: Int,
        effectiveWidth: Int,
        maxFooterRows: Int,
        cursorRow: Int?
    ) -> MatchResult {
        let minRuleWidth = max(12, (effectiveWidth + 1) / 2)

        if let box = detectClaudeBox(plainLines: plainLines, lastNonEmpty: lastNonEmpty,
                                        minRuleWidth: minRuleWidth, cursorRow: cursorRow) {
            return .matched(style: .claude, startRow: box.top, clippedEnd: box.clippedEnd)
        }
        return detectClaudeRuled(ansiLines: ansiLines, livePane: livePane, plainLines: plainLines, lastNonEmpty: lastNonEmpty,
                                 minRuleWidth: minRuleWidth, maxFooterRows: maxFooterRows,
                                 cursorRow: cursorRow)
    }

    /// 识别 `╭───╮ / │ … │ / ╰───╯` 或 `┌───┐ / │ … │ / └───┘` 方框输入框。
    private static func detectClaudeBox(
        plainLines: [String],
        lastNonEmpty: Int,
        minRuleWidth: Int,
        cursorRow: Int?
    ) -> (top: Int, clippedEnd: Int?)? {
        let minFooterRow = max(0, lastNonEmpty - 3)
        var bottomRow: Int?
        var isRounded = true

        for row in stride(from: lastNonEmpty, through: minFooterRow, by: -1) {
            let line = trimmed(plainLines[row])
            if line.isEmpty { continue }
            if let rounded = matchBoxBottom(line, minWidth: minRuleWidth) {
                bottomRow = row
                isRounded = rounded
                break
            }
            if matchBoxTop(line, rounded: true, minWidth: minRuleWidth)
                || matchBoxTop(line, rounded: false, minWidth: minRuleWidth) {
                return nil
            }
        }
        guard let bottom = bottomRow, bottom >= 2 else { return nil }

        var bodyCount = 0
        for row in stride(from: bottom - 1, through: 0, by: -1) {
            let line = trimmed(plainLines[row])
            if matchBoxTop(line, rounded: isRounded, minWidth: minRuleWidth) {
                guard bodyCount >= 1 else { return nil }
                let body = trimmed(plainLines[row + 1]).dropFirst().dropLast()
                let prompt = trimmedLeading(String(body))
                guard isClaudePromptLine(prompt) || prompt == ">" || prompt.hasPrefix("> ") else { return nil }
                if let cursorRow, !(row < cursorRow && cursorRow < bottom) { return nil }
                let footer = plainLines[(bottom + 1)..<(lastNonEmpty + 1)]
                for index in footer.indices {
                    let text = trimmed(footer[index])
                    if text.isEmpty { continue }
                    guard footer[index].first?.isWhitespace == true else { return nil }
                    // A boxed editor can have a shortcut hint. Indentation alone also fits captions.
                    if !text.hasPrefix("? ") { return (row, index - 1) }
                }
                return (row, nil)
            }
            if isBoxBody(line) {
                bodyCount += 1
            } else {
                return nil
            }
        }
        return nil
    }

    /// 识别 Claude Code 2.1.x 横线输入框：横贯大半行宽的 `─` 线 + `❯` 提示符行 + 下 `─` 线 + 可选底栏。
    private static func detectClaudeRuled(
        ansiLines: [String], livePane: TmuxLivePaneSnapshot?,
        plainLines: [String],
        lastNonEmpty: Int,
        minRuleWidth: Int,
        maxFooterRows: Int,
        cursorRow: Int?
    ) -> MatchResult {
        // Measure the footer from the lower rule to the last occupied row. A footer
        // alone may consume up to the same 40% budget as a pinned region.
        let earliestBottom = max(2, lastNonEmpty - maxFooterRows)
        var sawNearRule = false
        var skippedNumberedFrame = false
        for bottom in stride(from: lastNonEmpty, through: earliestBottom, by: -1) {
            guard isHorizontalRule(trimmed(plainLines[bottom]), minWidth: minRuleWidth, allowLabel: false) else {
                continue
            }
            sawNearRule = sawNearRule || lastNonEmpty - bottom <= 4

            guard let top = plainLines[..<bottom].lastIndex(where: {
                isHorizontalRule(trimmed($0), minWidth: minRuleWidth, allowLabel: true)
            }), let promptRow = plainLines[(top + 1)..<bottom].firstIndex(where: { !trimmed($0).isEmpty }) else {
                continue
            }
            let prompt = trimmedLeading(plainLines[promptRow])
            let isPrompt = isClaudePromptLine(prompt)
            let firstOption = isPrompt ? trimmed(String(prompt.dropFirst())) : prompt
            let options = plainLines[(promptRow + 1)..<bottom]
            let frame = MatchResult.matched(style: .claude, startRow: top, bottomRule: bottom)
            if firstOption.hasPrefix("1. "), let second = options.first(where: { trimmedLeading($0).hasPrefix("2. ") }),
               !isPrompt || isPermissionMenu(first: firstOption, second: second, lines: plainLines,
                                             prompt: promptRow, bottom: bottom, last: lastNonEmpty,
                                             frame: frame, pane: livePane) {
                skippedNumberedFrame = true
                continue
            }
            guard isPrompt else { continue }
            // A menu-shaped footer does not end the search. A live match always
            // requires its own insertion point, including while Claude streams.
            if let livePane {
                if hasEditingCaret(in: frame, pane: livePane, lines: plainLines) { return frame }
                continue
            }
            guard !skippedNumberedFrame else { continue }
            if let cursorRow {
                if frame.containsLiveCursor(cursorRow) { return frame }
            } else if prompt.hasPrefix("❯\u{00a0}"),
                      ansiLines[promptRow].contains("\u{1b}["),
                      ansiLines[bottom].contains("\u{1b}["),
                      plainLines[(bottom + 1)..<(lastNonEmpty + 1)].allSatisfy({
                          trimmed($0).isEmpty || $0.first?.isWhitespace == true
                      }) {
                // A static ANSI capture can preserve the styled prompt and its nonbreaking
                // spacer. Plain transcript text has no independent evidence of an editor.
                return frame
            }
        }
        guard !sawNearRule, !skippedNumberedFrame else { return .notFound }

        // 极简无下横线兜底：单条横贯大半行宽的 `─` 线紧挨 `❯` 提示符行，且位于底部 4 行内。
        let minSingleRule = max(0, lastNonEmpty - 4)
        for row in stride(from: lastNonEmpty - 1, through: minSingleRule, by: -1) {
            let line = trimmed(plainLines[row])
            if isHorizontalRule(line, minWidth: minRuleWidth, allowLabel: true) {
                let next = trimmedLeading(plainLines[row + 1])
                if isClaudePromptLine(next), cursorRow == row + 1 {
                    return .matched(style: .claude, startRow: row)
                }
                return .notFound
            }
        }
        return .notFound
    }

    private static func isPermissionMenu(
        first: String, second: String, lines: [String], prompt: Int, bottom: Int, last: Int,
        frame: MatchResult, pane: TmuxLivePaneSnapshot?
    ) -> Bool {
        let hints = lines[(bottom + 1)..<(last + 1)]
        if hints.contains(where: { trimmed($0).lowercased().hasPrefix("esc to cancel") }) { return true }
        guard let pane, hasEditingCaret(in: frame, pane: pane, lines: lines) else { return true }

        // Some compact pickers leave a visible terminal cursor on the selected action.
        // Recognize the complete confirmation labels only at that selector. Moving
        // inside either label or painting an insertion point denotes editable text.
        let selector = cellWidth(String(lines[prompt].prefix(while: { $0.isWhitespace }))) + 2
        guard pane.cursorRow == prompt, pane.cursorColumn == selector else { return false }
        let firstLabel = first.dropFirst(3).lowercased()
        let secondLabel = trimmed(second).dropFirst(3).lowercased()
        let confirm = firstLabel == "yes" || firstLabel == "yes, allow"
        let decline = secondLabel == "no" || secondLabel.hasPrefix("no (")
        let allowDeny = firstLabel.hasPrefix("allow") && secondLabel.hasPrefix("deny")
        return ((confirm && decline) || allowDeny) && !hasPaintedCaret(in: pane.ansiLines[prompt], at: selector)
    }

    // MARK: - opencode（mini 普通屏版 & full 竖条底框版）

    private static func detectOpencode(
        plainLines: [String],
        lastNonEmpty: Int
    ) -> MatchResult {
        var row = lastNonEmpty
        var footerScanned = 0
        var nonEmptyFooters = 0
        var sawAnchor = false
        var gutterBottom: Int?

        // 先扫描底部最多 3 行非空 opencode 底栏（版本号、快捷键提示、╹▀▀▀ 底边、Build/Plan 状态行）。
        while row >= 0 && footerScanned <= 5 && nonEmptyFooters <= 3 {
            let raw = plainLines[row]
            let line = trimmed(raw)
            if line.isEmpty {
                row -= 1
                footerScanned += 1
                continue
            }
            if isOpencodeBottomEdge(line) || isOpencodeHintFooter(line) {
                sawAnchor = true
                row -= 1
                footerScanned += 1
                nonEmptyFooters += 1
                continue
            }
            if isOpencodeVersionFooter(line) {
                row -= 1
                footerScanned += 1
                nonEmptyFooters += 1
                continue
            }
            if isOpencodeModeFooter(line) {
                sawAnchor = true
                if isOpencodeGutter(raw) {
                    // opencode full：`┃  Build · ...` 本身就是竖条槽的最后一行。
                    gutterBottom = row
                } else {
                    // opencode mini：`Build · ...` 在竖条槽下面（中间可隔 0～1 空行）。
                    row -= 1
                }
                break
            }
            break
        }

        guard sawAnchor else { return .notFound }

        if gutterBottom == nil {
            // opencode mini 在 `┃ ...` 与底栏之间允许最多 1 行空行。
            if row >= 0 && trimmed(plainLines[row]).isEmpty {
                row -= 1
            }
            guard row >= 0 && isOpencodeGutter(plainLines[row]) else {
                return .notFound
            }
            gutterBottom = row
        }

        guard var top = gutterBottom else { return .notFound }
        while top > 0 && isOpencodeGutter(plainLines[top - 1]) {
            top -= 1
        }
        return .matched(style: .opencode, startRow: top)
    }

    // MARK: - 行特征判定

    private static func matchBoxBottom(_ line: String, minWidth: Int) -> Bool? {
        guard line.count >= minWidth + 2, let first = line.first, let last = line.last else {
            return nil
        }
        let rounded: Bool
        if first == "╰" && last == "╯" {
            rounded = true
        } else if first == "└" && last == "┘" {
            rounded = false
        } else {
            return nil
        }
        let inner = line.dropFirst().dropLast()
        let ruleCount = inner.filter(isHorizontalLineChar).count
        guard ruleCount >= minWidth, ruleCount == inner.count else { return nil }
        return rounded
    }

    private static func matchBoxTop(_ line: String, rounded: Bool, minWidth: Int) -> Bool {
        guard line.count >= minWidth + 2, let first = line.first, let last = line.last else {
            return false
        }
        if rounded {
            guard first == "╭" && last == "╮" else { return false }
        } else {
            guard first == "┌" && last == "┐" else { return false }
        }
        let inner = line.dropFirst().dropLast()
        let ruleCount = inner.filter(isHorizontalLineChar).count
        return ruleCount >= max(8, minWidth / 2) && visibleWidth(line) >= minWidth + 2
    }

    private static func isBoxBody(_ line: String) -> Bool {
        guard line.count >= 2, let first = line.first, let last = line.last else { return false }
        let leftOK = first == "│" || first == "┃"
        let rightOK = last == "│" || last == "┃"
        return leftOK && rightOK && !line.dropFirst().dropLast().contains { $0 == "│" || $0 == "┃" }
    }

    private static func isHorizontalRule(_ line: String, minWidth: Int, allowLabel: Bool) -> Bool {
        guard !line.isEmpty else { return false }
        let ruleCount = line.filter(isHorizontalLineChar).count
        guard ruleCount >= minWidth else { return false }
        if !allowLabel {
            return ruleCount == line.count
        }
        // 允许上横线中间嵌简短标签（如 `──── Label ────`），但首尾均需横线且主体为横线。
        let leadingRules = line.prefix(while: isHorizontalLineChar).count
        let trailingRules = line.reversed().prefix(while: isHorizontalLineChar).count
        return leadingRules >= 4 && trailingRules >= 4 && ruleCount * 2 >= visibleWidth(line)
    }

    private static func isHorizontalLineChar(_ ch: Character) -> Bool {
        ch == "─" || ch == "━" || ch == "═"
    }

    private static func isClaudePromptLine(_ trimmedLeadingLine: String) -> Bool {
        trimmedLeadingLine == "❯"
            || trimmedLeadingLine.hasPrefix("❯ ")
            || trimmedLeadingLine.hasPrefix("❯\u{00a0}")
    }

    private static func isOpencodeGutter(_ line: String) -> Bool {
        trimmedLeading(line).hasPrefix("┃")
    }

    private static func isOpencodeBottomEdge(_ line: String) -> Bool {
        guard line.hasPrefix("╹") else { return false }
        let rest = line.dropFirst()
        let blockCount = rest.filter { $0 == "▀" }.count
        return blockCount >= 4 && blockCount == rest.count
    }

    private static func isOpencodeModeFooter(_ line: String) -> Bool {
        var text = line
        if text.hasPrefix("┃") {
            text = trimmedLeading(String(text.dropFirst()))
        }
        return text.hasPrefix("Build · ")
            || text.hasPrefix("Build auto · ")
            || text.hasPrefix("Plan · ")
            || text.hasPrefix("Plan auto · ")
    }

    private static func isOpencodeHintFooter(_ line: String) -> Bool {
        if line.contains("ctrl+p commands") || line.contains("ctrl+p menu") {
            return true
        }
        if line.contains("shift+tab") && line.contains("agents") {
            return true
        }
        if line.lowercased().contains("start a new session") && line.hasPrefix("/") {
            return true
        }
        return false
    }

    private static func isOpencodeVersionFooter(_ line: String) -> Bool {
        let parts = line.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { return false }
        return parts.allSatisfy { !$0.isEmpty && $0.allSatisfy(\.isNumber) }
    }

    // MARK: - ANSI 剥离与 SGR 状态延续

    public static func stripANSI(_ input: String) -> String {
        guard input.contains("\u{1b}") else { return input }
        var out = ""
        out.reserveCapacity(input.count)
        let scalars = input.unicodeScalars
        var idx = scalars.startIndex
        while idx < scalars.endIndex {
            let scalar = scalars[idx]
            if scalar == "\u{1b}" {
                let next = scalars.index(after: idx)
                guard next < scalars.endIndex else { break }
                let marker = scalars[next]
                if marker == "[" {
                    // CSI: ESC [ params intermediates final(0x40..0x7E)
                    var cur = scalars.index(after: next)
                    while cur < scalars.endIndex {
                        let v = scalars[cur].value
                        cur = scalars.index(after: cur)
                        if v >= 0x40 && v <= 0x7E { break }
                    }
                    idx = cur
                    continue
                } else if marker == "]" {
                    // OSC: ESC ] ... (BEL | ESC \)
                    var cur = scalars.index(after: next)
                    while cur < scalars.endIndex {
                        let c = scalars[cur]
                        cur = scalars.index(after: cur)
                        if c == "\u{07}" { break }
                        if c == "\u{1b}" && cur < scalars.endIndex && scalars[cur] == "\\" {
                            cur = scalars.index(after: cur)
                            break
                        }
                    }
                    idx = cur
                    continue
                } else {
                    idx = scalars.index(after: next)
                    continue
                }
            }
            out.unicodeScalars.append(scalar)
            idx = scalars.index(after: idx)
        }
        return out
    }

    /// 收集截断点之前的有效 SGR 序列（遇到全局复位 `\e[m` / `\e[0m` 清空前缀），保证切片渲染不丢跨行颜色。
    static func activeSGRPrefix<S: Sequence>(in lines: S) -> String where S.Element == String {
        var active: [String] = []
        for line in lines where line.contains("\u{1b}[") {
            let scalars = line.unicodeScalars
            var idx = scalars.startIndex
            while idx < scalars.endIndex {
                if scalars[idx] == "\u{1b}" {
                    let next = scalars.index(after: idx)
                    if next < scalars.endIndex && scalars[next] == "[" {
                        var cur = scalars.index(after: next)
                        let paramsStart = cur
                        while cur < scalars.endIndex {
                            let v = scalars[cur].value
                            if v >= 0x40 && v <= 0x7E {
                                if scalars[cur] == "m" {
                                    let params = String(scalars[paramsStart..<cur])
                                    let seq = "\u{1b}[\(params)m"
                                    if params.isEmpty || params == "0" {
                                        active.removeAll(keepingCapacity: true)
                                    } else if params.hasPrefix("0;") {
                                        active.removeAll(keepingCapacity: true)
                                        active.append(seq)
                                    } else {
                                        active.append(seq)
                                    }
                                }
                                cur = scalars.index(after: cur)
                                break
                            }
                            cur = scalars.index(after: cur)
                        }
                        idx = cur
                        continue
                    }
                }
                idx = scalars.index(after: idx)
            }
        }
        return active.joined()
    }

    private static func trimmed(_ s: String) -> String {
        s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func trimmedLeading(_ s: String) -> String {
        var idx = s.startIndex
        while idx < s.endIndex && (s[idx] == " " || s[idx] == "\t") {
            idx = s.index(after: idx)
        }
        return String(s[idx...])
    }

    private static func visibleWidth(_ s: String) -> Int {
        var width = 0
        for scalar in s.unicodeScalars {
            let v = scalar.value
            if (0x1100...0x115F).contains(v)
                || (0x2E80...0x9FFF).contains(v)
                || (0xAC00...0xD7A3).contains(v)
                || (0xF900...0xFAFF).contains(v)
                || (0xFE10...0xFE6F).contains(v)
                || (0xFF00...0xFF60).contains(v)
                || (0x20000...0x2FA1F).contains(v)
            {
                width += 2
            } else {
                width += 1
            }
        }
        return width
    }
}
