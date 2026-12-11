import AppKit
import FleetCore
import SwiftTerm

private final class PinnedComposerRenderWindow: NSWindow {
    let terminal: TerminalView

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    init(size: NSSize) {
        let frame = NSRect(origin: .zero, size: size)
        terminal = TerminalView(frame: frame)
        super.init(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
        isReleasedWhenClosed = false
        isExcludedFromWindowsMenu = true
        terminal.caretColor = .clear
        terminal.caretViewTracksFocus = false
        terminal.allowMouseReporting = false
        terminal.suspendsRenderingWhenNotVisible = false
        contentView = terminal
    }
}

/// 翻历史时钉在终端底部的只读输入框叠层。
/// 外层容器 `hitTest` 恒返回 nil，不抢焦点、不吃键盘，滚轮与点击全部落回下层终端。
@MainActor
final class PinnedComposerOverlay: NSView {
    static let fadeDuration: TimeInterval = 0.12

    private struct RenderKey: Equatable {
        let leadingSGR: String
        let ansiLines: [String]
        let cols: Int
        let rows: Int
        let visibleRect: NSRect
    }

    private var renderer: PinnedComposerRenderWindow?
    var offscreenWindow: NSWindow? { renderer }
    var reduceMotion: () -> Bool = { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    private(set) var currentRegion: PinnedComposerRegion?
    private(set) var bottomStatusRows: Int = 0
    private(set) var isPinnedVisible = false
    private(set) var lastTransitionDuration: TimeInterval = 0

    private var lastRenderKey: RenderKey?
    private var visibilityToken: UInt64 = 0

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.masksToBounds = true
        isHidden = true
        alphaValue = 0
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        nil
    }

    override var acceptsFirstResponder: Bool {
        false
    }

    // 直接派到只读叠层的键不会沿响应者链进入宿主终端。
    override func keyDown(with event: NSEvent) {}

    private func syncStyle(from host: TerminalView, to preview: TerminalView) {
        let appearance = host.effectiveAppearance
        guard preview.appearance?.name != appearance.name
            || preview.font != host.font
            || preview.lineSpacing != host.lineSpacing
            || preview.glyphFallbackProvider !== host.glyphFallbackProvider
            || preview.nativeForegroundColor != host.nativeForegroundColor
            || preview.nativeBackgroundColor != host.nativeBackgroundColor
            || preview.scrollerStyle != host.scrollerStyle
            || preview.useBrightColors != host.useBrightColors
            || preview.collapseBrightColorsToBase != host.collapseBrightColorsToBase
        else { return }

        lastRenderKey = nil
        preview.appearance = appearance
        preview.font = host.font
        preview.lineSpacing = host.lineSpacing
        preview.glyphFallbackProvider = host.glyphFallbackProvider
        preview.nativeForegroundColor = host.nativeForegroundColor
        preview.nativeBackgroundColor = host.nativeBackgroundColor
        preview.scrollerStyle = host.scrollerStyle
        preview.useBrightColors = host.useBrightColors
        preview.collapseBrightColorsToBase = host.collapseBrightColorsToBase
        appearance.performAsCurrentDrawingAppearance {
            self.layer?.backgroundColor = host.nativeBackgroundColor.cgColor
        }
    }

    func show(region: PinnedComposerRegion, bottomStatusRows: Int, in host: TerminalView) {
        currentRegion = region
        self.bottomStatusRows = max(0, bottomStatusRows)
        layout(in: host)

        guard lastRenderKey != nil, !isPinnedVisible else { return }
        visibilityToken &+= 1
        isPinnedVisible = true
        isHidden = false
        if reduceMotion() {
            lastTransitionDuration = 0
            alphaValue = 1
        } else {
            lastTransitionDuration = Self.fadeDuration
            NSAnimationContext.runAnimationGroup { context in
                context.duration = Self.fadeDuration
                self.animator().alphaValue = 1
            }
        }
    }

    func hide() {
        currentRegion = nil
        lastRenderKey = nil
        guard isPinnedVisible || !isHidden else {
            alphaValue = 0
            return
        }
        visibilityToken &+= 1
        let token = visibilityToken
        isPinnedVisible = false
        if reduceMotion() {
            lastTransitionDuration = 0
            alphaValue = 0
            isHidden = true
            layer?.contents = nil
        } else {
            lastTransitionDuration = Self.fadeDuration
            NSAnimationContext.runAnimationGroup({ context in
                context.duration = Self.fadeDuration
                self.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                Task { @MainActor [weak self] in
                    guard let self, self.visibilityToken == token else { return }
                    self.isHidden = true
                    self.layer?.contents = nil
                }
            })
        }
    }

