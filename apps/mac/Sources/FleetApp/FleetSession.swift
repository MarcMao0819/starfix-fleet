import AppKit
import Foundation
import FleetCore

@MainActor
final class FleetSession {
    private let smokePath: String?
    private var resolution = LaunchResolution(
        fleetHome: nil, fleetHomeOrigin: .missing, scriptsDir: nil, scriptsFromBundle: false,
        tmuxPath: nil, tmuxOrigin: .missing, needsFirstRun: true, language: "zh"
    )
    private var realEnv: FleetEnv?
    private var demo: RunningDemo?
    private var boardServer: BoardServer?
    private var feed: FleetFeed?
    /// Polls the other fleets' secretaries for the screen-edge member bar.
    private var peerPoller: PeerRailPoller?
    private var drawer: MemberDrawer?
    private var island: IslandPanel?
    private var client: ClientWindow?
    private var firstRun: FirstRunController?
    private var settings: SettingsController?
    private var allowance: APIAllowanceService?
    private var itermBackground: ITermBackground?
    private var powerAwakeGuard: PowerAwakeGuard?
    private var problem: StartupAlert?
    private weak var automaticIdleWindow: IdleMembersWindow?
    private var idleWindow: IdleMembersWindow?
    private lazy var memoryMonitor = MemoryPressureMonitor { [weak self] in self?.language ?? "zh" }
    private var pill: DemoPill?
    private var moveBanner: MoveModeBannerPanel?
    private var displayTopology: String?
    private var layoutWatch: [NSObjectProtocol] = []
    private var wizardStep: FirstRunStep = .intro
    private var drawerReady = false
    private var islandReady = false
    private var clientReady = false
    private var reportedMembers = 0
    private var reportedQuestions = 0
    private var smokeFinished = false
    // 成员清单被别人改了（舰长在终端里 fleet-member.py join／add），软件自己跟上，不用重开。
    private var tableWatch: FleetTableWatch?
    private let checkUpdateOnLaunch: Bool
    private let allowParallel: Bool
    @MainActor private var updates: UpdateController?
    var availableUpdate: RemoteRelease? { updates?.availableRelease }
    var onLanguageChange: ((String) -> Void)?

    init(smokeOutputPath: String?, checkUpdateOnLaunch: Bool = false) {
        self.smokePath = smokeOutputPath
        self.checkUpdateOnLaunch = checkUpdateOnLaunch
        self.allowParallel = ProcessInfo.processInfo.environment["FLEET_ALLOW_PARALLEL"] == "1"
    }

    var localUpdateObserved: (() -> Void)?
    var shouldDeferAutomaticUpdate: (() -> Bool)?
    private(set) var needsPermissionIntroduction = true
    var shouldGuidePermissions: Bool {
        guard smokePath == nil, !checkUpdateOnLaunch, !allowParallel else { return false }
        return DisplayEnvironment.suite == nil || ProcessInfo.processInfo.environment["FLEET_PREFERENCES_SUITE"] == "PERMS"
    }

    var drawerMenu: (() -> NSMenu?)?
    var languageChanged: (() -> Void)?
    var language: String { resolution.language }
    var hasClient: Bool { client != nil }
    var previewClient: ClientWindow? { client }
    var previewDrawer: MemberDrawer? { drawer }
    var previewIsland: IslandPanel? { island }
    var previewBanner: MoveModeBannerPanel? { moveBanner }

    func setLanguage(_ lang: String) {
        guard lang != language else { return }
        let home = HomeDirectory.current()
        var saved = SettingsStore.load(homeDirectory: home)
        saved.language = lang
        do {
            try SettingsStore.save(saved, homeDirectory: home)
            applyLanguage(lang)
        } catch {
            pushLanguage()
            notice(L("没能保存语言设置。", "Could not save the language setting.", language))
        }
    }

    private func applyLanguage(_ lang: String) {
        FormCopy.language = lang
        resolution.language = lang
        pushLanguage()
        settings?.updateLanguage(lang)
        languageChanged?()
    }

    func showReport() {
        client?.openReportSurface()
        client?.bridge.invoke("FleetClient", "showReport", nil)
    }

    func resetSidebarWidth() {
        client?.bridge.invoke("FleetClient", "resetSidebarWidth", nil)
    }

    func start() {
        problem?.window.orderOut(nil)
        problem = nil
        DisplayEnvironment.migrateLayout()
        installLayoutObserversIfNeeded()
        refreshResolution()
        if shouldGuidePermissions, let home = resolution.fleetHome {
            needsPermissionIntroduction = !FileManager.default.fileExists(atPath: URL(fileURLWithPath: home)
                .appendingPathComponent("fleet-table.json").path)
        }
        if smokePath == nil && checkUpdateOnLaunch {
            startOneShotUpdate()
            return
        }
        if smokePath == nil && !UpdateLaunch.presentsInterface(checkOnLaunch: false, parallel: allowParallel) {
            return
        }
        if smokePath == nil && !PreviewCapture.floatingPlaneDemo && !PreviewCapture.sendConfirmDemo {
            let background = ITermBackground(preferences: DisplayEnvironment.preferences)
            itermBackground = background
            background.start()
            if !PreviewCapture.requested {
                let awake = PowerAwakeGuard(preferences: DisplayEnvironment.preferences)
                powerAwakeGuard = awake
                awake.start()
            }
            memoryMonitor.start()
            startUpdatesIfNeeded()
        }
        if resolution.needsFirstRun {
            if PreviewCapture.floatingPlaneDemo {
                fputs("浮框演示缺少启动配置", stderr)
                exit(2)
            }
            if let smokePath {
                SmokeReport.writeFirstRun(DependencyProbe.run(), to: smokePath)
                exit(0)
            }
            showFirstRun(.intro)
            return
        }
        switch prepare(resolution) {
        case .failure(let problem):
            fail(problem)
        case .success(let env):
            openFleet(env, replacingReal: true)
        }
    }

    @MainActor
    func shutdown() {
        for token in layoutWatch {
            NotificationCenter.default.removeObserver(token)
        }
        layoutWatch.removeAll()
        itermBackground?.stop()
        powerAwakeGuard?.stop()
        powerAwakeGuard = nil
        ITermPreviewConnection.shared.shutdown()
        memoryMonitor.stop()
        updates?.shutdown()
        allowance?.shutdown()
        allowance = nil
        moveBanner?.orderOut(nil)
        moveBanner = nil
        pill?.orderOut(nil)
        teardownWindows()
        boardServer?.stop()
        demo?.stop()
        demo = nil
    }

