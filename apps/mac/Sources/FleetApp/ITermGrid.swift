import AppKit

/// The document uses the source terminal's absolute line and cell coordinates.
/// NSTextView supplies the system input method; its backing string is only an IME draft.
@MainActor
final class ITermGrid: NSTextView {
    var send: ((String) -> Void)?
    var fetch: ((Int) -> Void)?
    private var live: [[PreviewRun]] = []
    private var history: [Int: [PreviewRun]] = [:]
    private var pending: Int?
    private var top = 0, floor = 0, paper = 0xffffff
    private var cursor = NSPoint.zero
    private let cell = NSSize(width: 7.25, height: 16)
    private let regular = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
    private let boldFont = NSFont.monospacedSystemFont(ofSize: 12, weight: .bold)
    private var colors: [Int: NSColor] = [:]

    private let pasteboard: NSPasteboard

    init(pasteboard: NSPasteboard = .general) {
        self.pasteboard = pasteboard
        super.init(frame: .zero, textContainer: nil)
        isRichText = false
        drawsBackground = false
        isHorizontallyResizable = false
        isVerticallyResizable = false
        textContainerInset = .zero
        setAccessibilityLabel("Terminal")
    }

    required init?(coder: NSCoder) { fatalError() }

    func beginSubscription() {
        pending = nil
        history.removeAll()
    }

    func apply(_ frame: PreviewUpdate) {
        guard let rows = frame.rows, let start = frame.top else { return }
        let clip = enclosingScrollView?.contentView
        let atEnd = live.isEmpty || (clip?.bounds.maxY ?? 0) >= bounds.height - 2
        let previousFloor = floor
        floor = max(floor, frame.floor ?? 0)
        if frame.kind == "screen" {
            if start < top {
                history.removeAll()
                pending = nil
                floor = min(floor, start)
            }
            live = rows
            top = start
            paper = frame.bg ?? 0xffffff
            cursor = NSPoint(x: frame.cursorX ?? 0, y: frame.cursorY ?? 0)
        } else {
            pending = nil
            let visible = floor + Int(visibleRect.minY / cell.height)
            history = history.filter { $0.key >= floor && abs($0.key - visible) < 512 }
            for (offset, row) in rows.enumerated() { history[start + offset] = row }
        }
        let columns = (rows + live).map { $0.reduce(0) { $0 + $1.cells.count } }.max() ?? 0
        let width = max(clip?.bounds.width ?? 0, CGFloat(columns) * cell.width + 6)
        // At the live end, the first source row stays at the top of a taller preview.
        // Only an upward scroll reveals history (and requests a history page).
        let screenHeight = max(clip?.bounds.height ?? 0, CGFloat(live.count) * cell.height)
        let height = CGFloat(max(0, top - floor)) * cell.height + screenHeight
        setFrameSize(NSSize(width: width, height: height))
        if atEnd, frame.kind == "screen", let clip {
            scroll(NSPoint(x: clip.bounds.minX, y: max(0, height - clip.bounds.height)))
        } else if previousFloor != floor, let clip {
            scroll(NSPoint(x: clip.bounds.minX, y: max(0, clip.bounds.minY - CGFloat(floor - previousFloor) * cell.height)))
        }
        needsDisplay = true
    }

    private func color(_ value: Int) -> NSColor {
        if let old = colors[value] { return old }
        let c = NSColor(srgbRed: CGFloat((value >> 16) & 255) / 255,
                        green: CGFloat((value >> 8) & 255) / 255,
                        blue: CGFloat(value & 255) / 255, alpha: 1)
        if colors.count > 1024 { colors.removeAll() }
        colors[value] = c
        return c
    }

    override func draw(_ dirtyRect: NSRect) {
        color(paper).setFill()
        dirtyRect.fill()
        let first = max(floor, floor + Int(dirtyRect.minY / cell.height))
        let end = min(top + live.count, floor + Int(ceil(dirtyRect.maxY / cell.height)))
        guard first < end else { return }
        for y in first..<end {
            guard let row = y >= top ? live[y - top] : history[y] else {
                if pending == nil {
                    let page = (y / 128) * 128
                    pending = page
                    fetch?(page)
                }
                continue
            }
            var x: CGFloat = 3
            let baseline = CGFloat(y - floor) * cell.height
            for run in row {
                let width = CGFloat(run.cells.count) * cell.width
                if run.bg != paper {
                    color(run.bg).setFill()
                    NSRect(x: x, y: baseline, width: width, height: cell.height).fill()
                }
                let attributes: [NSAttributedString.Key: Any] = [.font: run.bold ? boldFont : regular,
                                                                  .foregroundColor: color(run.fg)]
                for glyph in run.cells {
                    if !glyph.isEmpty && glyph != " " {
                        (glyph as NSString).draw(at: NSPoint(x: x, y: baseline), withAttributes: attributes)
                    }
                    x += cell.width
                }
            }
        }
        let caret = NSRect(x: 3 + cursor.x * cell.width, y: (CGFloat(top - floor) + cursor.y) * cell.height,
                           width: cell.width, height: cell.height)
        color(paper ^ 0xffffff).setStroke()
        NSBezierPath(rect: caret.insetBy(dx: 0.5, dy: 0.5)).stroke()
        if hasMarkedText() {
            (string as NSString).draw(at: caret.origin, withAttributes: [.backgroundColor: NSColor.controlBackgroundColor,
                .foregroundColor: NSColor.labelColor, .font: regular])
        }
    }

    override func mouseDown(with event: NSEvent) { window?.makeFirstResponder(self) }

    override func keyDown(with event: NSEvent) {
        if !hasMarkedText() {
            let arrows: [UInt16: String] = [123: "D", 124: "C", 125: "B", 126: "A"]
            if let arrow = arrows[event.keyCode] { send?("\u{1B}[" + arrow); return }
            if event.modifierFlags.contains(.control), let chars = event.characters {
                send?(chars)
                return
            }
            let special: [UInt16: String] = [36: "\r", 76: "\r", 51: "\u{7f}", 48: "\t", 53: "\u{1b}"]
            if let text = special[event.keyCode] { send?(text); return }
        }
        interpretKeyEvents([event])
    }

    override func insertText(_ value: Any, replacementRange: NSRange) {
        let text = (value as? NSAttributedString)?.string ?? value as? String ?? ""
        unmarkText()
        string = ""
        if !text.isEmpty { send?(text) }
    }

    override func paste(_ sender: Any?) {
        if let text = pasteboard.string(forType: .string) { send?(text) }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           event.charactersIgnoringModifiers == "v" { paste(nil); return true }
        return super.performKeyEquivalent(with: event)
    }
}