    func layout(in host: TerminalView) {
        guard let region = currentRegion, region.rowCount > 0 else { return }
        let totalRows = host.terminalDimensions.rows
        guard totalRows > 0, host.bounds.width > 0, host.bounds.height > 0 else { return }

        let optimalHeight = host.getOptimalFrameSize().height
        let cellHeight = optimalHeight > 0
            ? optimalHeight / CGFloat(totalRows)
            : host.bounds.height / CGFloat(totalRows)
        guard cellHeight > 0 else { return }

        let pinnedRows = min(region.rowCount, totalRows)
        let clampedBottom = min(bottomStatusRows, max(0, totalRows - pinnedRows))
        let topRow = max(0, totalRows - clampedBottom - pinnedRows)
        let topY = host.bounds.height - CGFloat(topRow) * cellHeight
        let bottomY: CGFloat = clampedBottom > 0
            ? max(0, host.bounds.height - CGFloat(totalRows - clampedBottom) * cellHeight)
            : 0
        let containerHeight = max(0, topY - bottomY)
        let newContainerFrame = NSRect(x: 0, y: bottomY, width: host.bounds.width, height: containerHeight)
        if frame != newContainerFrame {
            frame = newContainerFrame
        }

        // 多给不超过半行的极小余量，防止浮点误差导致 SwiftTerm 按 floor 少算一行；
        // 位图只截叠层范围，保留下方的 tmux 状态栏。
        let epsilon = min(0.5, cellHeight * 0.25)
        let innerHeight = max(containerHeight, CGFloat(pinnedRows) * cellHeight + epsilon)
        guard containerHeight > 0 else { return }
        let renderSize = NSSize(width: host.bounds.width, height: innerHeight)
        let renderer = self.renderer ?? PinnedComposerRenderWindow(size: renderSize)
        self.renderer = renderer
        let preview = renderer.terminal
        syncStyle(from: host, to: preview)
        if preview.frame.size != renderSize {
            renderer.setContentSize(renderSize)
        }
        let visibleRect = NSRect(x: 0, y: innerHeight - containerHeight, width: renderSize.width, height: containerHeight)
        renderCurrentRegionIfNeeded(from: preview, visibleRect: visibleRect)
    }

    /// 读出离屏终端用于生成当前位图的文本，供测试与 capture-pane 逐行对比。
    func renderedPlainLines() -> [String] {
        guard let preview = renderer?.terminal, lastRenderKey != nil,
              let region = currentRegion, region.rowCount > 0 else { return [] }
        let dims = preview.terminalDimensions
        let count = min(region.rowCount, dims.rows)
        guard count > 0 else { return [] }
        return preview.visibleRowsText(0..<count).map(Self.trimTrailingSpaces)
    }

    private func renderCurrentRegionIfNeeded(from preview: TerminalView, visibleRect: NSRect) {
        guard let region = currentRegion, region.rowCount > 0 else { return }
        let dims = preview.terminalDimensions
        guard dims.cols > 0, dims.rows > 0 else { return }

        let key = RenderKey(
            leadingSGR: region.leadingSGR,
            ansiLines: region.ansiLines,
            cols: dims.cols,
            rows: dims.rows,
            visibleRect: visibleRect
        )
        guard key != lastRenderKey else { return }
        lastRenderKey = nil

        var payload = "\u{1b}[0m\u{1b}[?25l\u{1b}[?7l\u{1b}[2J\u{1b}[H"
        if !region.leadingSGR.isEmpty {
            payload += region.leadingSGR
        }
        let limit = min(region.ansiLines.count, dims.rows)
        for row in 0..<limit {
            payload += "\u{1b}[\(row + 1);1H"
            payload += region.ansiLines[row]
        }
        payload += "\u{1b}[0m"
        preview.feed(text: payload)
        // 离屏视图没有 display link 帧，走 SwiftTerm 的公开取消隐藏路径同步准备快照。
        preview.isHidden = true
        preview.isHidden = false
        preview.displayIfNeeded()
        guard let bitmap = preview.bitmapImageRepForCachingDisplay(in: visibleRect) else { return }
        preview.cacheDisplay(in: visibleRect, to: bitmap)
        guard let image = bitmap.cgImage else { return }
        layer?.contents = image
        lastRenderKey = key
    }

    private static func trimTrailingSpaces(_ line: String) -> String {
        var result = line
        while result.last == " " {
            result.removeLast()
        }
        return result
    }
}
