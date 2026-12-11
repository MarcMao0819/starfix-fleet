import AppKit
import Foundation
import SwiftTerm
import FleetCore

@MainActor
final class TerminalTab: NSView, LocalProcessTerminalViewDelegate {
    let env: FleetEnv
    let memberKey: String
    let memberName: String

    private(set) var terminalView: LocalProcessTerminalView?
    private let endedOverlay = NSView()
    private let endedLabel = NSTextField(labelWithString: "会话已结束")
    private var itermSession: String?
    private var previewToken: String?
    private var grid: ITermGrid?
    private var mirror: NSScrollView?
    private var mirrorBar: NSView?
    private var openOriginal: NSButton?
    private var previewEnabled = true
    private var closed = false
    var language = SettingsStore.load(homeDirectory: HomeDirectory.current()).language ?? "zh" {
        didSet { updateLabels() }
    }
    private let reopenButton = NSButton(title: "重新开", target: nil, action: nil)
    private enum ReopenNote { case pending, probe, failed }
    private var reopenNote: ReopenNote?
    private var wheelPump: TerminalWheelPump?
    private(set) var pinnedComposer: PinnedComposerController?

    init(env: FleetEnv, key: String, name: String, frame: NSRect = NSRect(x: 0, y: 0, width: 480, height: 520)) {
        self.env = env
        self.memberKey = key
        self.memberName = name
        super.init(frame: frame)
        appearance = NSAppearance(named: .aqua)
        wantsLayer = true
        layer?.backgroundColor = NSColor.white.cgColor
        autoresizingMask = [.width, .height]
        setupEndedOverlay()
        connectOrShowEnded()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private(set) var connectedMember: Member?

    var needsReconnect: Bool { !endedOverlay.isHidden }

    nonisolated static func liveVendor(in fleetHome: URL, key: String) -> String? {
        let url = fleetHome.appendingPathComponent("status.json")
        guard let data = try? Data(contentsOf: url),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let members = root["members"] as? [String: Any],
              let row = members[key] as? [String: Any],
              (row["vendor_basis"] as? String) == "live",
              let live = (row["vendor_live"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !live.isEmpty else { return nil }
        return live
    }

    nonisolated static func usesAgentNewline(for member: Member?, liveVendor: String? = nil) -> Bool {
        let active = (liveVendor?.trimmingCharacters(in: .whitespacesAndNewlines)).flatMap { $0.isEmpty ? nil : $0 }
            ?? member?.vendor
            ?? ""
        let normalized = active.split(separator: " ").first.map { String($0).lowercased() } ?? active.lowercased()
        return ["claude", "codex", "glm", "minimax", "kimi", "zcode"].contains(normalized)
    }

    func connectOrShowEnded() {
        teardownTerminal()
        let member = FleetTable.read(env).members.first { $0.key == memberKey }
        connectedMember = member
        if member?.backend == "iterm" {
            itermSession = member?.iterm
            installMirror()
            updateLabels()
            return
        }

        itermSession = nil
        updateLabels()
        reopenButton.isEnabled = true
        guard TmuxBridge.isAlive(env, key: memberKey) else {
            endedOverlay.isHidden = false
            return
        }
        TmuxBridge.configureStatusBar(env, key: memberKey)

        endedOverlay.isHidden = true
        let agentNewline = Self.usesAgentNewline(
            for: member,
            liveVendor: Self.liveVendor(in: env.fleetHome, key: memberKey)
        )
        let initialFrame = bounds.width > 0 && bounds.height > 0
            ? bounds
            : NSRect(x: 0, y: 0, width: 480, height: 520)
        let term = TmuxTerminalView(frame: initialFrame, usesAgentNewline: agentNewline)
        let wheelEnv = env
        let wheelKey = memberKey
        term.sampleWheelPane = { TmuxBridge.wheelPane(wheelEnv, key: wheelKey) }
        term.sendWheelPage = { pane, up in
            TmuxBridge.sendWheelPage(wheelEnv, key: wheelKey, pane: pane, up: up)
        }
        let pin = PinnedComposerController(terminal: term, label: "starfix.pinned-composer.\(memberKey)") {
            TmuxBridge.captureLivePane(wheelEnv, key: wheelKey)
        }
        pinnedComposer = pin
        term.onDetachedFromWindow = { [weak pin] in
            pin?.handleDetachedFromWindow()
        }
        let reportScroll: @MainActor @Sendable (TmuxScrollOutcome) -> Void = { [weak pin] outcome in
            pin?.handleScrollOutcome(outcome)
        }
        let pump = TerminalWheelPump(label: "starfix.terminal-wheel.\(memberKey)") { lines in
            let outcome = TmuxBridge.scrollWithOutcome(wheelEnv, key: wheelKey, lines: lines)
            DispatchQueue.main.async { reportScroll(outcome) }
            return outcome
        }
        wheelPump = pump
        term.scrollSession = { [weak term, weak pump] lines in
            // Only an ordinary source may enqueue tmux copy-mode commands.
            guard term?.scrollSourcePane?.alternate == false else { return }
            pump?.add(lines)
        }
        term.copyModeMayBeActive = { [weak pump] in pump?.copyModeMayBeActive() == true }
        term.sendCopyModeInput = { [weak pump, weak pin] input, completion in
            guard let pump else {
                completion(.unconfirmed)
                return
            }
            let finish: @MainActor @Sendable (TmuxCopyModeInputOutcome) -> Void = { [weak pin] outcome in
                if outcome == .sent { pin?.handleCopyModeExited() }
                completion(outcome)
            }
            pump.afterScroll { [weak pump] in
                let outcome = TmuxBridge.sendAfterCopyMode(wheelEnv, key: wheelKey, input: input)
                if outcome != .unconfirmed { pump?.clearCopyModePossibility() }
                DispatchQueue.main.async { finish(outcome) }
            }
        }
        term.translatesAutoresizingMaskIntoConstraints = false
        term.processDelegate = self
        addSubview(term, positioned: .below, relativeTo: endedOverlay)
        NSLayoutConstraint.activate([
            term.topAnchor.constraint(equalTo: topAnchor),
            term.leadingAnchor.constraint(equalTo: leadingAnchor),
            term.trailingAnchor.constraint(equalTo: trailingAnchor),
            term.bottomAnchor.constraint(equalTo: bottomAnchor),
        ])
        self.terminalView = term

        let cmd = TmuxBridge.attachCommand(env, key: memberKey)
        guard let executable = cmd.first else {
            endedOverlay.isHidden = false
            return
        }
        let args = Array(cmd.dropFirst())
        term.beginAttachHandshake()
        term.startProcess(
            executable: executable,
            args: args,
            environment: nil,
            execName: nil,
            currentDirectory: env.fleetHome.path
        )
    }

    func focusTerminal() {
        if let grid, endedOverlay.isHidden { window?.makeFirstResponder(grid) }
        if let term = terminalView, endedOverlay.isHidden {
            window?.makeFirstResponder(term)
        }
    }

    func closeTab() {
        closed = true
        teardownTerminal()
    }

    private func teardownTerminal() {
        stopMirror()
        mirror?.removeFromSuperview()
        mirrorBar?.removeFromSuperview()
        openOriginal?.removeFromSuperview()
        grid = nil
        mirror = nil
        mirrorBar = nil
        openOriginal = nil
        wheelPump?.cancel()
        pinnedComposer?.stop()
        if let existing = terminalView {
            (existing as? TmuxTerminalView)?.scrollSession = nil
            (existing as? TmuxTerminalView)?.copyModeMayBeActive = nil
            (existing as? TmuxTerminalView)?.sendCopyModeInput = nil
            (existing as? TmuxTerminalView)?.onDetachedFromWindow = nil
            (existing as? TmuxTerminalView)?.hidePinnedComposer()
            existing.processDelegate = nil
            existing.terminate()
            existing.removeFromSuperview()
            terminalView = nil
        }
        wheelPump = nil
        pinnedComposer = nil
    }

    private func updateLabels() {
        let iterm = mirror != nil
        reopenButton.title = iterm ? L("在 iTerm2 里打开", "Open in iTerm2", language) : L("重新开", "Reopen", language)
        openOriginal?.title = reopenButton.title
        if iterm && !fleetFeatures.preview.enabled {
            endedLabel.stringValue = L("终端画面预览已关闭。", "Terminal preview is off.", language)
            return
        }
        if let reopenNote, !iterm {
            switch reopenNote {
            case .pending:
                endedLabel.stringValue = L("待恢复", "Needs a verified session", language)
            case .probe:
                endedLabel.stringValue = L("没能确认是否在跑", "Could not tell whether it is running", language)
            case .failed:
                endedLabel.stringValue = L("没能重新开", "Could not reopen", language)
            }
            return
        }
        endedLabel.stringValue = iterm
            ? L("暂时无法读取这个 iTerm2 会话。", "This iTerm2 session is unavailable.", language)
            : L("会话已结束", "Session ended", language)
    }

    private func showReopenNote(_ note: ReopenNote) {
        reopenNote = note
        updateLabels()
        endedOverlay.isHidden = false
    }

    private func installMirror() {
        let toolbar = NSView()
        toolbar.translatesAutoresizingMaskIntoConstraints = false
        toolbar.wantsLayer = true
        toolbar.layer?.backgroundColor = NSColor(srgbRed: 250.0 / 255, green: 250.0 / 255, blue: 251.0 / 255, alpha: 1).cgColor

        let divider = NSView()
        divider.translatesAutoresizingMaskIntoConstraints = false
        divider.wantsLayer = true
        divider.layer?.backgroundColor = NSColor(srgbRed: 227.0 / 255, green: 230.0 / 255, blue: 236.0 / 255, alpha: 1).cgColor
        toolbar.addSubview(divider)

        let button = NSButton(title: "", target: self, action: #selector(openOriginalClicked))
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.translatesAutoresizingMaskIntoConstraints = false
        toolbar.addSubview(button)

        let scroll = NSScrollView()
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.drawsBackground = true
        scroll.backgroundColor = .white
        let canvas = ITermGrid()
        scroll.hasHorizontalScroller = true
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.documentView = canvas
        addSubview(toolbar, positioned: .below, relativeTo: endedOverlay)
        addSubview(scroll, positioned: .below, relativeTo: endedOverlay)
        NSLayoutConstraint.activate([
            toolbar.topAnchor.constraint(equalTo: topAnchor),
            toolbar.leadingAnchor.constraint(equalTo: leadingAnchor),
            toolbar.trailingAnchor.constraint(equalTo: trailingAnchor),
            toolbar.heightAnchor.constraint(equalToConstant: 32),
            button.leadingAnchor.constraint(equalTo: toolbar.leadingAnchor, constant: 8),
            button.centerYAnchor.constraint(equalTo: toolbar.centerYAnchor),
            divider.leadingAnchor.constraint(equalTo: toolbar.leadingAnchor),
            divider.trailingAnchor.constraint(equalTo: toolbar.trailingAnchor),
            divider.bottomAnchor.constraint(equalTo: toolbar.bottomAnchor),
            divider.heightAnchor.constraint(equalToConstant: 1),
            scroll.topAnchor.constraint(equalTo: toolbar.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: trailingAnchor),
            scroll.bottomAnchor.constraint(equalTo: bottomAnchor),
        ])
        mirrorBar = toolbar
        mirror = scroll
        grid = canvas
        openOriginal = button
        reopenButton.isEnabled = itermSession.map(ITermSession.isValid) ?? false
        endedOverlay.isHidden = reopenButton.isEnabled
        updateVisibility()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        let center = NotificationCenter.default
        for name in [NSWindow.didChangeOcclusionStateNotification, NSWindow.didMiniaturizeNotification,
                     NSWindow.didDeminiaturizeNotification] {
            center.removeObserver(self, name: name, object: nil)
            if let window { center.addObserver(self, selector: #selector(updateVisibility), name: name, object: window) }
        }
        updateVisibility()
    }

    override func viewDidHide() {
        super.viewDidHide()
        stopMirror()
        pinnedComposer?.handleDetachedFromWindow()
    }

    override func viewDidUnhide() {
        super.viewDidUnhide()
        updateVisibility()
    }

    func enablePreview(_ enabled: Bool) {
        previewEnabled = enabled
        updateVisibility()
    }

    @objc private func updateVisibility() {
        if mirror != nil {
            mirror?.isHidden = !fleetFeatures.preview.enabled
            if !fleetFeatures.preview.enabled {
                stopMirror()
                endedOverlay.isHidden = false
                updateLabels()
                return
            }
        }
        guard !closed, previewEnabled, let window, window.isVisible, !window.isMiniaturized,
              window.occlusionState.contains(.visible), !isHiddenOrHasHiddenAncestor,
              let grid, let session = itermSession, ITermSession.isValid(session) else {
            stopMirror()
            return
        }
        guard previewToken == nil else { return }
        let token = UUID().uuidString
        previewToken = token
        let connection = ITermPreviewConnection.shared
        grid.beginSubscription()
        grid.fetch = { first in connection.command("history", token, ["first": first]) }
        connection.watch(session, token: token) { [weak self, weak grid] update in
            guard let self, self.previewToken == token, let grid else { return }
            guard let update, update.kind != "unavailable" else {
                self.endedOverlay.isHidden = false
                grid.send = nil
                return
            }
            self.endedOverlay.isHidden = true
            grid.apply(update)
            if update.kind == "screen" {
                grid.send = { text in connection.command("input", token, ["text": text]) }
                connection.command("drawn", token)
            }
        }
    }

    private func stopMirror() {
        guard let token = previewToken else { return }
        previewToken = nil
        grid?.send = nil
        grid?.fetch = nil
        ITermPreviewConnection.shared.stop(token)
    }

    @objc private func openOriginalClicked() { jumpToITerm() }

    private func jumpToITerm() {
        guard let session = itermSession else { return }
        reopenButton.isEnabled = false
        Task {
            let outcome = await ITermSession.focus(env, session: session)
            guard itermSession == session else { return }
            reopenButton.isEnabled = true
            if case .failed(let message) = outcome {
                endedOverlay.isHidden = false
                endedLabel.stringValue = message
            }
        }
    }

    private func setupEndedOverlay() {
        endedOverlay.translatesAutoresizingMaskIntoConstraints = false
        endedOverlay.wantsLayer = true
        endedOverlay.layer?.backgroundColor = NSColor(srgbRed: 247.0 / 255, green: 248.0 / 255, blue: 250.0 / 255, alpha: 1).cgColor

        endedLabel.font = NSFont.systemFont(ofSize: 14, weight: .medium)
        endedLabel.textColor = NSColor(srgbRed: 95.0 / 255, green: 102.0 / 255, blue: 114.0 / 255, alpha: 1)
        endedLabel.translatesAutoresizingMaskIntoConstraints = false

        reopenButton.target = self
        reopenButton.action = #selector(reopenSession)
        reopenButton.bezelStyle = .rounded
        reopenButton.controlSize = .regular
        reopenButton.translatesAutoresizingMaskIntoConstraints = false

        let stack = NSStackView(views: [endedLabel, reopenButton])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false

        endedOverlay.addSubview(stack)
        addSubview(endedOverlay)

        NSLayoutConstraint.activate([
            endedOverlay.topAnchor.constraint(equalTo: topAnchor),
            endedOverlay.leadingAnchor.constraint(equalTo: leadingAnchor),
            endedOverlay.trailingAnchor.constraint(equalTo: trailingAnchor),
            endedOverlay.bottomAnchor.constraint(equalTo: bottomAnchor),
            stack.centerXAnchor.constraint(equalTo: endedOverlay.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: endedOverlay.centerYAnchor),
        ])
    }

    @MainActor
    final class ReopenFocus: NSObject {
        private weak var window: NSWindow?
        private weak var responder: NSResponder?
        private var observation: NSKeyValueObservation?
        private var interrupted = false

        init?(terminal: NSView, key: Bool) {
            guard key, let window = terminal.window, let responder = window.firstResponder,
                  Self.contains(responder, in: terminal, window: window) else { return nil }
            self.window = window
            self.responder = responder
            super.init()
            observation = window.observe(\.firstResponder, options: [.new]) { [weak self] window, _ in
                MainActor.assumeIsolated {
                    if window.firstResponder !== self?.responder { self?.interrupted = true }
                }
            }
            NotificationCenter.default.addObserver(self, selector: #selector(lostKey(_:)),
                                                  name: NSWindow.didResignKeyNotification, object: window)
        }

        @objc private func lostKey(_ notification: Notification) { interrupted = true }

        func stillOwns(_ terminal: NSView, key: Bool) -> Bool {
            guard !interrupted, key, let window, terminal.window === window, let responder,
                  window.firstResponder === responder else { return false }
            return Self.contains(responder, in: terminal, window: window)
        }

        private static func contains(_ responder: NSResponder, in terminal: NSView, window: NSWindow) -> Bool {
            if responder === window { return window.contentView === terminal }
            return (responder as? NSView)?.isDescendant(of: terminal) == true
        }
    }

    @objc private func reopenSession() {
        if mirror != nil {
            jumpToITerm()
            return
        }
        reopenButton.isEnabled = false
        let envCopy = env
        let keyCopy = memberKey
        let focus = ReopenFocus(terminal: self, key: window?.isKeyWindow == true)
        Task { [weak self] in
            let outcome = await Task.detached(priority: .userInitiated) {
                TmuxBridge.restartSession(envCopy, key: keyCopy)
            }.value
            guard let self, !closed else { return }
            let keepFocus = focus?.stillOwns(self, key: window?.isKeyWindow == true) == true
            reopenButton.isEnabled = true
            switch outcome {
            case .alive, .resumed:
                self.reopenNote = nil
                self.connectOrShowEnded()
            case .pending:
                self.showReopenNote(.pending)
            case .probe:
                self.showReopenNote(.probe)
            case .failed:
                self.showReopenNote(.failed)
            }
            if keepFocus { self.focusTerminal() }
        }
    }

    // MARK: - LocalProcessTerminalViewDelegate

    func sizeChanged(source: LocalProcessTerminalView, newCols: Int, newRows: Int) {}

    func setTerminalTitle(source: LocalProcessTerminalView, title: String) {}

    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}

    func processTerminated(source: TerminalView, exitCode: Int32?) {
        pinnedComposer?.stop()
        endedOverlay.isHidden = false
    }
}

/// 滚轮相邻的批次可以合并，离开复制模式的输入与滚轮保持提交顺序。
private final class TerminalWheelPump: @unchecked Sendable {
    private enum Work {
        case scroll(Int)
        case action(@Sendable () -> Void)
    }

    private let queue: DispatchQueue
    private let lock = NSLock()
    private var queued: [Work] = []
    private var busy = false
    private var cancelled = false
    private var scrollingUp = false
    private var couldBeInCopyMode = false
    private let send: @Sendable (Int) -> TmuxScrollOutcome

    init(label: String, send: @escaping @Sendable (Int) -> TmuxScrollOutcome) {
        queue = DispatchQueue(label: label)
        self.send = send
    }

    func add(_ lines: Int) {
        guard lines != 0 else { return }
        enqueue(.scroll(lines))
    }

    func afterScroll(_ action: @escaping @Sendable () -> Void) {
        enqueue(.action(action))
    }

    func copyModeMayBeActive() -> Bool {
        lock.withLock {
            !cancelled && (couldBeInCopyMode || scrollingUp || queued.contains { work in
                if case .scroll(let lines) = work { return lines > 0 }
                return false
            })
        }
    }

    func clearCopyModePossibility() {
        lock.withLock { couldBeInCopyMode = false }
    }

    func cancel() {
        lock.withLock {
            cancelled = true
            queued.removeAll()
        }
    }

    private func enqueue(_ work: Work) {
        let start = lock.withLock {
            guard !cancelled else { return false }
            if case .scroll(let lines) = work, case .scroll(let previous) = queued.last {
                queued[queued.count - 1] = .scroll(previous + lines)
            } else {
                queued.append(work)
            }
            guard !busy else { return false }
            busy = true
            return true
        }
        if start { queue.async { [weak self] in self?.drain() } }
    }

    private func drain() {
        while let work = takeNext() {
            switch work {
            case .scroll(let lines):
                let outcome = lines == 0 ? .failed : send(lines)
                lock.withLock {
                    scrollingUp = false
                    if outcome == .scrolledUp { couldBeInCopyMode = true }
                    if outcome == .alternateIgnored { couldBeInCopyMode = false }
                }
            case .action(let action): action()
            }
        }
    }

    private func takeNext() -> Work? {
        lock.withLock {
            guard !cancelled, !queued.isEmpty else {
                busy = false
                return nil
            }
            let next = queued.removeFirst()
            if case .scroll(let lines) = next { scrollingUp = lines > 0 }
            return next
        }
    }
}