    func reopenWindows() {
        guard smokePath == nil else { return }
        if let client {
            if client.isMiniaturized { client.deminiaturize(nil) }
            client.present()
            drawer?.show()
            island?.show()
            updateBuoy()
        } else {
            firstRun?.show()
            problem?.show()
        }
    }

    @MainActor
    func checkForUpdates() {
        updates?.check(manual: true)
    }

    var onPermissions: (() -> Void)?

    func showSettings() {
        if settings == nil {
            let controller = SettingsController(language: language)
            controller.onITermPreferenceChanged = { [weak self] in self?.itermBackground?.preferenceChanged() }
            controller.onPermissions = onPermissions
            controller.onInitializeFleet = { [weak self] in self?.initializeFleet() }
            controller.diagnosticHome = { [weak self] in self?.resolution.fleetHome }
            controller.onFeatureChanged = { [weak self] in self?.applyFeature($0) }
            controller.onSaved = { [weak self] language in
                self?.applyLanguage(language)
                self?.feed?.refreshUsagePolicy()
            }
            controller.onAccessoriesChanged = { [weak self] in self?.client?.modules.syncAccessories() }
            controller.onDisplayChoice = { [weak self] choice in
                self?.applyDisplayChoice(choice)
            }
            controller.onRelaunch = { [weak self] in self?.relaunch() }
            settings = controller
        }
        settings?.apiPage.connect(demo == nil ? allowance : nil)
        settings?.show()
    }

    /// Settings brought forward at Connections & updates → Peer secretary, whether or not the window was already open.
    func showPeerSettings() {
        showSettings()
        settings?.focusPeerSecretary()
    }

    private func updateBuoy() {
        guard demo != nil, fleetFeatures.buoy.enabled else {
            pill?.orderOut(nil)
            pill = nil
            return
        }
        if pill == nil {
            let demoPill = DemoPill(language: language) { [weak self] in self?.exitDemo() }
            demoPill.snapTargets = { [weak self] in
                self?.client?.modules.panels.filter { $0.value.isVisible }.mapValues(\.frame) ?? [:]
            }
            pill = demoPill
        }
        pill?.orderFrontRegardless()
    }

    func applyFeature(_ feature: FleetFeature) {
        client?.bridge.pushFeatures()
        switch feature {
        case fleetFeatures.buoy: updateBuoy()
        case fleetFeatures.idlePrompt:
            if !feature.enabled { automaticIdleWindow?.window.orderOut(nil) }
        case fleetFeatures.updates: updates?.setAutomatic(feature.enabled)
        case fleetFeatures.keepAwakeOnPower: powerAwakeGuard?.refresh()
        case fleetFeatures.preview: client?.refreshPreviewPolicy()
        case fleetFeatures.floatingComposer: client?.modules.sync()
        case fleetFeatures.edgeTuck, fleetFeatures.joinMotion: client?.modules.applyMotionSettings()
        case fleetFeatures.memberBar: client?.modules.syncAccessories()
        case _ where ComposerAccessory.allCases.contains(where: { $0.feature == feature }):
            client?.modules.syncAccessories()
        case fleetFeatures.modules:
            client?.modules.load(force: true)
            client?.setMoveMode(DisplayEnvironment.layoutStore.isMoveMode, language: language)
        case fleetFeatures.codexDesktop, fleetFeatures.cursorDesktop, fleetFeatures.geminiDesktop:
            feed?.refreshUsagePolicy()
            refreshAfterEdit()
            client?.bridge.invoke("Fleet", "refreshBoard", nil)
        case fleetFeatures.tokens, fleetFeatures.quota: feed?.refreshUsagePolicy()
        case fleetFeatures.notifications:
            if !feature.enabled { drawer?.clearNotifications(); island?.model.clearNotifications() }
        default: break
        }
        drawer?.refreshPreferences()
        island?.refreshPreferences()
        languageChanged?()
    }

    func applyDisplayChoice(_ choice: DisplayChoice) {
        let screens = DisplayEnvironment.screens.map(\.display)
        if choice == .resetAll { resetAllPositions(); return }
        if case .interfaceStyle(let style) = choice {
            applyInterfaceStyle(style, among: screens)
            return
        }
        choice.apply(to: DisplayEnvironment.preferences, among: screens)
        if choice == .visible || choice == .island(.off) { client?.modules.syncAccessories() }
        if case .island = choice {
            client?.bridge.pushFeatures()
            drawer?.refreshPreferences()
            island?.refreshPreferences()
        }
        if case .sessionFlagSide = choice {
            client?.bridge.pushFeatures()
        }
        syncLayoutState(resetFrames: choice == .resetAll)
    }

    private func applyInterfaceStyle(_ style: InterfaceStyle, among screens: [RailDisplay]) {
        let defaults = DisplayEnvironment.preferences.defaults
        guard InterfaceStyleStore(defaults).switchStyle(to: style, screens: screens) else { return }
        let railSide = SeamDetector.Edge(rawValue: defaults.string(forKey: "fleet.composer.railSide") ?? "") ?? .top
        drawer?.setDockSide(railSide)
        client?.modules.reloadForInterfaceStyle()
        drawer?.refreshPreferences()
        island?.refreshPreferences()
        syncLayoutState(resetFrames: false)
    }

    func toggleMoveMode() {
        _ = DisplayEnvironment.layoutStore.toggleMoveMode()
        syncLayoutState(resetFrames: false)
    }

    func exitMoveMode() {
        DisplayEnvironment.layoutStore.setMoveMode(false)
        syncLayoutState(resetFrames: false)
    }

    private var undoLayout: (windows: [String: Any], modules: [String: Any])?
    private var undoExpiry: Task<Void, Never>?

    private func clearLayoutUndo() {
        undoExpiry?.cancel()
        undoLayout = nil
        moveBanner?.setUndo(false, language: resolution.language)
    }

    static let personalLayoutKey = "fleet.layout.personal.v1"
    var hasPersonalLayout: Bool { DisplayEnvironment.preferences.defaults.dictionary(forKey: Self.personalLayoutKey) != nil }

