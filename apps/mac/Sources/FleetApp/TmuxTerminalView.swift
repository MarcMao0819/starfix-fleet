import AppKit
import Carbon.HIToolbox
import CoreText
import FleetCore
import SwiftTerm

/// Matches macOS CJK ideograph glyph size to the 2-cell monospace slot so Chinese
/// characters sit tightly together without phantom inter-character gaps, while
/// leaving CJK punctuation on CoreText's baseline fallback.
final class CJKGlyphFallbackProvider: TerminalGlyphFallbackProvider, @unchecked Sendable {
    static let shared = CJKGlyphFallbackProvider()
    static let sizeRatio: CGFloat = 1.125

    private let lock = NSLock()
    private var fontCache: [CGFloat: CTFont] = [:]
    let generation: UInt64 = 1

    func placementPolicy(for scalar: Unicode.Scalar) -> TerminalGlyphPlacementPolicy? {
        guard Self.isWideCJKScript(scalar) else { return nil }
        return TerminalGlyphPlacementPolicy(placement: .explicitWidth, padding: .zero)
    }

    func fallbackFont(forPointSize size: CGFloat) -> CTFont? {
        let targetSize = max(6, ((size * Self.sizeRatio) * 2).rounded() / 2)
        lock.lock()
        defer { lock.unlock() }
        if let cached = fontCache[targetSize] { return cached }
        for name in ["PingFangSC-Regular", "HiraginoSans-W3"] {
            if let nsFont = NSFont(name: name, size: targetSize) {
                let ctFont = nsFont as CTFont
                fontCache[targetSize] = ctFont
                return ctFont
            }
        }
        return nil
    }

    static func isWideCJKScript(_ scalar: Unicode.Scalar) -> Bool {
        let value = scalar.value
        return (0x3400...0x4DBF).contains(value)
            || (0x4E00...0x9FFF).contains(value)
            || (0xF900...0xFAFF).contains(value)
            || (0x20000...0x2FA1F).contains(value)
            || (0x3040...0x30FF).contains(value)
            || (0xAC00...0xD7AF).contains(value)
    }
}

@MainActor
final class TmuxTerminalView: LocalProcessTerminalView {
    static let defaultTerminalFont: NSFont =
        NSFont(name: "Menlo-Regular", size: 12)
        ?? NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
    static let defaultLineSpacing: CGFloat = 1.12

    private let usesAgentNewline: Bool
    private var keyWatch: LocalEventWatch?
    private var scrollWatch: LocalEventWatch?
    private var wheel = TerminalWheel()
    private let pageWheel = TerminalPageWheel()
    var wheelUptime: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
    var sampleWheelPane: (() -> TmuxWheelPane?)?
    var sendWheelPage: ((TmuxWheelPane, Bool) -> Bool)?
    private(set) var scrollSourcePane: TmuxWheelPane?
    private var pendingWheelLines = 0
    private var wheelFlushPending = false
    private var wheelTicket = 0
    private var copyInputPending = false
    private var copyInputTicket = 0
    private var replayingInput = false
    private var deferredInput: [DeferredInput] = []
    /// 落在本视图里的滚轮，按批把行数交给这个回调。调用方负责发到目标会话。
    var scrollSession: ((Int) -> Void)?
    var copyModeMayBeActive: (() -> Bool)?
    var sendCopyModeInput: ((TmuxCopyModeInput, @escaping @MainActor @Sendable (TmuxCopyModeInputOutcome) -> Void) -> Void)?
    /// 视图离窗时通知外部停掉叠层监视。
    var onDetachedFromWindow: (() -> Void)?
    /// 翻历史时钉在底部的只读输入框叠层（自身 hitTest 返回 nil，不抢焦点、不吃键盘）。
    let pinnedComposerOverlay = PinnedComposerOverlay()
    static let wheelBatchDelay: TimeInterval = 0.04

    private struct Composition {
        let selection: NSRange
        var caret: CGRect
        var width: CGFloat
    }
    private var composition: Composition?
    private var handshake: AttachHandshakeGate?

    private enum DeferredInput {
        case event(NSEvent)
        case text(String, NSRange)
    }

