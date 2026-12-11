import AppKit

/// 只读的更新日志。调用方决定要不要把窗口摆到前面；这里不 orderFront、不 makeKey。
@MainActor
enum ReleaseNotesWindow {
    static func make(language: String, changelog: Changelog) -> NSWindow {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 640),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = L("更新日志", "Release Notes", language)
        window.isReleasedWhenClosed = false
        window.contentView = scroll(document(changelog, language: language))
        return window
    }

    private static func scroll(_ text: NSAttributedString) -> NSScrollView {
        let view = NSTextView()
        view.isEditable = false
        view.isSelectable = true
        view.isRichText = true
        view.drawsBackground = true
        view.backgroundColor = .textBackgroundColor
        view.textContainerInset = NSSize(width: 16, height: 16)
        view.textStorage?.setAttributedString(text)
        view.isVerticallyResizable = true
        view.isHorizontallyResizable = false
        view.autoresizingMask = [.width]
        view.textContainer?.widthTracksTextView = true
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .noBorder
        scroll.documentView = view
        return scroll
    }

    private static func document(_ changelog: Changelog, language: String) -> NSAttributedString {
        let result = NSMutableAttributedString()
        let entries = changelog.entries.sorted { $0.build > $1.build }
        if entries.isEmpty {
            result.append(NSAttributedString(string: L("还没有更新日志。", "No release notes yet.", language), attributes: bodyAttributes()))
            return result
        }
        for (index, entry) in entries.enumerated() {
            if index > 0 { result.append(NSAttributedString(string: "\n\n", attributes: bodyAttributes())) }
            let header = "\(entry.build)"
            result.append(NSAttributedString(string: header + "\n", attributes: headerAttributes()))
            let lines = entry.lines(language: language).map { "• " + $0 }.joined(separator: "\n")
            result.append(NSAttributedString(string: lines, attributes: bodyAttributes()))
        }
        return result
    }

    private static func headerAttributes() -> [NSAttributedString.Key: Any] {
        [.font: NSFont.systemFont(ofSize: 15, weight: .semibold), .foregroundColor: NSColor.labelColor]
    }

    private static func bodyAttributes() -> [NSAttributedString.Key: Any] {
        [
            .font: NSFont.systemFont(ofSize: 13),
            .foregroundColor: NSColor.labelColor,
            .paragraphStyle: {
                let style = NSMutableParagraphStyle()
                style.lineSpacing = 3
                return style
            }(),
        ]
    }
}
