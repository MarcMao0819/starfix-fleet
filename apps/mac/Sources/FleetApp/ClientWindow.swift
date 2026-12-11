import AppKit
import Foundation
import WebKit
import FleetCore

@MainActor
final class ClientWindow: NSWindow {
    override var canBecomeKey: Bool { !PreviewCapture.floatingPlaneDemo && super.canBecomeKey }

    let env: FleetEnv
    let bridge: WebBridge
    private lazy var remoteBoards = RemoteBoards(env: env, bridge: bridge)
    let modules: ModuleWindows
    private let webView: WKWebView
    private let splitView = NSSplitView()
    private let rightPane = NSView()
    private(set) var terminalShown = false
    private let previewTitle = NSTextField(labelWithString: "")
    private let closeButton = NSButton()
    private let emptyPreview = NSTextField(wrappingLabelWithString: "")
    private var terminalWindows: [String: NSWindow] = [:]
    private var companionOwnedKeys: Set<String> = []
    private weak var chatTerminal: NSWindow?
    private var preview: TerminalTab?
    var previewLanguage = SettingsStore.load(homeDirectory: HomeDirectory.current()).language ?? "zh" {
        didSet { if oldValue != previewLanguage { updatePreviewLabels() } }
    }
    private let tabContent = NSView()

    private var selectedKey: String? {
        didSet { notifySelect() }
    }
    /// 网页里正开着谁的聊天。
    private var chatKey: String? {
        didSet { notifySelect() }
    }
    private var notified: String?
    /// 客户端里正开着的成员换了（成员键；都没开是 nil）。聊天优先，没开聊天看终端页签。
    var onSelect: ((String?) -> Void)?

    private func notifySelect() {
        let key = chatKey ?? selectedKey
        guard key != notified else { return }
        notified = key
        onSelect?(key)
    }
    private let chrome = ChromeView()
    /// 点「看终端」时网页至少留 420；从浮层收回分栏时只用 56%。
    private var splitFloorsWebWidth = true
    private var placingSplit = false
    private var demoExit: (() -> Void)?
    private weak var demoBannerLabel: NSTextField?
    private weak var demoBannerButton: NSButton?
    private var isAdjustingFrame = false
    private var moveModeActive = false
    private var moveLanguage = "zh"

    private var pendingMemberOperation: [String: String]?
    private var pendingChat: [String: String]?
    /// A peer chat asked for before the page finished loading.
    private var pendingPeerChat: String?
    var onPageLoaded: (() -> Void)?

    var onReady: ((Int, Int) -> Void)? {
        didSet {
            bridge.onReady = onReady
        }
    }

    init(env: FleetEnv, moduleDefaults: UserDefaults = DisplayEnvironment.preferences.defaults,
         moduleDisplays: @escaping @MainActor () -> [RailDisplay] = { DisplayEnvironment.screens.map(\.display) },
         pointer: @escaping @MainActor () -> CGPoint = { NSEvent.mouseLocation },
         openDeliveredFile: @escaping (URL) -> Bool = { NSWorkspace.shared.open($0) }) {
        modules = ModuleWindows(defaults:moduleDefaults,displays:moduleDisplays,pointer:pointer)
        self.env = env
        self.bridge = WebBridge(env: env, openDeliveredFile: openDeliveredFile)

        let screens = DisplayEnvironment.screens.map(\.display)
        DisplayEnvironment.migrateLayout()
        let scr = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let fallback = WindowLayoutStore.defaultClientFrame(in: scr)
        let initialFrame = DisplayEnvironment.layoutStore.resolvedClientFrame(among: screens) ?? fallback

        self.webView = bridge.makeWebView(frame: NSRect(x: 0, y: 0, width: initialFrame.width, height: initialFrame.height), moduleWindows: true)

        super.init(
            contentRect: initialFrame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )

        collectionBehavior.insert(.fullScreenPrimary)
        modules.web = webView
        modules.bridge = bridge
        modules.client = self
        modules.invoke = { [weak self] method, args in self?.bridge.invoke("FleetModules", method, args) }
        webView.configuration.userContentController.addScriptMessageHandler(MemberWorkspacePicker(webView),
            contentWorld: .page, name: "memberWorkspace")
        webView.uiDelegate = modules
        bridge.onModuleMessage = { [weak self] body, source in self?.modules.receive(body, source: source) }
        title = "Starfix"
        minSize = NSSize(width: 720, height: 460)
        isReleasedWhenClosed = false
        moveModeActive = DisplayEnvironment.layoutStore.isMoveMode

        setupSplitLayout(initialWidth: initialFrame.width, initialHeight: initialFrame.height)
        modules.terminalView = rightPane
        modules.terminalChanged = { [weak self] in self?.layoutTerminal() }
        modules.onMemberPanelStateChanged = { [weak self] panel in self?.syncChatTerminal(with: panel) }
        modules.load()
        isAdjustingFrame = true
        setFrame(initialFrame, display: false)
        isAdjustingFrame = false

        bridge.onOpenTerminal = { [weak self] key, name in
            self?.openTerminalTab(key: key, fallbackName: name)
        }
        bridge.onTerminalWindow = { [weak self] key, besideChat in
            self?.presentTerminalWindow(key, besideChat: besideChat)
        }
        bridge.onRevealReportSurface = { [weak self] in
            self?.openReportSurface()
        }
        bridge.onMemberOpened = { [weak self] key in
            guard let self else { return }
            self.chatKey = key
            if self.terminalShown { self.showSelection(key) }
            self.syncChatTerminalSelection(key)
        }
        bridge.onRemoteBoardEvent = { [weak modules] method, argument in
            modules?.drawer?.engine.remoteBoardEvent(method, argument)
        }
        bridge.onRemoteMessage = { [weak self] type, body in self?.remoteBoards.handle(type, body) }
        bridge.onDocumentReplaced = { [weak modules] in modules?.discardWebPanels() }
        watchWindowEvents()
        bridge.loadPage(named: "client.html")
        watchMatters()
    }