    init(frame: CGRect, usesAgentNewline: Bool) {
        self.usesAgentNewline = usesAgentNewline
        super.init(frame: frame)
        self.font = Self.defaultTerminalFont
        self.lineSpacing = Self.defaultLineSpacing
        self.glyphFallbackProvider = CJKGlyphFallbackProvider.shared
        addSubview(pinnedComposerOverlay)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.inVisibleRect, .mouseEnteredAndExited, .activeAlways],
                                       owner: pageWheel, userInfo: nil))
    }

    func showPinnedComposer(_ region: PinnedComposerRegion, bottomStatusRows: Int = 0) {
        if pinnedComposerOverlay.superview !== self {
            addSubview(pinnedComposerOverlay)
        }
        pinnedComposerOverlay.show(region: region, bottomStatusRows: bottomStatusRows, in: self)
    }

    func hidePinnedComposer() {
        pinnedComposerOverlay.hide()
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        if pinnedComposerOverlay.currentRegion != nil {
            pinnedComposerOverlay.layout(in: self)
        }
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        keyWatch?.cancel()
        scrollWatch?.cancel()
    }

    /// Starts the attach clock. The caller invokes this immediately before launching tmux.
    func beginAttachHandshake(now: @escaping () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }) {
        let elapsed = Self.forcedHandshakeAge
        handshake = AttachHandshakeGate(started: now() - elapsed, now: now)
    }

    override func send(source: TerminalView, data: ArraySlice<UInt8>) {
        guard let kept = filterOutgoing(data) else { return }
        super.send(source: source, data: kept)
    }

    func filterOutgoing(_ data: ArraySlice<UInt8>) -> ArraySlice<UInt8>? {
        guard var gate = handshake else { return data }
        let kept = gate.admit(data)
        handshake = gate
        return kept
    }

    /// Seconds already elapsed when the handshake is armed. Set only by the late-reply runs.
    static var forcedHandshakeAge: TimeInterval {
        guard let raw = ProcessInfo.processInfo.environment["FLEET_ATTACH_HANDSHAKE_AGE"],
              let age = TimeInterval(raw), age.isFinite, age >= 0 else { return 0 }
        return age
    }

    override func setMarkedText(_ text: Any, selectedRange: NSRange, replacementRange: NSRange) {
        let length = (text as? NSAttributedString)?.length ?? (text as? NSString)?.length ?? 0
        let start = min(max(0, selectedRange.location), length)
        let selection = NSRange(location: start, length: min(max(0, selectedRange.length), length - start))
        composition = length == 0 ? nil : Composition(selection: selection, caret: caretFrame, width: bounds.width)
        super.setMarkedText(text, selectedRange: selection, replacementRange: replacementRange)
    }

    override func selectedRange() -> NSRange {
        // SwiftTerm exposes markedRange and attributedSubstring relative to the preedit.
        if let composition, hasMarkedText() { return composition.selection }
        return super.selectedRange()
    }

    override func setNeedsDisplay(_ invalidRect: NSRect) {
        super.setNeedsDisplay(invalidRect)
        // A TUI can move the caret or resize between two input-method callbacks.
        guard var state = composition, state.caret != caretFrame || state.width != bounds.width,
              let text = attributedSubstring(forProposedRange: markedRange(), actualRange: nil) else { return }
        state.caret = caretFrame
        state.width = bounds.width
        composition = state
        super.setMarkedText(text, selectedRange: state.selection, replacementRange: markedRange())
        inputContext?.invalidateCharacterCoordinates()
    }

    override func insertText(_ text: Any, replacementRange: NSRange) {
        composition = nil
        // AppKit may commit an attributed candidate. SwiftTerm 1.99.4 accepts NSString.
        let plain = (text as? NSAttributedString)?.string ?? text
        if !replayingInput, let value = plain as? String,
           value.unicodeScalars.contains(where: { !CharacterSet.controlCharacters.contains($0) }),
           deferCopyInput(.text(value), original: .text(value, replacementRange)) {
            if hasMarkedText() { super.unmarkText() }
            return
        }
        super.insertText(plain, replacementRange: replacementRange)
    }

    override func unmarkText() {
        composition = nil
        super.unmarkText()
    }

    @objc private func resetPageWheel() { pageWheel.reset() }

    override func viewDidHide() {
        super.viewDidHide()
        pageWheel.reset()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        keyWatch?.cancel()
        keyWatch = nil
        scrollWatch?.cancel()
        scrollWatch = nil
        pageWheel.reset()
        let center = NotificationCenter.default
        center.removeObserver(self, name: NSWindow.didResignKeyNotification, object: nil)
        guard let window else {
            pendingWheelLines = 0
            wheel = TerminalWheel()
            wheelTicket += 1
            wheelFlushPending = false
            copyInputPending = false
            copyInputTicket += 1
            deferredInput.removeAll()
            onDetachedFromWindow?()
            hidePinnedComposer()
            return
        }
        center.addObserver(self, selector: #selector(resetPageWheel), name: NSWindow.didResignKeyNotification, object: window)
        // SwiftTerm's scrollWheel is not open, and the tmux client sits on the alternate screen.
        // Take the wheel here so it never becomes arrow keys in the pane.
        scrollWatch = LocalEventWatch(matching: .scrollWheel, handler: scrollMonitor())
        guard usesAgentNewline || sendCopyModeInput != nil else { return }
        // SwiftTerm's keyDown is not open. Scope this fallback to the focused agent view.
        keyWatch = LocalEventWatch(matching: .keyDown) { [weak self] event in
            self?.handleKeyDown(event) == true ? nil : event
        }
    }

    /// The handler the local wheel monitor installs. Tests call this same closure.
    /// A nil result must reach AppKit as nil: falling back to the event would hand the
    /// swallowed wheel to SwiftTerm, which writes arrow keys or mouse reports into the pane.
    func scrollMonitor() -> (NSEvent) -> NSEvent? {
        { [weak self] event in
            guard let self else { return event }
            return self.scrollMonitorResult(event)
        }
    }

    /// nil swallows the wheel; the event itself goes back to AppKit.
    func scrollMonitorResult(_ event: NSEvent) -> NSEvent? {
        guard scrollSession != nil, let window, event.window === window else {
            pageWheel.reset()
            return event
        }
        // A hidden ancestor or a covering sibling still leaves this view attached.
        // Take the wheel only when the hit is this view or one of its subviews.
        guard let content = window.contentView,
              let hit = content.hitTest(content.superview?.convert(event.locationInWindow, from: nil) ?? event.locationInWindow),
              hit === self || hit.isDescendant(of: self) else {
            pageWheel.reset()
            return event
        }
        let rows = terminalDimensions.rows
        guard rows > 0, bounds.height > 0 else { return nil }
        let cellHeight = bounds.height / CGFloat(rows)
        let reports = allowMouseReporting && terminalInputStateSnapshot().map { $0.mouseMode != .off } == true
        if let sampleWheelPane {
            let sample = pageWheel.target(for: event, checkMouse: reports, query: sampleWheelPane)
            if let old = scrollSourcePane,
               sample?.isSameTarget(as: old) != true || sample?.alternate != old.alternate {
                // A fractional line or pending 40 ms batch belongs to one pane and mode.
                wheel = TerminalWheel()
                pendingWheelLines = 0
            }
            scrollSourcePane = sample
            guard let pane = sample else { return nil }
            if pane.tracksMouse && !pane.inMode { return reports ? event : nil }
            if pane.canPage {
                pageWheel.scroll(event, rows: pane.rows, cellHeight: cellHeight, clock: wheelUptime) { up in
                    sendWheelPage?(pane, up) == true
                }
                return nil
            }
            if pane.alternate && pane.inMode { return nil }
        } else if reports {
            return event
        }
        let lines = wheel.consume(event, cellHeight: cellHeight)
        if lines != 0 { scheduleWheel(lines) }
        return nil
    }

    private func scheduleWheel(_ lines: Int) {
        pendingWheelLines += lines
        scheduleWheelFlush()
    }

    private func scheduleWheelFlush() {
        guard pendingWheelLines != 0, !wheelFlushPending, !copyInputPending else { return }
        wheelFlushPending = true
        let ticket = wheelTicket
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.wheelBatchDelay) { [weak self] in
            guard let self, ticket == self.wheelTicket else { return }
            self.flushWheel()
        }
    }

    func flushWheel() {
        wheelFlushPending = false
        wheelTicket += 1
        guard !copyInputPending else { return }
        let pending = pendingWheelLines
        pendingWheelLines = 0
        guard pending != 0 else { return }
        scrollSession?(pending)
    }

    func handleKeyDown(_ event: NSEvent) -> Bool {
        guard event.type == .keyDown, let window, event.window === window, window.firstResponder === self,
              !event.modifierFlags.contains(.command), !hasMarkedText() else { return false }
        if copyInputPending {
            deferredInput.append(.event(event))
            return true
        }
        if let input = copyInput(for: event), deferCopyInput(input, original: .event(event)) { return true }
        return handleAgentNewline(event)
    }

    private func copyInput(for event: NSEvent) -> TmuxCopyModeInput? {
        if isAgentNewline(event) { return .text("\n") }
        let key: TmuxCopyModeInput.Key
        switch Int(event.keyCode) {
        case kVK_Return: key = .enter
        case kVK_ANSI_KeypadEnter: key = .keypadEnter
        case kVK_Delete: key = .backspace
        case kVK_ForwardDelete: key = .forwardDelete
        default: return nil
        }
        let flags = event.modifierFlags.intersection([.shift, .control, .option])
        if key == .backspace, flags.isEmpty, backspaceSendsControlH || keyboardModes.backarrowKeyMode {
            return .text("\u{8}")
        }
        return .key(key, shift: flags.contains(.shift), control: flags.contains(.control),
                    meta: flags.contains(.option) && (optionAsMetaKey || optionAsMetaKeyForFunctionalKeys))
    }

    private func deferCopyInput(_ input: TmuxCopyModeInput, original: DeferredInput) -> Bool {
        if copyInputPending {
            deferredInput.append(original)
            return true
        }
        guard let sendCopyModeInput, pendingWheelLines > 0 || copyModeMayBeActive?() == true else { return false }
        flushWheel()
        copyInputPending = true
        let ticket = copyInputTicket
        sendCopyModeInput(input) { [weak self] outcome in
            guard let self, self.copyInputTicket == ticket else { return }
            self.finishCopyInput(outcome, original: original)
        }
        return true
    }

    private func finishCopyInput(_ outcome: TmuxCopyModeInputOutcome, original: DeferredInput) {
        copyInputPending = false
        let pending = deferredInput
        deferredInput.removeAll()
        replayingInput = true
        // Replay only when tmux confirms it left the original input untouched.
        if outcome == .unchanged { replay(original) }
        for input in pending { replay(input) }
        replayingInput = false
        scheduleWheelFlush()
    }

    private func replay(_ input: DeferredInput) {
        switch input {
        case .event(let event):
            if !handleAgentNewline(event) { keyDown(with: event) }
        case .text(let text, let range):
            if hasMarkedText() {
                // A new preedit can begin while a previous commit is queued.
                send(txt: text)
            } else {
                super.insertText(text, replacementRange: range)
            }
        }
    }

    func handleAgentNewline(_ event: NSEvent) -> Bool {
        guard isAgentNewline(event) else { return false }
        // tmux in legacy mode folds even CSI-u Shift+Enter to CR. Both editors accept Ctrl-J.
        send(txt: "\n")
        return true
    }

    private func isAgentNewline(_ event: NSEvent) -> Bool {
        guard event.type == .keyDown, event.keyCode == kVK_Return || event.keyCode == kVK_ANSI_KeypadEnter,
              event.modifierFlags.intersection([.command, .control, .option, .shift]) == .shift,
              usesAgentNewline, let window, event.window === window, window.firstResponder === self,
              !hasMarkedText(), keyboardEnhancementFlags.isEmpty else { return false }
        return true
    }
}

/// 窗口直接释放时，视图不一定先收到离窗。监听对象销毁时再摘一次。
private final class LocalEventWatch: @unchecked Sendable {
    private var token: Any?

    init(matching mask: NSEvent.EventTypeMask, handler: @escaping (NSEvent) -> NSEvent?) {
        token = NSEvent.addLocalMonitorForEvents(matching: mask, handler: handler)
    }

    func cancel() {
        guard let token else { return }
        self.token = nil
        NSEvent.removeMonitor(token)
    }

    deinit { cancel() }
}
