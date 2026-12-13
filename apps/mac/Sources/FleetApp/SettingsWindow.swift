import AppKit
import FleetCore

enum ComposerAccessory: String, CaseIterable {
    case settings, handoff, quota, members, questions, bubbles, move
    var feature: FleetFeature {
        switch self {
        case .settings: fleetFeatures.dockSettings
        case .handoff: fleetFeatures.dockHandoff
        case .quota: fleetFeatures.dockQuota
        case .members: fleetFeatures.dockMembers
        case .questions: fleetFeatures.dockQuestions
        case .bubbles: fleetFeatures.replyBubbles
        case .move: fleetFeatures.dockMove
        }
    }
    func title(_ lang: String) -> String { L(feature.zh, feature.en, lang) }
    func visible(in defaults: UserDefaults) -> Bool { feature.enabled(in: defaults) }
    func set(_ visible: Bool, in defaults: UserDefaults) { feature.set(visible, in: defaults) }
}

@MainActor
final class SettingsController: NSObject {
    static let defaultWindowSize = NSSize(width: 760, height: 620)
    static let minimumWindowSize = NSSize(width: 390, height: 320)
    static let narrowBreakpoint: CGFloat = 580
    static let sidebarWidth: CGFloat = 216

    let window: NSWindow
    var motion: SettingsMotionPolicy
    var onSaved: ((String) -> Void)?
    var onITermPreferenceChanged: (() -> Void)?
    var onAccessoriesChanged: (() -> Void)?
    var onPermissions: (() -> Void)?
    @objc func openPermissions() { onPermissions?() }
    var onInitializeFleet: (() -> Void)?
    @objc func initializeFleet() { onInitializeFleet?() }
    var onRelaunch: (() -> Void)?
    var onFeatureChanged: ((FleetFeature) -> Void)?
    var onDisplayChoice: ((DisplayChoice) -> Void)?
    var diagnosticHome: () -> String? = { nil }

    private(set) var selectedCategory: SettingsCategory = .general
    private(set) var isNarrowMode = false
    var cardsById: [String: SettingsCardView] = [:]

    private let rootView = SettingsRootView()
    private let sidebarSurface = SettingsSurfaceView(role: .sidebar, borderEdge: .trailing)
    private var sidebarWidthConstraint: NSLayoutConstraint!
    private var sidebarItems: [SettingsCategory: SettingsSidebarItemView] = [:]

    private let narrowBar = SettingsSurfaceView(role: .sidebar, borderEdge: .bottom)
    private var narrowBarHeightConstraint: NSLayoutConstraint!
    private let narrowCategoryPopup = NSPopUpButton()

    private let mainCanvas = SettingsSurfaceView(role: .canvas)
    private let scrollView = NSScrollView()
    private let documentView = SettingsDocument()
    let pagesContainer = NSStackView()
    var pageViews: [SettingsCategory: NSStackView] = [:]
    var pageHeaders: [SettingsCategory: (title: NSTextField, subtitle: NSTextField)] = [:]

    private let footerSurface = SettingsSurfaceView(role: .footer, borderEdge: .top)
    let statusBanner = SettingsStatusBanner()
    private let footerHintLabel = NSTextField(labelWithString: "")
    private let saveButton = NSButton()
    private let relaunchButton = NSButton()
    private let permissionsButton = NSButton()

    let homeField = SettingsPathTextField()
    let tmuxField = SettingsPathTextField()
    let tokensField = SettingsPathTextField()
    let quotaField = SettingsPathTextField()
    let providerButton = NSButton()
    let followComposer = NSPopUpButton()
    let languagePopup = NSPopUpButton()

    var featureButtons: [(NSButton, FleetFeature)] = []
    var switches: [(NSButton, DisplayChoice)] = []
    var pickers: [(NSPopUpButton, [DisplayChoice])] = []
    var responsiveRows: [(stack: NSStackView, spacer: NSView?)] = []
    var wrappingNotes: [(label: NSTextField, extraInset: CGFloat)] = []
    var translations: [(String) -> Void] = []