    static func capturePersonalLayout(
        defaults: UserDefaults,
        layoutStore: WindowLayoutStore,
        modules: [String: Any],
        screens: [RailDisplay],
        dockSide: SeamDetector.Edge
    ) -> [String: Any] {
        [
            "accessoryPositions": defaults.dictionary(forKey: MemberDrawer.positionsKey) ?? [:],
            "pins": defaults.stringArray(forKey: ModuleWindows.pinnedProvidersKey) ?? [],
            "providers": defaults.stringArray(forKey: ModuleWindows.hiddenProvidersKey) ?? [],
            "windows": layoutStore.savedPositions(),
            "modules": modules,
            "topology": ScreenTopology.key(for: screens),
            "accessories": Dictionary(uniqueKeysWithValues: ComposerAccessory.allCases.map { ($0.rawValue, $0.visible(in: defaults)) }),
            "follow": defaults.bool(forKey: DockedMemberBar.returnPreference),
            "side": dockSide.rawValue,
            "orbRest": defaults.dictionary(forKey: ModuleWindows.orbRestKey) ?? [:],
            "groupOrbRest": defaults.dictionary(forKey: ModuleWindows.groupOrbRestKey) ?? [:],
            "memberCollapsed": defaults.bool(forKey: ModuleWindows.memberCollapsedKey),
            "interfaceStyle": InterfaceStyleStore(defaults).currentStyle.rawValue,
        ]
    }

    static func applyPersonalLayout(
        _ layout: [String: Any],
        to defaults: UserDefaults,
        layoutStore: WindowLayoutStore
    ) -> (modules: [String: Any], dockSide: SeamDetector.Edge)? {
        guard let windows = layout["windows"] as? [String: Any],
              let modules = layout["modules"] as? [String: Any] else { return nil }
        layoutStore.restorePositions(windows)
        defaults.set(layout["accessoryPositions"], forKey: MemberDrawer.positionsKey)
        defaults.set(layout["pins"] as? [String] ?? [], forKey: ModuleWindows.pinnedProvidersKey)
        defaults.set(layout["providers"] as? [String] ?? [], forKey: ModuleWindows.hiddenProvidersKey)
        defaults.set(layout["topology"], forKey: "fleet.modules.lastTopology")
        defaults.set(layout["follow"] as? Bool ?? false, forKey: DockedMemberBar.returnPreference)
        if let orbRest = layout["orbRest"] as? [String: Any], !orbRest.isEmpty {
            defaults.set(orbRest, forKey: ModuleWindows.orbRestKey)
        } else {
            defaults.removeObject(forKey: ModuleWindows.orbRestKey)
        }
        if let groupOrbRest = layout["groupOrbRest"] as? [String: Any], !groupOrbRest.isEmpty {
            defaults.set(groupOrbRest, forKey: ModuleWindows.groupOrbRestKey)
        } else {
            defaults.removeObject(forKey: ModuleWindows.groupOrbRestKey)
        }
        if let memberCollapsed = layout["memberCollapsed"] as? Bool {
            defaults.set(memberCollapsed, forKey: ModuleWindows.memberCollapsedKey)
        } else {
            defaults.removeObject(forKey: ModuleWindows.memberCollapsedKey)
        }
        if let styleRaw = layout["interfaceStyle"] as? String, let style = InterfaceStyle(rawValue: styleRaw) {
            defaults.set(style.rawValue, forKey: InterfaceStyleStore.styleKey)
        }
        let options = layout["accessories"] as? [String: Bool] ?? [:]
        for item in ComposerAccessory.allCases { item.set(options[item.rawValue] ?? true, in: defaults) }
        let side = SeamDetector.Edge(rawValue: layout["side"] as? String ?? "") ?? .top
        return (modules, side)
    }

    func savePersonalLayout() {
        guard let client else { return }
        let defaults = DisplayEnvironment.preferences.defaults
        let values = Self.capturePersonalLayout(
            defaults: defaults,
            layoutStore: DisplayEnvironment.layoutStore,
            modules: client.modules.savedTopologies,
            screens: DisplayEnvironment.screens.map(\.display),
            dockSide: drawer?.dockSide ?? .top
        )
        defaults.set(values, forKey: Self.personalLayoutKey)
        moveBanner?.setPersonalAvailable(true, language: language)
    }

    func restorePersonalLayout() {
        let defaults = DisplayEnvironment.preferences.defaults
        guard let layout = defaults.dictionary(forKey: Self.personalLayoutKey),
              let restored = Self.applyPersonalLayout(layout, to: defaults, layoutStore: DisplayEnvironment.layoutStore)
        else { return }
        clearLayoutUndo()
        drawer?.setDockSide(restored.dockSide)
        client?.modules.restoreTopologies(restored.modules)
        drawer?.refreshPreferences()
        island?.refreshPreferences()
        handleScreenTopologyChanged(force: true)
    }

    private func resetOrUndo() {
        if let old = undoLayout {
            clearLayoutUndo()
            DisplayEnvironment.layoutStore.restorePositions(old.windows)
            client?.modules.restoreTopologies(old.modules)
            handleScreenTopologyChanged(force:true)
        } else { resetAllPositions() }
    }

    func resetAllPositions() {
        if DisplayEnvironment.layoutStore.isMoveMode {
            undoExpiry?.cancel()
            undoLayout=(DisplayEnvironment.layoutStore.savedPositions(),client?.modules.savedTopologies ?? [:])
            moveBanner?.setUndo(true,language:resolution.language)
            undoExpiry=Task { [weak self] in
                try? await Task.sleep(for:.seconds(ModuleAppearance.seconds("undo")))
                guard !Task.isCancelled else{return}
                self?.clearLayoutUndo()
            }
        }
        DisplayEnvironment.preferences.defaults.removeObject(forKey:MemberDrawer.positionsKey)
        InterfaceStyleStore(DisplayEnvironment.preferences.defaults).resetStyleToFull()
        drawer?.setDockSide(.top)
        ComposerAccessory.move.set(true, in: DisplayEnvironment.preferences.defaults)
        DisplayEnvironment.layoutStore.resetAllPositions()
        syncLayoutState(resetFrames: true)
    }