    private var matterWatches: [URL: FleetTableWatch] = [:]
    private var matterRefresh: Task<Void, Never>?

    private func watchMatters() {
        let directory = env.fleetHome.appendingPathComponent("matters")
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        let wanted = Set([directory] + files.filter { $0.pathExtension == "jsonl" })
        matterWatches = matterWatches.filter { wanted.contains($0.key) }
        for file in wanted where matterWatches[file] == nil {
            matterWatches[file] = try? FleetTableWatch(file: file) { [weak self] in
                Task { @MainActor in self?.scheduleMatterRefresh() }
            }
        }
    }

    private func scheduleMatterRefresh() {
        guard matterRefresh == nil else { return }
        matterRefresh = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(45))
            guard let self else { return }
            watchMatters()
            bridge.invoke("Fleet", "refreshBoard", nil)
            matterRefresh = nil
        }
    }

    private var windowWatch: [NSObjectProtocol] = []
    private var hasShown = false
    private var pageLoaded = false

    /// 窗口缩到程序坞、被挡住、挪动、缩放、换屏、全屏、关闭时统一更新网页和窗口位置。
    private func watchWindowEvents() {
        let center = NotificationCenter.default
        let coverNames: [Notification.Name] = [
            NSWindow.didMiniaturizeNotification,
            NSWindow.didDeminiaturizeNotification,
            NSWindow.didChangeOcclusionStateNotification,
            NSWindow.willCloseNotification,
            NSWindow.didBecomeKeyNotification,
            NSWindow.didResignKeyNotification,
        ]
        for name in coverNames {
            windowWatch.append(center.addObserver(forName: name, object: self, queue: .main) { [weak self] _ in
                Task { @MainActor in
                    self?.pushCover()
                }
            })
        }
        let geometryNames: [Notification.Name] = [
            NSWindow.didMoveNotification,
            NSWindow.didResizeNotification,
            NSWindow.didChangeScreenNotification,
            NSWindow.didMiniaturizeNotification,
            NSWindow.didDeminiaturizeNotification,
            NSWindow.didEnterFullScreenNotification,
            NSWindow.didExitFullScreenNotification,
        ]
        for name in geometryNames {
            windowWatch.append(center.addObserver(forName: name, object: self, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.handleGeometryNotification()
                }
            })
        }
        windowWatch.append(center.addObserver(forName: NSSplitView.didResizeSubviewsNotification,
                                             object: splitView, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.updatePreviewVisibility() }
        })
        bridge.onPageLoaded = { [weak self] in
            guard let self else { return }
            self.pageLoaded = true
            self.pushCover()
            self.remoteBoards.list()
            self.bridge.invoke("FleetClient", "setMoveMode", ["active": self.moveModeActive])
            self.onPageLoaded?()
            if let operation = self.pendingMemberOperation {
                self.pendingMemberOperation = nil
                self.bridge.invoke("FleetClient", "openMemberOperation", operation)
            }
            if let peer = self.pendingPeerChat {
                self.pendingPeerChat = nil
                self.bridge.invoke("Fleet", "openPeerChat", peer)
            }
            if let pending = self.pendingChat {
                self.pendingChat = nil
                self.bridge.invoke("FleetClient", "openMember", pending)
            } else if let key = self.chatKey {
                if let member = FleetTable.read(self.env).chatMembers.first(where: { $0.key == key }) {
                    self.bridge.invoke("FleetClient", "openMember", ["key": key, "name": member.name, "restoring": true])
                } else {
                    self.chatKey = nil
                }
            }
            // Mount the floating controls after their language and conversation are restored.
            self.modules.sync()
        }
    }

    private func handleGeometryNotification() {
        guard !isAdjustingFrame, !isMiniaturized, isVisible, !styleMask.contains(.fullScreen) else { return }
        layoutTerminal()
        let screens = DisplayEnvironment.screens.map(\.display)
        _ = DisplayEnvironment.layoutStore.saveClientFrame(frame, among: screens)
    }

    private func pushCover() {
        guard hasShown || pageLoaded else { return }
        let covered = !isVisible || isMiniaturized || !occlusionState.contains(.visible)
        updatePreviewVisibility()
        bridge.invoke("FleetLive", "setCovered", ["covered": covered, "focused": !covered && isKeyWindow])
    }

    private var terminalVisible: Bool {
        if modules.panels["terminal"] != nil { return true }
        return terminalShown && chrome.cover == nil && !rightPane.isHidden &&
            (rightPane.superview !== splitView || !splitView.isSubviewCollapsed(rightPane))
    }

    func refreshPreviewPolicy() {
        updatePreviewVisibility()
        if !fleetFeatures.preview.enabled { ITermPreviewConnection.shared.shutdown() }
    }

    private func updatePreviewVisibility() {
        preview?.enablePreview(terminalVisible)
    }

    override func orderFront(_ sender: Any?) {
        hasShown = true
        super.orderFront(sender)
        pushCover()
    }

    override func orderFrontRegardless() {
        hasShown = true
        super.orderFrontRegardless()
        pushCover()
    }

    override func makeKeyAndOrderFront(_ sender: Any?) {
        hasShown = true
        super.makeKeyAndOrderFront(sender)
        pushCover()
    }

    override func orderOut(_ sender: Any?) {
        super.orderOut(sender)
        pushCover()
    }

    func setMoveMode(_ active: Bool, language: String) {
        moveModeActive = active
        moveLanguage = language
        modules.language = language
        modules.editing = active && fleetFeatures.modules.enabled
        modules.load()
        layoutTerminal()
        bridge.invoke("FleetClient", "setMoveMode", ["active": active])
    }

    func applyTargetFrame(_ target: CGRect) {
        isAdjustingFrame = true
        setFrame(target, display: true)
        isAdjustingFrame = false
    }

    func resetPosition(among screens: [RailDisplay]) {
        modules.load(reset: true)
        guard let target = DisplayEnvironment.layoutStore.resolvedClientFrame(among: screens) else { return }
        applyTargetFrame(target)
    }

    func setBoardURL(_ url: URL) {
        bridge.setBoardURL(url)
    }

    /// 把客户端叫到前面（关掉过的也重新开）。
    func present() {
        NSApp.activate()
        makeKeyAndOrderFront(nil)
    }

    /// 从抽屉点头像：先把客户端叫出来，再打开这个人的聊天。
    func presentMemberOperation(_ action: String, key: String) {
        guard action == "create" || (action == "close" && !key.isEmpty) else { return }
        var request = ["action": action, "key": key]
        if !isVisible, modules.prefersFloatingSurface,
           modules.revealFloatingModules(preferring: ["tree", "member", "composer"], focus: true) {
            NSApp.activate()
            request["floating"] = "1"
        } else {
            if isMiniaturized { deminiaturize(nil) }
            present()
        }
        if bridge.pageLoaded { bridge.invoke("FleetClient", "openMemberOperation", request) }
        else { pendingMemberOperation = request }
    }

    /// 打开书记日报：若日报模块已独立外置在桌面，直接展开并聚焦该浮窗，不强拉主窗口。
    func openReportSurface() {
        if modules.revealFloatingModules(preferring: ["report"], focus: true) {
            return
        }
        if isMiniaturized { deminiaturize(nil) }
        present()
    }

    func presentChat(key: String, name: String?) {
        present()
        selectChat(key: key, name: name)
    }

    /// 从屏幕边成员栏点头像：若桌面已有外置对话或输入框浮窗，直接切换对话并唤起浮窗，不拉出主窗口。
    func openMemberSurface(key: String, name: String?) {
        if modules.revealFloatingModules(preferring: ["member", "composer"], focus: true) {
            selectChat(key: key, name: name)
            return
        }
        presentChat(key: key, name: name)
    }

    /// 外舰对话和它的输入框都在主窗。
    func openPeerChat(_ peerID: String) {
        if isMiniaturized { deminiaturize(nil) }
        present()
        if bridge.pageLoaded { bridge.invoke("Fleet", "openPeerChat", peerID) } else { pendingPeerChat = peerID }
    }

    /// 极简模式下优先唤起桌面浮窗，不强行拉出主窗口；否则照常打开主窗口。
    func presentPreferredSurface() {
        if modules.prefersFloatingSurface,
           modules.revealFloatingModules(preferring: ["composer", "member", "status", "quota", "matters", "board", "report"], focus: true) {
            return
        }
        present()
    }

    func selectChat(key: String, name: String?) {
        let target = ["key": key, "name": name ?? ""]
        if bridge.pageLoaded {
            bridge.invoke("FleetClient", "openMember", target)
        } else {
            pendingChat = target
        }
    }

    /// 从聊天里的「看终端」进来：先把客户端叫出来，再开那个成员的页签。
    func presentTerminal(key: String, name: String?) {
        present()
        bridge.invoke("FleetClient", "openMember", ["key": key, "name": name ?? ""])
        openTerminalTab(key: key, fallbackName: name)
    }

    /// 从灵动岛点某个人或某条事：打开客户端并滚到那一条。
    func presentItem(kind: String, id: String, name: String) {
        present()
        bridge.invoke("FleetClient", "focus", ["kind": kind, "id": id, "name": name])
    }

    /// 「看终端 / 切到终端」：主窗口里的终端把主窗口叫到前面；拆出去的模块拉到最前，贴边收着的先弹出来。
    func openTerminalTab(key: String, fallbackName: String? = nil) {
        ensureRightPaneVisible()
        if modules.panels["terminal"] != nil {
            modules.revealTerminal()
        } else {
            present()
        }
        showSelection(key, retry: true)
        preview?.focusTerminal()
    }

    func presentTerminalWindow(_ key: String, besideChat: Bool) {
        guard let member = FleetTable.read(env).terminalMembers.first(where: { $0.key == key }),
              besideChat || member.backend == "tmux" else { return }
        let anchor = besideChat ? modules.panels["member"] : nil
        guard !besideChat || anchor != nil else { return }
        if !besideChat { companionOwnedKeys.remove(key) }
        if let existing = terminalWindows[key] {
            (existing.contentView as? TerminalTab)?.language = previewLanguage
            if let anchor {
                attachTerminal(existing, to: anchor)
                if existing.isMiniaturized { existing.deminiaturize(nil) }
            }
            FloatingAppActivation.activateIfNeeded(for: existing)
            existing.makeKeyAndOrderFront(nil)
            return
        }
        let host: NSWindow = anchor ?? self
        let visible = (host.screen ?? NSScreen.main)?.visibleFrame
            ?? CGRect(x: 0, y: 0, width: 1440, height: 900)
        let placed = TerminalWindowPlacement.frame(beside: host.frame, visible: visible, fitBeside: besideChat)
        let window = NSWindow(contentRect: placed, styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .aqua)
        window.backgroundColor = .white
        window.isReleasedWhenClosed = false
        window.title = member.name
        let terminal = TerminalTab(env: env, key: key, name: member.name, frame: NSRect(origin: .zero, size: placed.size))
        terminal.language = previewLanguage
        window.contentView = terminal
        if besideChat { companionOwnedKeys.insert(key) }
        terminalWindows[key] = window
        NotificationCenter.default.addObserver(self, selector: #selector(terminalWindowClosed(_:)),
                                               name: NSWindow.willCloseNotification, object: window)
        window.setFrame(placed, display: false)
        if let anchor { attachTerminal(window, to: anchor) }
        window.makeKeyAndOrderFront(nil)
        FloatingAppActivation.activateIfNeeded(for: window)
        terminal.focusTerminal()
    }

    func syncChatTerminalSelection(_ key: String?) {
        guard let current = chatTerminal,
              let currentTab = current.contentView as? TerminalTab,
              currentTab.memberKey != key else { return }
        let wasCompanionOwned = companionOwnedKeys.contains(currentTab.memberKey)
        if let key, !key.isEmpty, modules.panels["member"] != nil,
           FleetTable.read(env).terminalMembers.contains(where: { $0.key == key }) {
            presentTerminalWindow(key, besideChat: true)
            return
        }
        modules.panels["member"]?.companionGeometryChanged = nil
        current.level = .normal
        chatTerminal = nil
        if wasCompanionOwned {
            current.close()
        }
    }

    func syncChatTerminal(with panel: ModulePanel?) {
        guard let panel else {
            if let current = chatTerminal {
                let prevKey = (current.contentView as? TerminalTab)?.memberKey
                current.level = .normal
                chatTerminal = nil
                if let prevKey, companionOwnedKeys.contains(prevKey) {
                    current.close()
                }
            }
            return
        }
        chatTerminal?.level = panel.level
    }

    func attachTerminal(_ terminal: NSWindow, to chat: ModulePanel) {
        if let previous = chatTerminal, previous !== terminal {
            let prevKey = (previous.contentView as? TerminalTab)?.memberKey
            previous.level = .normal
            chatTerminal = nil
            if let prevKey, companionOwnedKeys.contains(prevKey) {
                previous.close()
            }
        }
        chatTerminal = terminal
        terminal.level = chat.level

        Self.placeTerminal(terminal, beside: chat)
        // The chat is a nonactivating panel. Its companion must surface even when another app is active.
        terminal.orderFrontRegardless()
        chat.companionGeometryChanged = { [weak self, weak terminal, weak chat] previous in
            guard let self, let terminal, let chat, chat.frame != previous,
                  chat === modules.panels["member"], terminal === chatTerminal else { return }
            Self.placeTerminal(terminal, beside: chat)
        }
    }

    private static func placeTerminal(_ terminal: NSWindow, beside chat: ModulePanel) {
        guard let visible = chat.screen?.visibleFrame else { return }
        let frame = TerminalWindowPlacement.frame(beside: chat.frame, visible: visible,
                                                  size: terminal.frame.size, fitBeside: true)
        if frame != terminal.frame { terminal.setFrame(frame, display: true) }
    }

    @objc private func terminalWindowClosed(_ notification: Notification) {
        guard let window = notification.object as? NSWindow, let terminal = window.contentView as? TerminalTab else { return }
        if window === chatTerminal {
            modules.panels["member"]?.companionGeometryChanged = nil
            chatTerminal = nil
        }
        companionOwnedKeys.remove(terminal.memberKey)
        terminal.closeTab()
        terminalWindows.removeValue(forKey: terminal.memberKey)
        NotificationCenter.default.removeObserver(self, name: NSWindow.willCloseNotification, object: window)
    }

    func refreshPreviewBinding() {
        if terminalShown { showSelection(chatKey ?? selectedKey) }
    }

    private func showSelection(_ key: String?, retry: Bool = false) {
        let member = FleetTable.read(env).terminalMembers.first { $0.key == key }
        if let member, let preview, let previous = preview.connectedMember,
           member.key == previous.key, member.backend == previous.backend,
           member.iterm == previous.iterm, member.tmuxSession == previous.tmuxSession,
           member.name == previous.name {
            if retry && preview.needsReconnect { preview.connectOrShowEnded() }
            return
        }
        preview?.closeTab()
        preview?.removeFromSuperview()
        preview = nil
        selectedKey = key
        if let member {
            rightPane.layoutSubtreeIfNeeded()
            let initialBounds = tabContent.bounds.width > 0 && tabContent.bounds.height > 0
                ? tabContent.bounds
                : NSRect(x: 0, y: 0, width: max(320, rightPane.bounds.width), height: max(240, rightPane.bounds.height - 36))
            let tab = TerminalTab(env: env, key: member.key, name: member.name, frame: initialBounds)
            tab.translatesAutoresizingMaskIntoConstraints = false
            tab.enablePreview(terminalVisible)
            preview = tab
            tabContent.addSubview(tab)
            NSLayoutConstraint.activate([
                tab.topAnchor.constraint(equalTo: tabContent.topAnchor),
                tab.leadingAnchor.constraint(equalTo: tabContent.leadingAnchor),
                tab.trailingAnchor.constraint(equalTo: tabContent.trailingAnchor),
                tab.bottomAnchor.constraint(equalTo: tabContent.bottomAnchor),
            ])
        }
        updatePreviewLabels()
    }

    private func updatePreviewLabels() {
        closeButton.setAccessibilityLabel(L("关闭预览", "Close preview", previewLanguage))
        preview?.language = previewLanguage
        for window in terminalWindows.values {
            (window.contentView as? TerminalTab)?.language = previewLanguage
        }
        modules.panels["terminal"]?.title = L("原生终端", "Terminal", previewLanguage)
        demoBannerLabel?.stringValue = L("这是演示", "Demo mode", previewLanguage)
        demoBannerButton?.title = L("退出演示", "Exit demo", previewLanguage)
        (chrome.cover as? WelcomeCard)?.updateLanguage(previewLanguage)
        previewTitle.stringValue = preview?.memberName ?? L("终端预览", "Terminal preview", previewLanguage)
        emptyPreview.stringValue = L("当前选择没有可预览的终端。", "There is no terminal for this selection.", previewLanguage)
        emptyPreview.isHidden = preview != nil
    }

    func teardown() {
        modules.teardown()
        for window in Array(terminalWindows.values) { window.close() }
        matterRefresh?.cancel()
        matterRefresh = nil
        matterWatches.removeAll()
        remoteBoards.stopAll()
        for token in windowWatch {
            NotificationCenter.default.removeObserver(token)
        }
        windowWatch.removeAll()
        preview?.closeTab()
        preview = nil
        orderOut(nil)
    }

    private func setupSplitLayout(initialWidth: CGFloat, initialHeight: CGFloat) {
        splitView.frame = NSRect(x: 0, y: 0, width: initialWidth, height: initialHeight)
        splitView.isVertical = true
        splitView.dividerStyle = .thin
        splitView.autoresizingMask = [.width, .height]
        // 细分隔条会给子视图写 1 点宽的自动布局边。网页自带安全区，两条对不上。
        // 窗口本来按帧排，这里关掉分栏的自动布局，右侧终端改由 placeSplitPanes 贴到右边。
        splitView.arrangesAllSubviews = false

        let parked = TerminalSplitLayout.frames(
            in: splitView.bounds, shown: false, thickness: splitView.dividerThickness, floorWebWidth: true)
        webView.frame = parked.web
        webView.autoresizingMask = [.width, .height]

        rightPane.appearance = NSAppearance(named: .aqua)
        rightPane.wantsLayer = true
        rightPane.layer?.backgroundColor = NSColor.white.cgColor
        rightPane.frame = parked.terminal
        rightPane.autoresizingMask = [.minXMargin, .height]
        rightPane.isHidden = true

        let hairlineColor = NSColor(srgbRed: 227.0 / 255, green: 230.0 / 255, blue: 236.0 / 255, alpha: 1).cgColor

        let barContainer = NSView()
        barContainer.translatesAutoresizingMaskIntoConstraints = false
        barContainer.wantsLayer = true
        barContainer.layer?.backgroundColor = NSColor(srgbRed: 250.0 / 255, green: 250.0 / 255, blue: 251.0 / 255, alpha: 1).cgColor

        let barBottomBorder = NSView()
        barBottomBorder.translatesAutoresizingMaskIntoConstraints = false
        barBottomBorder.wantsLayer = true
        barBottomBorder.layer?.backgroundColor = hairlineColor
        barContainer.addSubview(barBottomBorder)

        let paneLeftBorder = NSView()
        paneLeftBorder.translatesAutoresizingMaskIntoConstraints = false
        paneLeftBorder.wantsLayer = true
        paneLeftBorder.layer?.backgroundColor = hairlineColor

        previewTitle.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        previewTitle.textColor = NSColor(srgbRed: 27.0 / 255, green: 29.0 / 255, blue: 33.0 / 255, alpha: 1)
        previewTitle.lineBreakMode = .byTruncatingTail
        previewTitle.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        previewTitle.setContentHuggingPriority(.defaultLow, for: .horizontal)

        closeButton.title = "×"
        if let icon = NSImage(systemSymbolName: "xmark", accessibilityDescription: nil) {
            let config = NSImage.SymbolConfiguration(pointSize: 11.5, weight: .semibold)
            closeButton.image = icon.withSymbolConfiguration(config) ?? icon
            closeButton.imagePosition = .imageOnly
        }
        closeButton.target = self
        closeButton.action = #selector(closePreview)
        closeButton.isBordered = false
        closeButton.contentTintColor = NSColor(srgbRed: 105.0 / 255, green: 112.0 / 255, blue: 123.0 / 255, alpha: 1)
        closeButton.setContentCompressionResistancePriority(.required, for: .horizontal)
        closeButton.setContentHuggingPriority(.required, for: .horizontal)
        closeButton.translatesAutoresizingMaskIntoConstraints = false

        let header = NSStackView(views: [previewTitle, closeButton])
        header.orientation = .horizontal
        header.alignment = .centerY
        header.distribution = .fill
        header.spacing = 8
        header.translatesAutoresizingMaskIntoConstraints = false
        barContainer.addSubview(header)
        NSLayoutConstraint.activate([
            closeButton.widthAnchor.constraint(equalToConstant: 26),
            closeButton.heightAnchor.constraint(equalToConstant: 26),
            header.leadingAnchor.constraint(equalTo: barContainer.leadingAnchor, constant: 12),
            header.trailingAnchor.constraint(equalTo: barContainer.trailingAnchor, constant: -8),
            header.centerYAnchor.constraint(equalTo: barContainer.centerYAnchor),
            barBottomBorder.leadingAnchor.constraint(equalTo: barContainer.leadingAnchor),
            barBottomBorder.trailingAnchor.constraint(equalTo: barContainer.trailingAnchor),
            barBottomBorder.bottomAnchor.constraint(equalTo: barContainer.bottomAnchor),
            barBottomBorder.heightAnchor.constraint(equalToConstant: 1),
        ])

        tabContent.translatesAutoresizingMaskIntoConstraints = false
        tabContent.wantsLayer = true
        tabContent.layer?.backgroundColor = NSColor.white.cgColor

        emptyPreview.font = NSFont.systemFont(ofSize: 13)
        emptyPreview.textColor = NSColor(srgbRed: 95.0 / 255, green: 102.0 / 255, blue: 114.0 / 255, alpha: 1)
        emptyPreview.translatesAutoresizingMaskIntoConstraints = false
        tabContent.addSubview(emptyPreview)
        NSLayoutConstraint.activate([
            emptyPreview.centerXAnchor.constraint(equalTo: tabContent.centerXAnchor),
            emptyPreview.centerYAnchor.constraint(equalTo: tabContent.centerYAnchor),
        ])
        rightPane.addSubview(barContainer)
        rightPane.addSubview(tabContent)
        rightPane.addSubview(paneLeftBorder)
        NSLayoutConstraint.activate([
            barContainer.topAnchor.constraint(equalTo: rightPane.topAnchor),
            barContainer.leadingAnchor.constraint(equalTo: rightPane.leadingAnchor),
            barContainer.trailingAnchor.constraint(equalTo: rightPane.trailingAnchor),
            barContainer.heightAnchor.constraint(equalToConstant: 36),
            tabContent.topAnchor.constraint(equalTo: barContainer.bottomAnchor),
            tabContent.leadingAnchor.constraint(equalTo: rightPane.leadingAnchor),
            tabContent.trailingAnchor.constraint(equalTo: rightPane.trailingAnchor),
            tabContent.bottomAnchor.constraint(equalTo: rightPane.bottomAnchor),
            paneLeftBorder.topAnchor.constraint(equalTo: rightPane.topAnchor),
            paneLeftBorder.bottomAnchor.constraint(equalTo: rightPane.bottomAnchor),
            paneLeftBorder.leadingAnchor.constraint(equalTo: rightPane.leadingAnchor),
            paneLeftBorder.widthAnchor.constraint(equalToConstant: 1),
        ])

        splitView.addSubview(webView)
        splitView.addSubview(rightPane)

        chrome.frame = NSRect(x: 0, y: 0, width: initialWidth, height: initialHeight)
        chrome.autoresizingMask = [.width, .height]
        chrome.split = splitView
        chrome.onLayout = { [weak self] in self?.placeSplitPanes() }
        chrome.addSubview(splitView)
        contentView = chrome
    }

    /// 分栏不再自动排子视图。终端开着时网页留在左边，终端贴住右边；收起时网页铺满。
    private func placeSplitPanes() {
        guard !placingSplit else { return }
        placingSplit = true
        defer { placingSplit = false }
        let hosted = rightPane.superview === splitView
        let shown = hosted && terminalShown && !rightPane.isHidden
        let frames = TerminalSplitLayout.frames(
            in: splitView.bounds, shown: shown, thickness: splitView.dividerThickness,
            floorWebWidth: splitFloorsWebWidth)
        let webMask: NSView.AutoresizingMask = shown ? [.height] : [.width, .height]
        if webView.autoresizingMask != webMask { webView.autoresizingMask = webMask }
        if webView.frame != frames.web { webView.frame = frames.web }
        guard hosted else { return }
        let paneMask: NSView.AutoresizingMask = [.minXMargin, .height]
        if rightPane.autoresizingMask != paneMask { rightPane.autoresizingMask = paneMask }
        if rightPane.frame != frames.terminal { rightPane.frame = frames.terminal }
    }

    func showCover(_ view: NSView) {
        chrome.cover?.removeFromSuperview()
        view.translatesAutoresizingMaskIntoConstraints = true
        (view as? WelcomeCard)?.updateLanguage(previewLanguage)
        preview?.enablePreview(false)
        chrome.cover = view
        chrome.addSubview(view)
        chrome.needsLayout = true
    }

    func hideCover() {
        chrome.cover?.removeFromSuperview()
        chrome.cover = nil
        updatePreviewVisibility()
        chrome.needsLayout = true
    }

    func showDemoBanner(onExit: @escaping () -> Void) {
        demoExit = onExit
        chrome.banner?.removeFromSuperview()
        let bar = NSView()
        bar.wantsLayer = true
        bar.layer?.backgroundColor = NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 1).cgColor
        let label = NSTextField(labelWithString: L("这是演示", "Demo mode", previewLanguage))
        label.textColor = .white
        label.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        let button = NSButton(title: L("退出演示", "Exit demo", previewLanguage), target: self, action: #selector(exitDemo))
        button.isBordered = false
        button.contentTintColor = .white
        button.font = NSFont.systemFont(ofSize: 13, weight: .bold)
        demoBannerLabel = label
        demoBannerButton = button
        let row = NSStackView(views: [label, button])
        row.orientation = .horizontal
        row.spacing = 12
        row.translatesAutoresizingMaskIntoConstraints = false
        bar.addSubview(row)
        NSLayoutConstraint.activate([
            row.centerXAnchor.constraint(equalTo: bar.centerXAnchor),
            row.centerYAnchor.constraint(equalTo: bar.centerYAnchor),
        ])
        chrome.banner = bar
        chrome.addSubview(bar)
        chrome.needsLayout = true
    }

    func hideDemoBanner() {
        demoExit = nil
        demoBannerLabel = nil
        demoBannerButton = nil
        chrome.banner?.removeFromSuperview()
        chrome.banner = nil
        chrome.needsLayout = true
    }

    @objc private func exitDemo() {
        demoExit?()
    }

    private func layoutTerminal() {
        let state = modules.placements["terminal"]
        if state != nil { terminalShown = true }
        let outside = state?.desktop == true
        if let state, outside {
            if modules.panels["terminal"] == nil {
                rightPane.removeFromSuperview()
                modules.install(ModulePanel(view: rightPane), id: "terminal", frame: state.rect.cgRect,
                                name: L("原生终端", "Terminal", previewLanguage))
            }
            rightPane.isHidden = false
            placeSplitPanes()
        } else {
            modules.removeTerminal(forget: false)
            let overlay = terminalShown && (modules.editing || state != nil)
            let host: NSView = overlay ? chrome : splitView
            if rightPane.superview !== host {
                rightPane.removeFromSuperview()
                host.addSubview(rightPane)
                rightPane.autoresizingMask = host === splitView ? [.minXMargin, .height] : [.width, .height]
                if !overlay && terminalShown { splitFloorsWebWidth = false }
            }
            rightPane.isHidden = !terminalShown || (overlay && modules.editing)
            if overlay, let r = state?.rect.cgRect {
                let a = webView.bounds
                rightPane.frame = webView.convert(CGRect(x: r.minX*a.width, y:(webView.isFlipped ? r.minY : 1-r.maxY)*a.height,
                                                       width:r.width*a.width,height:r.height*a.height), to:chrome)
            }
            placeSplitPanes()
        }
        bridge.invoke("FleetClient", "setTerminalVisible", ["visible": terminalShown && !rightPane.isHidden])
        bridge.invoke("FleetModules", "terminal", ["visible": terminalShown && !outside && modules.editing])
        updatePreviewVisibility()
    }

    private func ensureRightPaneVisible() {
        guard !terminalShown else {
            rightPane.layoutSubtreeIfNeeded()
            return
        }
        terminalShown = true
        splitFloorsWebWidth = true
        layoutTerminal()
        // 收回分栏时 layoutTerminal 会改成只按比例。点「看终端」仍要至少留出网页宽度。
        splitFloorsWebWidth = true
        if rightPane.superview === splitView {
            placeSplitPanes()
        }
        rightPane.layoutSubtreeIfNeeded()
    }

    @objc func closePreview() {
        preview?.closeTab()
        preview?.removeFromSuperview()
        preview = nil
        selectedKey = nil
        terminalShown = false
        splitFloorsWebWidth = true
        bridge.invoke("FleetClient", "setTerminalVisible", ["visible": false])
        modules.removeTerminal(forget: true)
        modules.sync()
        rightPane.isHidden = true
        placeSplitPanes()
    }
}

@MainActor
private final class ChromeView: NSView {
    weak var split: NSSplitView?
    weak var banner: NSView?
    weak var cover: NSView?
    var onLayout: (() -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func layout() {
        super.layout()
        let bannerHeight: CGFloat = banner == nil ? 0 : 36
        banner?.frame = NSRect(x: 0, y: bounds.height - bannerHeight, width: bounds.width, height: bannerHeight)
        let body = NSRect(x: 0, y: 0, width: bounds.width, height: max(0, bounds.height - bannerHeight))
        split?.frame = body
        cover?.frame = body
        onLayout?()
    }
}