    let quotaAlertToggle = NSButton(checkboxWithTitle: "", target: nil, action: nil)
    var quotaLevelFields: [(SettingsValidatedTextField, QuotaAlertSettings.Span)] = []
    var quotaLevelErrors: [QuotaAlertSettings.Span: QuotaAlertSettings.LevelError] = [:]
    var quotaErrorBanners: [QuotaAlertSettings.Span: SettingsInlineErrorBanner] = [:]
    let quotaPushPopup = NSPopUpButton()
    let apiPage = APIAllowancePage()

    var lang: String
    /// 同事书记卡片：随包 host_send.py 所在的脚本目录（测试换成临时目录）、卡片里的容器、上次按哪个目录、语言、推送开关和主机密钥文件建的。
    var peerScriptsDir: () -> URL? = { PeerHostSettings.bundledScripts() }
    var peerPushUpdates: Bool = PeerFeatures.pushUpdate
    var peerHostKeyFiles: [URL] = HostKeyFingerprint.systemFiles
    let peerSecretaryHost = NSView()
    var peerSecretaryKey: String?
    private let settingsHome: String
    private let preferences: DisplayPreferences
    private var lastAppliedWidth: CGFloat = 0

    init(
        language: String,
        preferences: DisplayPreferences = DisplayEnvironment.preferences,
        settingsHome: String = HomeDirectory.current(),
        motion: SettingsMotionPolicy = .system
    ) {
        self.settingsHome = settingsHome
        self.preferences = preferences
        self.motion = motion
        self.lang = language
        window = NSWindow(
            contentRect: NSRect(origin: .zero, size: Self.defaultWindowSize),
            styleMask: [.titled, .closable, .resizable],
            backing: .buffered,
            defer: false
        )
        super.init()

        translations.append { [weak self] in self?.window.title = L("Starfix 设置", "Starfix Settings", $0) }
        window.isReleasedWhenClosed = false
        window.contentMinSize = Self.minimumWindowSize

        rootView.frame = window.contentLayoutRect
        rootView.onLayout = { [weak self] in self?.syncResponsiveLayout(animated: false) }
        window.contentView = rootView

        buildShell()
        buildPages()
        buildFooter()
        activateShellConstraints()

        for name in [UserDefaults.didChangeNotification, NSApplication.didChangeScreenParametersNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(refreshControls), name: name, object: nil)
        }
        NotificationCenter.default.addObserver(self, selector: #selector(windowDidResize), name: NSWindow.didResizeNotification, object: window)
        NotificationCenter.default.addObserver(self, selector: #selector(clearAPIInputs), name: NSWindow.willCloseNotification, object: window)

        updateLanguage(language)
        selectCategory(.general, animated: false)
        reload()
        syncResponsiveLayout(animated: false)
        window.center()
    }

    func show() {
        reload()
        if selectedCategory == .apiAllowance { apiPage.refresh() }
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    func sectionCard(id: String) -> SettingsCardView? {
        cardsById[id]
    }

    func selectCategory(_ category: SettingsCategory, animated: Bool = true) {
        let changed = selectedCategory != category
        if selectedCategory == .apiAllowance && changed { clearAPIInputs() }
        selectedCategory = category
        saveButton.isHidden = category == .apiAllowance
        footerHintLabel.isHidden = category == .apiAllowance || window.contentLayoutRect.width < 540
        if category == .apiAllowance && changed { apiPage.refresh() }
        for (cat, item) in sidebarItems {
            item.setSelected(cat == category)
        }
        if let idx = SettingsCategory.allCases.firstIndex(of: category), idx < narrowCategoryPopup.numberOfItems {
            narrowCategoryPopup.selectItem(at: idx)
        }

        for (cat, page) in pageViews {
            let show = (cat == category)
            if show {
                page.isHidden = false
                if changed && animated && motion.duration(for: .categorySwitch) > 0 {
                    page.alphaValue = 0
                } else {
                    page.alphaValue = 1
                }
            } else {
                page.isHidden = true
                page.alphaValue = 0
            }
        }

        scrollView.contentView.scroll(to: .zero)
        scrollView.reflectScrolledClipView(scrollView.contentView)

        if changed, let targetPage = pageViews[category] {
            motion.perform(.categorySwitch, animated: animated) {
                targetPage.animator().alphaValue = 1
            }
        }
        rootView.needsLayout = true
    }

    @objc private func clearAPIInputs() {
        apiPage.clearInputs()
        statusBanner.update(kind: .hidden, message: "", motion: motion, animated: false)
    }

    /// Connections & updates with the peer secretary card scrolled into view; the page's「来话设置」lands here.
    func focusPeerSecretary() {
        selectCategory(.connections, animated: false)
        guard let card = sectionCard(id: "connections.peerSecretary") else { return }
        rootView.layoutSubtreeIfNeeded()
        card.scrollToVisible(card.bounds)
    }

    func updateLanguage(_ language: String) {
        lang = language
        translations.forEach { $0(language) }
        rebuildNarrowCategoryPopup()
        languagePopup.selectItem(at: lang == "en" ? 1 : 0)
        refreshControls()
        syncResponsiveLayout(animated: false)
    }

    // MARK: - Shell Construction

    private func buildShell() {
        let sidebarStack = NSStackView()
        sidebarStack.orientation = .vertical
        sidebarStack.alignment = .leading
        sidebarStack.spacing = 4
        sidebarStack.translatesAutoresizingMaskIntoConstraints = false
        sidebarSurface.addSubview(sidebarStack)

        for category in SettingsCategory.allCases {
            let item = SettingsSidebarItemView(category: category) { [weak self] selected in
                self?.selectCategory(selected, animated: true)
            }
            item.identifier = NSUserInterfaceItemIdentifier("settings.nav." + category.rawValue)
            translations.append { item.title = category.title($0) }
            sidebarItems[category] = item
            sidebarStack.addArrangedSubview(item)
            item.widthAnchor.constraint(equalTo: sidebarStack.widthAnchor).isActive = true
        }

        NSLayoutConstraint.activate([
            sidebarStack.topAnchor.constraint(equalTo: sidebarSurface.topAnchor, constant: 14),
            sidebarStack.leadingAnchor.constraint(equalTo: sidebarSurface.leadingAnchor, constant: 8),
            sidebarStack.trailingAnchor.constraint(equalTo: sidebarSurface.trailingAnchor, constant: -8),
        ])

        narrowCategoryPopup.translatesAutoresizingMaskIntoConstraints = false
        narrowCategoryPopup.identifier = NSUserInterfaceItemIdentifier("settings.nav.narrowPopup")
        narrowCategoryPopup.target = self
        narrowCategoryPopup.action = #selector(pickNarrowCategory(_:))
        narrowBar.addSubview(narrowCategoryPopup)
        NSLayoutConstraint.activate([
            narrowCategoryPopup.leadingAnchor.constraint(equalTo: narrowBar.leadingAnchor, constant: 14),
            narrowCategoryPopup.trailingAnchor.constraint(equalTo: narrowBar.trailingAnchor, constant: -14),
            narrowCategoryPopup.centerYAnchor.constraint(equalTo: narrowBar.centerYAnchor),
        ])

        scrollView.translatesAutoresizingMaskIntoConstraints = false
        scrollView.hasVerticalScroller = true
        scrollView.drawsBackground = false
        documentView.translatesAutoresizingMaskIntoConstraints = false
        scrollView.documentView = documentView

        pagesContainer.orientation = .vertical
        pagesContainer.alignment = .leading
        pagesContainer.spacing = 0
        pagesContainer.translatesAutoresizingMaskIntoConstraints = false
        documentView.addSubview(pagesContainer)
        mainCanvas.addSubview(scrollView)

        rootView.addSubview(sidebarSurface)
        rootView.addSubview(narrowBar)
        rootView.addSubview(mainCanvas)
        rootView.addSubview(footerSurface)
    }

    private func buildFooter() {
        let footerStack = NSStackView()
        footerStack.orientation = .vertical
        footerStack.alignment = .leading
        footerStack.spacing = 8
        footerStack.translatesAutoresizingMaskIntoConstraints = false

        footerStack.addArrangedSubview(statusBanner)
        statusBanner.widthAnchor.constraint(equalTo: footerStack.widthAnchor).isActive = true

        permissionsButton.bezelStyle = .rounded
        permissionsButton.target = self
        permissionsButton.action = #selector(openPermissions)
        permissionsButton.setContentHuggingPriority(.required, for: .horizontal)
        translations.append { [weak self] in self?.permissionsButton.title = L("权限…", "Permissions…", $0) }

        relaunchButton.bezelStyle = .rounded
        relaunchButton.target = self
        relaunchButton.action = #selector(relaunch)
        relaunchButton.setContentHuggingPriority(.required, for: .horizontal)
        translations.append { [weak self] in self?.relaunchButton.title = L("重新启动", "Relaunch", $0) }

        footerHintLabel.font = .systemFont(ofSize: 11)
        footerHintLabel.textColor = .secondaryLabelColor
        footerHintLabel.lineBreakMode = .byTruncatingTail
        footerHintLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        footerHintLabel.setContentHuggingPriority(.defaultLow, for: .horizontal)
        translations.append { [weak self] in
            self?.footerHintLabel.stringValue = L(
                "仅路径与语言需点保存，其余即改即生效",
                "Paths & language require Save; toggles apply immediately",
                $0
            )
        }

        saveButton.bezelStyle = .rounded
        saveButton.bezelColor = .controlAccentColor
        saveButton.keyEquivalent = "\r"
        saveButton.target = self
        saveButton.action = #selector(save)
        saveButton.setContentHuggingPriority(.required, for: .horizontal)
        translations.append { [weak self] in self?.saveButton.title = L("保存", "Save", $0) }

        let spacer = NSView()
        spacer.translatesAutoresizingMaskIntoConstraints = false
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let actionRow = NSStackView(views: [permissionsButton, relaunchButton, footerHintLabel, spacer, saveButton])
        actionRow.orientation = .horizontal
        actionRow.alignment = .centerY
        actionRow.spacing = 8
        actionRow.translatesAutoresizingMaskIntoConstraints = false

        footerStack.addArrangedSubview(actionRow)
        actionRow.widthAnchor.constraint(equalTo: footerStack.widthAnchor).isActive = true

        footerSurface.addSubview(footerStack)
        NSLayoutConstraint.activate([
            footerStack.topAnchor.constraint(equalTo: footerSurface.topAnchor, constant: 10),
            footerStack.leadingAnchor.constraint(equalTo: footerSurface.leadingAnchor, constant: 16),
            footerStack.trailingAnchor.constraint(equalTo: footerSurface.trailingAnchor, constant: -16),
            footerStack.bottomAnchor.constraint(equalTo: footerSurface.bottomAnchor, constant: -10),
        ])
    }

    private func activateShellConstraints() {
        sidebarWidthConstraint = sidebarSurface.widthAnchor.constraint(equalToConstant: Self.sidebarWidth)
        narrowBarHeightConstraint = narrowBar.heightAnchor.constraint(equalToConstant: 0)

        NSLayoutConstraint.activate([
            sidebarSurface.topAnchor.constraint(equalTo: rootView.topAnchor),
            sidebarSurface.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            sidebarSurface.bottomAnchor.constraint(equalTo: footerSurface.topAnchor),
            sidebarWidthConstraint,

            narrowBar.topAnchor.constraint(equalTo: rootView.topAnchor),
            narrowBar.leadingAnchor.constraint(equalTo: sidebarSurface.trailingAnchor),
            narrowBar.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            narrowBarHeightConstraint,

            mainCanvas.topAnchor.constraint(equalTo: narrowBar.bottomAnchor),
            mainCanvas.leadingAnchor.constraint(equalTo: sidebarSurface.trailingAnchor),
            mainCanvas.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            mainCanvas.bottomAnchor.constraint(equalTo: footerSurface.topAnchor),

            scrollView.topAnchor.constraint(equalTo: mainCanvas.topAnchor),
            scrollView.leadingAnchor.constraint(equalTo: mainCanvas.leadingAnchor),
            scrollView.trailingAnchor.constraint(equalTo: mainCanvas.trailingAnchor),
            scrollView.bottomAnchor.constraint(equalTo: mainCanvas.bottomAnchor),

            documentView.widthAnchor.constraint(equalTo: scrollView.contentView.widthAnchor),
            pagesContainer.topAnchor.constraint(equalTo: documentView.topAnchor, constant: 18),
            pagesContainer.leadingAnchor.constraint(equalTo: documentView.leadingAnchor, constant: 20),
            pagesContainer.trailingAnchor.constraint(equalTo: documentView.trailingAnchor, constant: -20),
            pagesContainer.bottomAnchor.constraint(equalTo: documentView.bottomAnchor, constant: -20),

            footerSurface.leadingAnchor.constraint(equalTo: rootView.leadingAnchor),
            footerSurface.trailingAnchor.constraint(equalTo: rootView.trailingAnchor),
            footerSurface.bottomAnchor.constraint(equalTo: rootView.bottomAnchor),
        ])
    }

    // MARK: - Responsive Layout & Navigation Actions

    @objc private func windowDidResize() {
        syncResponsiveLayout(animated: true)
    }

    func syncResponsiveLayout(animated: Bool) {
        let totalWidth = max(Self.minimumWindowSize.width, window.contentLayoutRect.width)
        let narrow = totalWidth < Self.narrowBreakpoint
        let modeChanged = (narrow != isNarrowMode)
        if !modeChanged && abs(totalWidth - lastAppliedWidth) < 1 {
            return
        }
        lastAppliedWidth = totalWidth
        isNarrowMode = narrow

        let applyLayout = {
            self.sidebarWidthConstraint.constant = narrow ? 0 : Self.sidebarWidth
            self.sidebarSurface.isHidden = narrow
            self.narrowBarHeightConstraint.constant = narrow ? 42 : 0
            self.narrowBar.isHidden = !narrow
            self.footerHintLabel.isHidden = totalWidth < 540 || self.selectedCategory == .apiAllowance

            let paneWidth = narrow ? totalWidth : max(320, totalWidth - Self.sidebarWidth)
            let stackVertical = paneWidth < 460
            for entry in self.responsiveRows {
                entry.stack.orientation = stackVertical ? .vertical : .horizontal
                entry.stack.alignment = stackVertical ? .leading : .centerY
                entry.stack.spacing = stackVertical ? 6 : 12
                entry.spacer?.isHidden = stackVertical
            }

            let cardInnerWidth = max(220, paneWidth - 40 - 28)
            for item in self.wrappingNotes {
                let textWidth = max(160, cardInnerWidth - item.extraInset)
                item.label.preferredMaxLayoutWidth = textWidth
                item.label.invalidateIntrinsicContentSize()
            }
            self.statusBanner.messageLabel.preferredMaxLayoutWidth = max(200, totalWidth - 76)
            self.statusBanner.messageLabel.invalidateIntrinsicContentSize()
        }

        if modeChanged {
            motion.perform(.layoutTransition, animated: animated) {
                applyLayout()
                self.rootView.layoutSubtreeIfNeeded()
            }
        } else {
            applyLayout()
        }
    }

    private func rebuildNarrowCategoryPopup() {
        narrowCategoryPopup.removeAllItems()
        let config = NSImage.SymbolConfiguration(pointSize: 12, weight: .medium)
        for category in SettingsCategory.allCases {
            let item = NSMenuItem(title: category.title(lang), action: nil, keyEquivalent: "")
            item.representedObject = category.rawValue
            item.image = NSImage(systemSymbolName: category.symbolName, accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            narrowCategoryPopup.menu?.addItem(item)
        }
        if let idx = SettingsCategory.allCases.firstIndex(of: selectedCategory) {
            narrowCategoryPopup.selectItem(at: idx)
        }
    }

    @objc private func pickNarrowCategory(_ sender: NSPopUpButton) {
        guard let raw = sender.selectedItem?.representedObject as? String,
              let category = SettingsCategory(rawValue: raw) else { return }
        selectCategory(category, animated: true)
    }

    // MARK: - Reload & State Sync

    private func activeFleetHome(saved: SavedSettings) -> String {
        if let explicit = saved.fleetHome, !explicit.isEmpty { return explicit }
        if let active = diagnosticHome()?.trimmingCharacters(in: .whitespacesAndNewlines), !active.isEmpty {
            return active
        }
        return FleetFolder.defaultPath(homeDirectory: settingsHome)
    }

    private func reload() {
        let saved = SettingsStore.load(homeDirectory: settingsHome)
        let targetHome = activeFleetHome(saved: saved)
        homeField.placeholderString = (diagnosticHome()?.trimmingCharacters(in: .whitespacesAndNewlines))
            .flatMap { $0.isEmpty ? nil : $0 } ?? FleetFolder.defaultPath(homeDirectory: settingsHome)
        homeField.stringValue = saved.fleetHome ?? ""
        tmuxField.stringValue = saved.tmuxPath ?? ""
        languagePopup.selectItem(at: lang == "en" ? 1 : 0)
        refreshControls()
        syncPeerSecretarySection()
        let file = FleetFileConfig.load(home: targetHome)
        let resolved = FleetFileConfig.resolve(environment: ProcessInfo.processInfo.environment, file: file)
        tokensField.stringValue = resolved.tokensURL ?? ""
        quotaField.stringValue = resolved.quotaCommand ?? ""
        statusBanner.update(kind: .hidden, message: "", motion: motion, animated: false)
    }

    private func refreshQuotaAlert(animated: Bool = false) {
        let defaults = preferences.defaults
        quotaAlertToggle.state = QuotaAlertSettings.enabled(in: defaults) ? .on : .off
        for (field, span) in quotaLevelFields {
            let error = quotaLevelErrors[span]
            let hasError = error != nil
            if !hasError && field.currentEditor() == nil {
                field.stringValue = QuotaAlertSettings.levels(span, in: defaults)
            }
            field.setInvalid(hasError, motion: motion, animated: animated)
            let message = error.map {
                (span == .short
                    ? L("五小时档位没保存：", "5-hour levels not saved: ", lang)
                    : L("周档位没保存：", "Weekly levels not saved: ", lang))
                    + $0.message(lang)
            }
            quotaErrorBanners[span]?.setMessage(message, motion: motion, animated: animated)
        }
        quotaPushPopup.removeAllItems()
        for push in QuotaAlertSettings.Push.allCases {
            let item = NSMenuItem(
                title: push == .auto ? L("自动", "Auto", lang) : L("关", "Off", lang),
                action: nil,
                keyEquivalent: ""
            )
            item.representedObject = push.rawValue
            quotaPushPopup.menu?.addItem(item)
            if push == QuotaAlertSettings.push(in: defaults) { quotaPushPopup.select(item) }
        }
    }

    @objc func changeQuotaAlert() {
        QuotaAlertSettings.setEnabled(quotaAlertToggle.state == .on, in: preferences.defaults)
        refreshControls()
    }

    @objc func changeQuotaPush() {
        guard let raw = quotaPushPopup.selectedItem?.representedObject as? String,
              let push = QuotaAlertSettings.Push(rawValue: raw) else { return }
        QuotaAlertSettings.setPush(push, in: preferences.defaults)
        refreshControls()
    }

    @objc func commitQuotaLevels(_ sender: NSTextField) {
        guard let span = quotaLevelFields.first(where: { $0.0 === sender })?.1 else { return }
        do {
            sender.stringValue = try QuotaAlertSettings.setLevels(sender.stringValue, for: span, in: preferences.defaults)
            quotaLevelErrors[span] = nil
        } catch {
            quotaLevelErrors[span] = error
        }
        refreshQuotaAlert(animated: true)
    }

    @objc func openProviders() {
        let menu = ModuleWindows.providerMenu(in: preferences.defaults, target: self, action: #selector(changeProvider(_:)))
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: 0), in: providerButton)
    }

    @objc func changeProvider(_ sender: NSMenuItem) {
        ModuleWindows.toggleProvider(sender, in: preferences.defaults)
        onAccessoriesChanged?()
    }

    @objc func changeComposer() {
        preferences.defaults.set(followComposer.indexOfSelectedItem == 1, forKey: DockedMemberBar.returnPreference)
    }

    @objc func refreshControls() {
        followComposer.selectItem(at: preferences.defaults.bool(forKey: DockedMemberBar.returnPreference) ? 1 : 0)
        let screens = DisplayEnvironment.screens.map(\.display)
        for (button, feature) in featureButtons {
            button.state = feature.enabled(in: preferences.defaults) ? .on : .off
        }
        for (button, choice) in switches {
            button.title = choice.title(lang)
            button.state = choice.selected(in: preferences, among: screens) ? .on : .off
        }
        for (popup, choices) in pickers {
            popup.removeAllItems()
            for choice in choices {
                let item = NSMenuItem(title: choice.title(lang), action: nil, keyEquivalent: "")
                item.representedObject = choice
                popup.menu?.addItem(item)
                if choice.selected(in: preferences, among: screens) { popup.select(item) }
            }
        }
        refreshQuotaAlert()
    }

    @objc func changeFeature(_ sender: NSButton) {
        guard let item = featureButtons.first(where: { $0.0 === sender })?.1 else { return }
        item.set(sender.state == .on, in: preferences.defaults)
        onFeatureChanged?(item)
        refreshControls()
    }

    @objc func toggleChoice(_ sender: NSButton) {
        guard let choice = switches.first(where: { $0.0 === sender })?.1 else { return }
        if let onDisplayChoice {
            onDisplayChoice(choice)
        } else {
            choice.apply(to: preferences, among: DisplayEnvironment.screens.map(\.display))
        }
        if choice == .hideITerm { onITermPreferenceChanged?() }
        refreshControls()
    }

    @objc func pick(_ sender: NSPopUpButton) {
        guard let choice = sender.selectedItem?.representedObject as? DisplayChoice else { return }
        if let onDisplayChoice {
            onDisplayChoice(choice)
        } else {
            choice.apply(to: preferences, among: DisplayEnvironment.screens.map(\.display))
        }
        refreshControls()
    }

    @objc func resetAllPositions() {
        if let onDisplayChoice {
            onDisplayChoice(.resetAll)
        } else {
            DisplayChoice.resetAll.apply(to: preferences, among: DisplayEnvironment.screens.map(\.display))
        }
        refreshControls()
    }

    @objc func chooseHome() {
        choose(directories: true) { [weak self] path in
            self?.homeField.stringValue = path
        }
    }

    @objc func chooseTmux() {
        choose(directories: false) { [weak self] path in
            self?.tmuxField.stringValue = path
        }
    }

    private func choose(directories: Bool, assign: @escaping (String) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = directories
        panel.canChooseFiles = !directories
        panel.canCreateDirectories = directories
        panel.prompt = L("选择", "Choose", lang)
        panel.center()
        if panel.runModal() == .OK, let url = panel.url { assign(url.path) }
    }

    @objc func save() {
        let home = homeField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        var saved = SettingsStore.load(homeDirectory: settingsHome)
        saved.fleetHome = home.isEmpty ? nil : home
        let tmux = tmuxField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        saved.tmuxPath = tmux.isEmpty ? nil : tmux
        saved.language = languagePopup.indexOfSelectedItem == 1 ? "en" : "zh"
        let targetHome = activeFleetHome(saved: saved)
        let tokens = tokensField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let quota = quotaField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            try SettingsStore.save(saved, homeDirectory: settingsHome)
            if saved.fleetHome != nil || !tokens.isEmpty || !quota.isEmpty
                || FileManager.default.fileExists(atPath: FleetFileConfig.configURL(home: targetHome).path) {
                try FleetFileConfig.save(
                    tokensURL: tokensField.stringValue,
                    quotaCommand: quotaField.stringValue,
                    home: targetHome
                )
            }
            let message = L(
                "已保存。舰队文件夹和终端复用工具位置要重新启动才生效。",
                "Saved. Restart to use changes to the fleet folder or tmux location.",
                saved.language ?? lang
            )
            statusBanner.update(kind: .success, message: message, motion: motion, animated: true)
            onSaved?(saved.language ?? "zh")
        } catch {
            let message = L(
                "没能保存。请确认舰队文件夹存在，并且你有权限写入。",
                "Could not save. Check that the fleet folder exists and is writable.",
                lang
            )
            statusBanner.update(kind: .error, message: message, motion: motion, animated: true)
        }
    }

    @objc func sendDiagnostics(_ sender: NSButton) {
        sender.isEnabled = false
        statusBanner.update(
            kind: .info,
            message: L("正在准备诊断预览…", "Preparing diagnostic preview…", lang),
            motion: motion,
            animated: true
        )
        let home = diagnosticHome()
        Task {
            defer { sender.isEnabled = true }
            let report = await Task.detached(priority: .userInitiated) { DiagnosticReport.collect(fleetHome: home) }.value
            statusBanner.update(kind: .hidden, message: "", motion: motion, animated: true)
            guard window.isVisible, DiagnosticDialog.confirm(report, lang: lang) else { return }
            guard let url = DiagnosticDelivery.endpoint(UpdateController.resolvedAddress(fleetHome: home)) else {
                statusBanner.update(
                    kind: .error,
                    message: L("发送失败：请检查更新地址。", "Could not send. Check the update address.", lang),
                    motion: motion,
                    animated: true
                )
                return
            }
            statusBanner.update(
                kind: .info,
                message: L("正在发送…", "Sending…", lang),
                motion: motion,
                animated: true
            )
            do throws(DiagnosticDelivery.Failure) {
                try await DiagnosticDelivery.send(report, to: url)
                statusBanner.update(
                    kind: .success,
                    message: L("已发给舰长", "Sent to the captain", lang),
                    motion: motion,
                    animated: true
                )
            } catch {
                statusBanner.update(
                    kind: .error,
                    message: L("发送失败：" + error.reason("zh"), "Could not send. " + error.reason("en"), lang),
                    motion: motion,
                    animated: true
                )
            }
        }
    }

    @objc func relaunch() {
        onRelaunch?()
    }
}

extension QuotaAlertSettings.LevelError {
    func message(_ lang: String) -> String {
        switch self {
        case .empty: L("至少填一档。", "Enter at least one level.", lang)
        case .notInteger: L("只能填整数，用逗号隔开。", "Use whole numbers separated by commas.", lang)
        case .outOfRange: L("每一档要在 1 到 100 之间。", "Each level must be from 1 to 100.", lang)
        case .notAscending: L("要从小到大排。", "List the levels from low to high.", lang)
        case .duplicate: L("同一档不能写两次。", "Each level can appear only once.", lang)
        }
    }
}

private final class SettingsDocument: NSView {
    override var isFlipped: Bool { true }
}

@MainActor
private final class SettingsRootView: NSView {
    var onLayout: (() -> Void)?

    override func layout() {
        onLayout?()
        super.layout()
    }
}