    private func installLayoutObserversIfNeeded() {
        guard layoutWatch.isEmpty else { return }
        displayTopology=ScreenTopology.key(for:DisplayEnvironment.screens.map(\.display))
        let center = NotificationCenter.default
        layoutWatch.append(center.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.handleScreenTopologyChanged() }
        })
    }

    private func handleScreenTopologyChanged(force:Bool=false) {
        let screens = DisplayEnvironment.screens.map(\.display)
        // AppKit also posts screen-parameter changes for Space/menu bar transitions.
        // Only a real display rearrangement or an explicit undo should restore frames.
        let topology=ScreenTopology.key(for:screens)
        guard force || topology != displayTopology else{return}
        displayTopology=topology
        if let client, let saved = DisplayEnvironment.layoutStore.resolvedClientFrame(among: screens) {
            client.applyTargetFrame(saved)
        }
        moveBanner?.reposition(on: client?.screen ?? NSScreen.main)
        syncLayoutState(resetFrames: false)
    }

    func syncLayoutState(resetFrames: Bool) {
        let screens = DisplayEnvironment.screens.map(\.display)
        let active = DisplayEnvironment.layoutStore.isMoveMode
        if resetFrames {
            client?.resetPosition(among: screens)
        }
        client?.setMoveMode(active, language: resolution.language)
        drawer?.syncMoveMode(active)
        island?.syncMoveMode(active, reset: resetFrames)
        pill?.syncMoveMode(active, language: resolution.language, reset: resetFrames)

        if active && smokePath == nil && !RailSelfTest.requested {
            let pointerScreen = NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) } ?? NSScreen.main
            let banner = moveBanner ?? MoveModeBannerPanel(
                language: resolution.language,
                hostScreen: pointerScreen,
                onExit: { [weak self] in self?.exitMoveMode() },
                onReset: { [weak self] in self?.resetOrUndo() }
            )
            banner.savePersonal = { [weak self] in self?.savePersonalLayout() }
            banner.restorePersonal = { [weak self] in self?.restorePersonalLayout() }
            banner.setPersonalAvailable(hasPersonalLayout,language:resolution.language)
            moveBanner = banner
            banner.updateLanguage(resolution.language)
            if resetFrames || !banner.isVisible { banner.reposition(on: pointerScreen) }
            if !banner.isVisible {
                banner.orderFrontRegardless()
                let prefs=DisplayEnvironment.preferences.defaults, key="fleet.modules.moveHintCount"
                let n=prefs.integer(forKey:key)
                if n<3 { prefs.set(n+1,forKey:key);banner.showHint(language:resolution.language) }
            }
        } else {
            clearLayoutUndo()
            moveBanner?.hideHint()
            moveBanner?.orderOut(nil)
        }
        languageChanged?()
    }

    func newCaptain(role: Member.Role = .captain, parentKey: String? = nil) {
        guard let env = fleetForEditing() else {
            notice(L("先在引导里选好舰队文件夹。", "Choose a fleet folder in setup first.", language))
            return
        }
        SheetBridge.newCaptain(from: hostWindow, env: env, role: role, parentKey: parentKey) { [weak self] in
            self?.refreshAfterEdit()
        }
    }

    func newSecretary() {
        guard let env = fleetForEditing() else {
            notice(L("先在引导里选好舰队文件夹。", "Choose a fleet folder in setup first.", language))
            return
        }
        SheetBridge.newSecretary(from: hostWindow, env: env, autoInitializeDefault: true, onDone: { [weak self] in
            self?.refreshAfterEdit()
        }, onAutoInitialize: { [weak self] key in
            self?.startFleetInitialization(withSecretaryKey: key)
        })
    }

    func initializeFleet() {
        guard let env = fleetForEditing() else {
            notice(L("先在引导里选好舰队文件夹。", "Choose a fleet folder in setup first.", language))
            return
        }
        let table = FleetTable.read(env)
        if let secretary = table.secretaries.first {
            SheetBridge.initializeFleet(from: hostWindow, env: env, secretary: secretary) { [weak self] in
                self?.refreshAfterEdit()
            }
            return
        }
        SheetBridge.newSecretary(from: hostWindow, env: env, autoInitializeDefault: true, onDone: { [weak self] in
            self?.refreshAfterEdit()
        }, onAutoInitialize: { [weak self] key in
            self?.startFleetInitialization(withSecretaryKey: key)
        })
    }

    private func startFleetInitialization(withSecretaryKey key: String) {
        guard let env = fleetForEditing() else { return }
        let table = FleetTable.read(env)
        guard let secretary = table.secretaries.first(where: { $0.key == key }) ?? table.secretaries.first else { return }
        SheetBridge.initializeFleet(from: hostWindow, env: env, secretary: secretary) { [weak self] in
            self?.refreshAfterEdit()
        }
    }

    func importFleet() {
        guard let env = fleetForEditing() else {
            notice(L("先在引导里选好舰队文件夹。", "Choose a fleet folder in setup first.", language))
            return
        }
        SheetBridge.importFleet(from: hostWindow, env: env) { [weak self] in
            self?.refreshAfterEdit()
        }
    }

    func watchDemo() {
        let scripts = resolution.scriptsDir ?? realEnv?.scriptsDir.path
        let tmux = resolution.tmuxPath ?? realEnv?.tmuxPath ?? DependencyProbe.run().status("tmux")?.path
        guard let scripts, FileManager.default.fileExists(atPath: scripts) else {
            fail(StartupProblems.scriptsMissing())
            return
        }
        guard let tmux else {
            fail(StartupProblems.tmuxMissing(path: nil))
            return
        }
        do {
            let running = try DemoStarter.start(scriptsDir: scripts, tmuxPath: tmux)
            demo?.stop()
            demo = running
            openFleet(running.env, replacingReal: false)
        } catch let error as DemoError {
            switch error {
            case .message(let text):
                fail(StartupProblems.demoFailed(text.trimmingCharacters(in: .whitespacesAndNewlines)))
            }
        } catch {
            fail(StartupProblems.demoFailed("演示没能准备好。"))
        }
    }

    func exitDemo() {
        pill?.orderOut(nil)
        pill = nil
        client?.hideDemoBanner()
        teardownWindows()
        boardServer?.stop()
        boardServer = nil
        demo?.stop()
        demo = nil
        if let realEnv {
            openFleet(realEnv, replacingReal: false)
        } else if smokePath == nil {
            showFirstRun(wizardStep == .intro ? .choice : wizardStep)
        }
    }

    func restartAll() {
        guard let env = activeEnv() else { return }
        let members = FleetTable.read(env).members.filter { $0.backend == "tmux" }.map {
            IdleMember(key: $0.key, name: $0.name)
        }
        guard !members.isEmpty else {
            notice(L("清单里还没有可以重新开的会话。", "There are no sessions in the roster to reopen yet.", language))
            return
        }
        presentIdle(members, env: env, userInitiated: true)
    }

    func openFleetFolder() {
        guard let home = fleetForEditing()?.fleetHome else {
            notice(L("还没有舰队文件夹。", "No fleet folder is configured yet.", language))
            return
        }
        NSWorkspace.shared.open(home)
    }

    /// 引导里刚把文件夹存下来时，启动时那次解析还是空的。已经开着的真舰队不在这里改，设置里写了要重新启动才换。
    private func fleetForEditing() -> FleetEnv? {
        if let realEnv { return realEnv }
        refreshResolution()
        if case .success(let env) = prepare(resolution) {
            realEnv = env
            return env
        }
        return nil
    }

    private func refreshResolution() {
        let saved = SettingsStore.load(homeDirectory: HomeDirectory.current())
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("scripts")
        let bundledExists = bundled.map { FileManager.default.fileExists(atPath: $0.path) } ?? false
        resolution = LaunchPlan.resolve(
            environment: ProcessInfo.processInfo.environment,
            saved: saved,
            bundledScripts: bundled?.path,
            bundledScriptsExist: bundledExists,
            isExecutable: { FileManager.default.isExecutableFile(atPath: $0) },
            lookupInPath: { name, path in
                LaunchPlan.lookup(name: name, path: path, isExecutable: { FileManager.default.isExecutableFile(atPath: $0) })
            }
        )
        FormCopy.language = resolution.language
        onLanguageChange?(resolution.language)
    }

    private func prepare(_ resolution: LaunchResolution) -> Result<FleetEnv, StartupProblem> {
        guard let home = resolution.fleetHome else {
            return .failure(StartupProblems.fleetHomeMissing(path: ""))
        }
        var isDirectory: ObjCBool = false
        if !FileManager.default.fileExists(atPath: home, isDirectory: &isDirectory) || !isDirectory.boolValue {
            return .failure(StartupProblems.fleetHomeMissing(path: home))
        }
        guard let scripts = resolution.scriptsDir, FileManager.default.fileExists(atPath: scripts) else {
            return .failure(StartupProblems.scriptsMissing())
        }
        guard let tmux = resolution.tmuxPath else {
            let explicit = resolution.tmuxOrigin == .environment ? ProcessInfo.processInfo.environment["FLEET_TMUX"] : nil
            return .failure(StartupProblems.tmuxMissing(path: explicit))
        }
        let environment = resolution.fleetEnvironment(base: ProcessInfo.processInfo.environment)
        do {
            let env = try FleetEnv.load(environment)
            if case .unreadable = FleetTable.inspect(at: env.fleetTable) {
                return .failure(StartupProblems.tableUnreadable(path: env.fleetTable.path))
            }
            return .success(env)
        } catch let error {
            switch error {
            case .missingFleetHome:
                return .failure(StartupProblems.fleetHomeMissing(path: home))
            case .missingScriptsDir:
                return .failure(StartupProblems.scriptsMissing())
            case .tmuxNotFound:
                return .failure(StartupProblems.tmuxMissing(path: tmux))
            }
        }
    }

    static func shouldStartBoardServer(for table: FleetTable) -> Bool {
        !table.leads.isEmpty
    }

    static func shouldPresentMainWindowOnLaunch(defaults: UserDefaults, hasMembers: Bool, isDemo: Bool) -> Bool {
        guard hasMembers || isDemo else { return true }
        return !(InterfaceStyleStore(defaults).currentStyle == .minimal && fleetFeatures.modules.enabled(in: defaults))
    }

    private func openFleet(_ env: FleetEnv, replacingReal: Bool) {
        if replacingReal {
            realEnv = env
            allowance?.shutdown()
            allowance = nil
            if smokePath == nil, !env.boardDemo, !PreviewCapture.requested {
                // 安装版只把钥匙交给包内脚本，不采用外部脚本目录覆盖。
                let bundled = Bundle.main.resourceURL?.appendingPathComponent("scripts")
                let scripts = Bundle.main.bundleURL.pathExtension == "app" ? bundled : env.scriptsDir
                if let scripts {
                    let client = APIAllowanceClient(home: HomeDirectory.current(), fleet: env.fleetHome, scripts: scripts)
                    allowance = APIAllowanceService(client: client)
                    allowance?.start()
                }
            }
        }
        settings?.apiPage.connect(env.boardDemo || demo != nil ? nil : allowance)
        watchTable(env)
        firstRun?.window.orderOut(nil)
        teardownWindows()
        boardServer?.stop()
        let server = BoardServer(env)
        boardServer = server
        let feed = FleetFeed(env: env)
        feed.language = resolution.language
        self.feed = feed
        if !env.boardDemo { memoryMonitor.bind(feed) }
        let drawer = MemberDrawer(env: env, feed: feed)
        // The board server can be replaced later on, so each poll asks for the current one.
        let peerPoller = PeerRailPoller { [weak self] url in
            guard let server = self?.boardServer else { return nil }
            return await PeerRailPoller.fetch(url, from: server)
        }
        peerPoller.onPeers = { [weak drawer] peers in drawer?.setPeers(peers) }
        self.peerPoller = peerPoller
        let island = IslandPanel(env: env, feed: feed)
        let client = ClientWindow(env: env)
        client.bridge.managementServer = server
        client.modules.drawer = drawer
        client.modules.onToggleMoveMode = { [weak self] in self?.toggleMoveMode() }
        client.modules.onOpenSettings = { [weak self] in self?.showSettings() }
        drawer.freeEdge = { [weak client] in client?.modules.edgeController(for:$0) }
        drawer.dockActivity = { [weak client] in client?.modules.updateEdgeActivity() }
        drawer.isComposerAssemblyWindow = { [weak client] window in client?.modules.isComposerAssemblyWindow(window) == true }
        drawer.dockAction = { [weak client] action, fields in
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        drawer.memberOperation = { [weak client] action, key in client?.presentMemberOperation(action, key: key) }
        drawer.dockBar.toggleGroup = { [weak drawer] key in drawer?.dockAction?("toggleGroup",["key":key]) }
        drawer.dockBar.pick = { [weak drawer] key in drawer?.dockAction?("pick", ["key": key]) }
        drawer.dockBar.enter = { [weak client] key, name in
            if DisplayEnvironment.preferences.defaults.bool(forKey: DockedMemberBar.returnPreference) {
                client?.modules.panels["composer"]?.returnHome?()
            }
            if client?.isMiniaturized == true { client?.deminiaturize(nil) }
            client?.presentChat(key: key, name: name)
        }
        drawer.contextMenu = drawerMenu
        drawer.dockBar.displayMenu = drawerMenu
        self.drawer = drawer
        self.island = island
        self.client = client
        client.onPageLoaded = { [weak self, weak client] in self?.pushLanguage(); client?.modules.syncAccessories() }
        drawer.onOpenMember = { [weak self] key, name in
            self?.client?.openMemberSurface(key: key, name: name)
        }
        drawer.onOpenPeer = { [weak self] id in self?.client?.openPeerChat(id) }
        feed.openQuestionTerminal = { [weak client] key in
            client?.presentTerminal(key: key, name: nil)
        }
        feed.openMatter = { [weak client] id in
            if fleetFeatures.dockQuestions.enabled,
               client?.modules.panels["composer"] != nil,
               ComposerAccessory.questions.visible(in: DisplayEnvironment.preferences.defaults) {
                client?.bridge.invoke("FleetClient", "dockAction", ["action": "openQuestions"])
            } else if client?.modules.revealFloatingModules(preferring: ["matters"], focus: true) == true {
                client?.bridge.invoke("FleetClient", "focus", ["kind": "question", "id": id, "name": ""])
            } else {
                client?.presentItem(kind: "question", id: id, name: "")
            }
        }
        feed.onDockQuestionsChanged = { [weak client, weak feed] in
            guard fleetFeatures.dockQuestions.enabled, let client, let feed, client.modules.panels["composer"] != nil else { return }
            client.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
        }
        island.onOpenMatter = feed.openMatter
        island.onOpenClient = { [weak self] in
            self?.client?.presentPreferredSurface()
        }
        client.onSelect = { [weak drawer] key in
            drawer?.setCurrent(key)
        }
        client.bridge.onSetLang = { [weak self] lang in self?.setLanguage(lang) }
        client.bridge.onOpenPeerSettings = { [weak self] in self?.showPeerSettings() }
        client.bridge.supplementQuestion = { [weak feed] id, key in
            guard let feed, feed.dockQuestionRows().contains(where: {
                $0["id"] as? String == id && $0["member"] as? String == key && $0["unavailable"] as? String == ""
            }) else { return nil }
            return feed.state.questions.first { $0.qid == id }
        }
        client.bridge.onSupplementAnswered = { [weak client, weak feed] id in
            guard let feed else { return }
            feed.dismiss(qid: id)
            client?.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
            client?.bridge.invoke("Fleet", "refreshBoard", nil)
        }
        client.bridge.onMatterSettled = { [weak client, weak feed] id in
            guard let feed else { return }
            feed.dismiss(qid: id)
            if fleetFeatures.dockQuestions.enabled, client?.modules.panels["composer"] != nil {
                client?.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
            }
        }
        client.bridge.onMessage = { [weak self, weak client, weak feed] type, body in
            if type == "memberRosterChanged" {
                feed?.refreshMembers(reloadBoard: true)
                client?.bridge.refreshMembers()
                return
            }
            if type == "planeLand" { self?.landPlane(body); return }
            if type == "dockQuestions", fleetFeatures.dockQuestions.enabled, let client, let feed, client.modules.panels["composer"] != nil {
                client.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
            } else if type == "dockAnswer", let client, let feed {
                guard let id = body["qid"] as? String, let value = body["value"] as? String else {
                    client.bridge.invoke("FleetClient", "dockAnswerResult", ["id": body["qid"] as? String ?? "", "ok": false, "note": "没答上，请再试"])
                    return
                }
                guard let question = feed.state.questions.first(where: { $0.qid == id }),
                      let option = question.options.first(where: { $0.value == value }) else {
                    client.bridge.invoke("FleetClient", "dockAnswerResult", ["id": id, "ok": false, "note": "题目已更新"])
                    client.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
                    return
                }
                Task { @MainActor [weak client] in
                    let outcome = await feed.answer(question, option: option)
                    if outcome == .answered {
                        feed.dismiss(qid: id)
                        client?.bridge.invoke("Fleet", "refreshBoard", nil)
                    }
                    let message: String
                    switch outcome {
                    case .answered: message = "已答复「" + question.stem + "」" + (option.value == "other" ? "" : " · " + option.title)
                    case .cancelled: message = "已取消答复"
                    case .unconfirmed: message = "未确认送达"
                    case .saveFailed: message = "没答上，请再试"
                    }
                    client?.bridge.invoke("FleetClient", "dockAnswerResult", [
                        "id": id, "ok": outcome == .answered, "cancelled": outcome == .cancelled, "note": message,
                    ])
                    client?.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
                }
            } else if type == "dockDismiss", let client, let feed {
                guard let id = body["qid"] as? String, id.hasPrefix("matter:") else {
                    client.bridge.invoke("FleetClient", "dockAnswerResult", ["id": body["qid"] as? String ?? "", "ok": false, "note": "没关上，请再试"])
                    return
                }
                guard let question = feed.state.questions.first(where: { $0.qid == id }) else {
                    client.bridge.invoke("FleetClient", "dockAnswerResult", ["id": id, "ok": false, "note": "题目已更新"])
                    client.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
                    return
                }
                Task { @MainActor [weak client] in
                    let outcome = await feed.dismissMatter(question)
                    if outcome == .answered {
                        feed.dismiss(qid: id)
                        client?.bridge.invoke("Fleet", "refreshBoard", nil)
                    }
                    let message = outcome == .answered ? "已关掉「" + question.stem + "」" : "没关上，请再试"
                    client?.bridge.invoke("FleetClient", "dockAnswerResult", [
                        "id": id, "ok": outcome == .answered, "note": message,
                    ])
                    client?.bridge.invoke("FleetClient", "dockQuestionRows", feed.dockQuestionRows())
                }
            } else if type == "newCaptain" {
                self?.newCaptain(role: body["role"] as? String == "deputy" ? .deputy : .captain, parentKey: body["captain"] as? String)
            }
            else if type == "newSecretary" { self?.newSecretary() }
            else if type == "importFleet" { self?.importFleet() }
            else if type == "toggleMoveMode" { self?.toggleMoveMode() }
        }
        // 成员栏和灵动岛是原生画的，共用一份数据；第一次取到看板就算两个都就绪。
        feed.onFirstLoad = { [weak self] members, questions in
            self?.noteReady(drawer: true, island: true, client: nil, members: members, questions: questions)
        }
        client.onReady = { [weak self] members, questions in
            self?.noteReady(drawer: nil, island: nil, client: true, members: members, questions: questions)
        }
        if demo != nil {
            client.showDemoBanner { [weak self] in self?.exitDemo() }
            updateBuoy()
        }
        let table = FleetTable.read(env)
        if RailSelfTest.requested {
            // 成员栏自测：只把栏放上屏，不开客户端窗口、不抢前台（人可能正在别的窗口里打字）。
            drawer.show()
            island.show()
        } else if smokePath == nil {
            if PreviewCapture.floatingPlaneDemo {
                PreviewCapture.positionFloatingDemo(client)
                client.orderFrontRegardless()
            } else if PreviewCapture.requested {
                client.orderFrontRegardless()
            } else if Self.shouldPresentMainWindowOnLaunch(
                defaults: DisplayEnvironment.preferences.defaults,
                hasMembers: !table.members.isEmpty,
                isDemo: demo != nil
            ) {
                client.makeKeyAndOrderFront(nil)
                NSApp.activate()
            }
            if !PreviewCapture.floatingPlaneDemo {
                drawer.show()
                island.show()
                syncLayoutState(resetFrames: false)
            }
        } else {
            DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
                self?.finishSmoke(timedOut: true)
            }
        }
        if table.members.isEmpty && demo == nil {
            client.showCover(WelcomeCard(
                language: resolution.language,
                onNewCaptain: { [weak self] in self?.newCaptain() },
                onImport: { [weak self] in self?.importFleet() },
                onDemo: { [weak self] in self?.watchDemo() }
            ))
        } else if Self.shouldStartBoardServer(for: table) {
            Task {
                do {
                    let url = try await server.ensureRunning()
                    await MainActor.run { [weak self] in
                        guard self?.boardServer === server else { return }
                        self?.feed?.start(boardURL: url)
                        self?.peerPoller?.start(boardURL: url)
                        self?.client?.setBoardURL(url)
                    }
                } catch let error as BoardServerError {
                    await MainActor.run { [weak self] in
                        guard let self, self.boardServer === server else { return }
                        if self.smokePath != nil {
                            self.finishSmoke(timedOut: true)
                        } else if case .missingCaptain = error {
                            return
                        } else {
                            self.fail(StartupProblems.board(error))
                        }
                    }
                } catch {
                    await MainActor.run { [weak self] in
                        guard self?.boardServer === server else { return }
                        self?.fail(StartupProblems.board(.startTimeout(env.boardPort)))
                    }
                }
            }
        }
        if smokePath == nil && demo == nil && !RailSelfTest.requested && fleetFeatures.idlePrompt.enabled {
            Task { @MainActor [weak self] in
                let live = await Self.liveSessionNames(env)
                guard let self, self.activeEnv()?.fleetTable == env.fleetTable,
                      fleetFeatures.idlePrompt.enabled else { return }
                let idle = SessionLiveness.idleMembers(in: table, liveSessions: live)
                if !idle.isEmpty {
                    self.presentIdle(idle, env: env, userInitiated: false)
                    self.automaticIdleWindow = self.idleWindow
                }
            }
        }
    }

    private func presentIdle(_ members: [IdleMember], env: FleetEnv, userInitiated: Bool) {
        let panel = IdleMembersWindow(members: members, language: resolution.language)
        idleWindow = panel
        panel.onRestart = { [weak self, weak panel] in
            guard let self, let panel else { return }
            self.runRestart(members, env: env, panel: panel)
        }
        panel.show(userInitiated: userInitiated)
    }

    private func runRestart(_ members: [IdleMember], env: FleetEnv, panel: IdleMembersWindow) {
        guard !panel.isRestarting else { return }
        panel.setRestarting(true)
        for member in members {
            panel.setRowState(.restarting, for: member.key)
        }
        Task { @MainActor [weak panel] in
            for member in members {
                let outcome = await Task.detached {
                    (TmuxBridge.restartSession(env, key: member.key), member.key)
                }.value
                let state: IdleMembersWindow.RowState
                switch outcome.0 {
                case .alive: state = .alreadyRunning
                case .resumed: state = .restarted
                case .pending: state = .pending
                case .probe: state = .probe
                case .failed: state = .failed
                }
                panel?.setRowState(state, for: outcome.1)
            }
            panel?.setRestarting(false)
        }
    }

    private nonisolated static func liveSessionNames(_ env: FleetEnv) async -> Set<String> {
        await Task.detached(priority: .utility) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: env.tmuxPath)
            if let socket = env.tmuxSocket {
                proc.arguments = ["-S", socket, "list-sessions", "-F", "#{session_name}"]
            } else {
                proc.arguments = ["-L", "fleet", "list-sessions", "-F", "#{session_name}"]
            }
            let pipe = Pipe()
            proc.standardOutput = pipe
            proc.standardError = FileHandle.nullDevice
            guard (try? proc.run()) != nil else { return [] }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            let text = String(data: data, encoding: .utf8) ?? ""
            return SessionLiveness.parseSessionNames(text)
        }.value
    }

    private func watchTable(_ env: FleetEnv) {
        tableWatch = try? FleetMembers(env).watch { [weak self] in
            Task { @MainActor in
                guard let self, self.activeEnv()?.fleetTable == env.fleetTable else { return }
                self.refreshAfterEdit()
            }
        }
    }

    private func refreshAfterEdit() {
        guard let env = activeEnv() else { return }
        if client == nil {
            // A background desktop registration must not create a window or change Spaces.
            if case .ready(let table) = FleetTable.inspect(at: env.fleetTable),
               table.members.contains(where: { $0.backend?.hasSuffix("-desktop") != true }) {
                openFleet(env, replacingReal: demo == nil)
            }
            return
        }
        let table = FleetTable.read(env)
        feed?.refreshMembers()
        client?.refreshPreviewBinding()
        client?.bridge.refreshMembers()
        if table.members.isEmpty {
            return
        }
        client?.hideCover()
        guard Self.shouldStartBoardServer(for: table) else { return }
        let server = boardServer ?? BoardServer(env)
        client?.bridge.managementServer = server
        boardServer = server
        Task {
            if let url = try? await server.ensureRunning() {
                await MainActor.run { [weak self] in
                    guard self?.boardServer === server else { return }
                    self?.feed?.start(boardURL: url)
                    self?.peerPoller?.start(boardURL: url)
                    self?.client?.setBoardURL(url)
                }
            }
        }
    }

    private func showFirstRun(_ step: FirstRunStep) {
        wizardStep = step
        let controller = FirstRunController(startAt: step)
        controller.onInterfaceStyleChanged = { [weak self] style in
            self?.applyDisplayChoice(.interfaceStyle(style))
        }
        controller.onWatchDemo = { [weak self] in self?.watchDemo() }
        controller.onNewCaptain = { [weak self] in self?.newCaptain() }
        controller.onImport = { [weak self] in self?.importFleet() }
        firstRun = controller
        controller.show()
    }

    private func activeEnv() -> FleetEnv? {
        if let demo { return demo.env }
        if let realEnv { return realEnv }
        if case .success(let env) = prepare(resolution) {
            realEnv = env
            return env
        }
        return nil
    }

    private var hostWindow: NSWindow? {
        client ?? firstRun?.window ?? NSApp.keyWindow
    }

    private func pushLanguage() {
        let language = resolution.language
        client?.previewLanguage = language
        client?.title = "Starfix"
        feed?.language = language
        idleWindow?.updateLanguage(language)
        problem?.updateLanguage(language)
        moveBanner?.updateLanguage(language)
        pill?.syncMoveMode(DisplayEnvironment.layoutStore.isMoveMode, language: language, reset: false)
        client?.setMoveMode(DisplayEnvironment.layoutStore.isMoveMode, language: language)
        client?.bridge.invoke("Fleet", "applyLang", language)
        onLanguageChange?(language)
    }

    @MainActor
    private func startUpdatesIfNeeded() {
        guard updates == nil else { return }
        let controller = UpdateController { [weak self] in
            (self?.resolution.language ?? "zh", self?.resolution.fleetHome)
        }
        updates = controller
        controller.localUpdateObserved = localUpdateObserved
        controller.shouldDeferAutomaticUpdate = shouldDeferAutomaticUpdate
        controller.setAutomatic(fleetFeatures.updates.enabled)
    }

    /// 命令行点名检查时：只弹这一次的结果，然后自己退出。不打开主界面。
    @MainActor
    private func startOneShotUpdate() {
        guard updates == nil else { return }
        let controller = UpdateController { [weak self] in
            (self?.resolution.language ?? "zh", self?.resolution.fleetHome)
        }
        updates = controller
        controller.check(manual: true) {
            NSApp.terminate(nil)
            DispatchQueue.main.async {
                exit(0)
            }
        }
    }

    private func noteReady(drawer: Bool?, island: Bool?, client: Bool?, members: Int, questions: Int) {
        if drawer == true { drawerReady = true }
        if island == true { islandReady = true }
        if client == true { clientReady = true }
        reportedMembers = members
        reportedQuestions = questions
        pushLanguage()
        if drawerReady && islandReady && clientReady {
            if PreviewCapture.requested {
                PreviewCapture.startIfRequested(session: self)
            } else {
                finishSmoke(timedOut: false)
            }
        }
    }

    private func finishSmoke(timedOut: Bool) {
        guard !smokeFinished, let smokePath, let env = activeEnv() else { return }
        smokeFinished = true
        SmokeReport.writeReady(
            drawerReady: drawerReady,
            islandReady: islandReady,
            clientReady: clientReady,
            members: reportedMembers,
            questions: reportedQuestions,
            scriptsDir: env.scriptsDir.path,
            to: smokePath
        )
        teardownWindows()
        boardServer?.stop()
        exit(timedOut ? 1 : 0)
    }

    private func fail(_ problemInfo: StartupProblem) {
        if smokePath != nil || PreviewCapture.floatingPlaneDemo || PreviewCapture.sendConfirmDemo {
            fputs("\(problemInfo.diagnostics)\n", stderr)
            exit(2)
        }
        let alert = StartupAlert(problem: problemInfo, language: resolution.language)
        alert.onRecheck = { [weak self] in
            Task { @MainActor in self?.start() }
        }
        problem = alert
        alert.show()
    }

    private func notice(_ text: String) {
        let alert = NSAlert()
        alert.messageText = text
        alert.addButton(withTitle: L("知道了", "OK", language))
        alert.window.center()
        alert.runModal()
    }

    private func teardownWindows() {
        moveBanner?.orderOut(nil)
        drawer?.teardown()
        island?.teardown()
        memoryMonitor.bind(nil)
        feed?.stop()
        feed = nil
        peerPoller?.stop()
        peerPoller = nil
        client?.hideDemoBanner()
        client?.teardown()
        drawer = nil
        island = nil
        client = nil
        drawerReady = false
        islandReady = false
        clientReady = false
    }

    private func relaunch() {
        let bundle = Bundle.main.bundleURL
        guard bundle.pathExtension == "app" else {
            notice(L("请退出后重新打开。从源码直接跑的时候，重新启动按钮不起作用。", "Please quit and reopen manually. Relaunch is unavailable when running directly from source.", language))
            return
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/sh")
        var environment = ProcessInfo.processInfo.environment
        environment["RELAUNCH_PID"] = String(ProcessInfo.processInfo.processIdentifier)
        environment["RELAUNCH_APP"] = bundle.path
        proc.environment = environment
        proc.arguments = ["-c", "nohup /bin/sh -c 'while kill -0 \"$RELAUNCH_PID\" 2>/dev/null; do sleep 0.2; done; /usr/bin/open \"$RELAUNCH_APP\"' >/dev/null 2>&1 &"]
        if DisplayEnvironment.suite != nil, let executable = Bundle.main.executableURL {
            environment["RELAUNCH_EXECUTABLE"] = executable.path
            proc.environment = environment
            proc.arguments = ["-c", #"nohup /bin/sh -c 'while kill -0 "$RELAUNCH_PID" 2>/dev/null; do sleep 0.2; done; exec "$RELAUNCH_EXECUTABLE"' >/dev/null 2>&1 &"#]
        }
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
        } catch {
            notice(L("没能重新启动。请退出后自己再打开一次。", "Could not relaunch automatically. Please quit and reopen manually.", language))
            return
        }
        NSApp.terminate(nil)
    }
}
