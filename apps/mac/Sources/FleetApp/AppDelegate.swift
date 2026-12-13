import AppKit
import FleetCore

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, NSMenuItemValidation {
    private let session: FleetSession
    private var smokeDriver: SmokeDriverListener?
    private let preferences = DisplayEnvironment.preferences
    private let permissions = PermissionsWindow(defaults: DisplayEnvironment.preferences.defaults)
    private var releaseNotesWindow: NSWindow?
    private var lang: String { session.language }
    private func t(_ zh: String, _ en: String) -> String { L(zh, en, lang) }

    init(session: FleetSession) {
        self.session = session
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        QuitSignals.install()
        session.drawerMenu = { [weak self] in self?.contextMenu() }
        session.languageChanged = { [weak self] in
            self?.setupMainMenu()
            self?.permissions.refreshLanguage()
            self?.refreshReleaseNotes()
        }
        session.onPermissions = { [weak self] in self?.permissions.show() }
        session.localUpdateObserved = { [weak self] in self?.permissions.observedLocalUpdate() }
        session.shouldDeferAutomaticUpdate = { [weak self] in self?.permissions.defersAutomaticUpdate == true }
        session.start()
        smokeDriver = SmokeDriver.mount(session: session)
        setupMainMenu()
        if session.shouldGuidePermissions {
            permissions.start(firstRun: session.needsPermissionIntroduction)
        }
    }

    func applicationDidBecomeActive(_ notification: Notification) { permissions.becameActive() }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        session.reopenWindows()
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        smokeDriver?.stop()
        session.shutdown()
    }

    @discardableResult
    private func item(_ menu: NSMenu, _ title: String, _ action: Selector, _ key: String = "", responder: Bool = false) -> NSMenuItem {
        let item = menu.addItem(withTitle: title, action: action, keyEquivalent: key)
        if !responder { item.target = self }
        return item
    }

    private func submenu(_ root: NSMenu, _ title: String) -> NSMenu {
        let menu = NSMenu(title: title)
        root.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = menu
        return menu
    }

    private func choices(_ menu: NSMenu, _ options: [DisplayChoice]) {
        menu.delegate = self
        let screens = DisplayEnvironment.screens.map(\.display)
        for choice in options {
            let entry = item(menu, choice.title(lang), #selector(selectChoice(_:)))
            entry.representedObject = choice
            if choice == .moveMode {
                entry.keyEquivalent = "m"
                entry.keyEquivalentModifierMask = [.command, .shift]
            }
            entry.state = choice.selected(in: preferences, among: screens) ? .on : .off
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        let screens = DisplayEnvironment.screens.map(\.display)
        for entry in menu.items {
            if entry.action == #selector(checkForUpdates) {
                let release = session.availableUpdate
                entry.title = UpdateCopy.menuTitle(language: lang, availableBuild: release?.build, version: release?.version)
            } else if let choice = entry.representedObject as? DisplayChoice {
                entry.state = choice.selected(in: preferences, among: screens) ? .on : .off
            } else if entry.action == #selector(selectLanguage(_:)) {
                entry.state = entry.representedObject as? String == lang ? .on : .off
            }
        }
    }

    private func contextMenu() -> NSMenu {
        let menu = NSMenu()
        choices(menu, [.moveMode] + DisplayChoice.sides + [.resetAll])
        menu.addItem(.separator())
        item(menu, t("隐藏成员栏", "Hide Member Bar"), #selector(hideDrawer))
        item(menu, t("打开设置…", "Open Settings…"), #selector(showSettings))
        return menu
    }

    private func setupMainMenu() {
        let main = NSMenu()
        let appMenu = submenu(main, "Starfix")
        appMenu.delegate = self
        item(appMenu, t("关于 Starfix", "About Starfix"), #selector(about))
        item(appMenu, t("更新日志…", "Release Notes…"), #selector(showReleaseNotes))
        appMenu.addItem(.separator())
        item(appMenu, t("设置…", "Settings…"), #selector(showSettings), ",")
        item(appMenu, t("权限…", "Permissions…"), #selector(showPermissions))
        item(appMenu, UpdateCopy.menuTitle(language: lang), #selector(checkForUpdates))
        appMenu.addItem(.separator())
        item(appMenu, t("隐藏 Starfix", "Hide Starfix"), #selector(NSApplication.hide(_:)), "h", responder: true)
        item(appMenu, t("隐藏其他", "Hide Others"), #selector(NSApplication.hideOtherApplications(_:)), "h", responder: true)
            .keyEquivalentModifierMask = [.option, .command]
        appMenu.addItem(.separator())
        item(appMenu, t("退出 Starfix", "Quit Starfix"), #selector(NSApplication.terminate(_:)), "q", responder: true)

        let fleet = submenu(main, t("舰队", "Fleet"))
        item(fleet, t("新建舰长…", "New Captain…"), #selector(newCaptain), "n")
        item(fleet, t("把我已经在用的助手会话搬进来", "Import Existing Agent Sessions…"), #selector(importFleet))
        item(fleet, t("全部重新开", "Restart All Sessions"), #selector(restartAll))
        item(fleet, t("看书记日报", "Secretary’s Daily Report"), #selector(showReport))
        item(fleet, t("看演示", "Watch Demo"), #selector(watchDemo))
        item(fleet, t("打开舰队文件夹", "Open Fleet Folder"), #selector(openFleetFolder))

        let edit = submenu(main, t("编辑", "Edit"))
        item(edit, t("剪切", "Cut"), #selector(NSText.cut(_:)), "x", responder: true)
        item(edit, t("拷贝", "Copy"), #selector(NSText.copy(_:)), "c", responder: true)
        item(edit, t("粘贴", "Paste"), #selector(NSText.paste(_:)), "v", responder: true)
        item(edit, t("全选", "Select All"), #selector(NSText.selectAll(_:)), "a", responder: true)

        let view = submenu(main, t("显示", "View"))
        view.delegate = self
        choices(view, [.moveMode, .resetAll])
        view.addItem(.separator())
        let interfaceStyle = submenu(view, t("界面样式", "Interface Style"))
        choices(interfaceStyle, DisplayChoice.interfaceStyles)
        let drawer = submenu(view, t("成员栏", "Member Bar"))
        choices(drawer, [.visible])
        drawer.addItem(.separator())
        choices(drawer, DisplayChoice.sides)
        let island = submenu(view, t("答题与提醒位置", "Questions and Notifications"))
        choices(island, DisplayChoice.modes)
        island.addItem(.separator())
        choices(island, [.compact])
        let language = submenu(view, t("语言", "Language"))
        language.delegate = self
        for (title, id) in [("中文", "zh"), ("English", "en")] {
            item(language, title, #selector(selectLanguage(_:))).representedObject = id
        }
        view.addItem(.separator())
        item(view, t("左栏宽度复位", "Reset Sidebar Width"), #selector(resetWidth))

        let window = submenu(main, t("窗口", "Window"))
        item(window, t("最小化", "Minimize"), #selector(NSWindow.performMiniaturize(_:)), "m", responder: true)
        item(window, t("关闭窗口", "Close Window"), #selector(NSWindow.performClose(_:)), "w", responder: true)
        item(window, t("Starfix 主窗口", "Starfix Main Window"), #selector(reopen), "0")
        item(window, t("前置全部窗口", "Bring All to Front"), #selector(NSApplication.arrangeInFront(_:)), responder: true)

        NSApp.mainMenu = main
    }

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if item.action == #selector(showReport) || item.action == #selector(resetWidth) { return session.hasClient }
        return true
    }

    @objc private func about() {
        let bundle = Bundle.main
        let date = try? bundle.executableURL?.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        NSApp.orderFrontStandardAboutPanel(options: AboutPanel.options(info: LocalVersion.info, date: date, language: lang))
    }

    @objc private func showReleaseNotes() {
        if releaseNotesWindow == nil {
            let fresh = ReleaseNotesWindow.make(language: lang, changelog: Changelog.bundled() ?? Changelog(entries: []))
            fresh.center()
            releaseNotesWindow = fresh
        }
        refreshReleaseNotes()
        releaseNotesWindow?.makeKeyAndOrderFront(nil)
    }

    /// 窗口开着时切语言，标题和正文跟着变。没有打开就什么也不做。
    private func refreshReleaseNotes() {
        guard let window = releaseNotesWindow else { return }
        let fresh = ReleaseNotesWindow.make(language: lang, changelog: Changelog.bundled() ?? Changelog(entries: []))
        window.title = fresh.title
        window.contentView = fresh.contentView
    }

    @objc private func selectChoice(_ sender: NSMenuItem) {
        guard let choice = sender.representedObject as? DisplayChoice else { return }
        session.applyDisplayChoice(choice)
    }
    @objc private func selectLanguage(_ sender: NSMenuItem) {
        if let value = sender.representedObject as? String { session.setLanguage(value) }
    }
    @objc private func hideDrawer() { preferences.setVisible(false) }
    @objc private func showPermissions() { permissions.show() }
    @objc private func showSettings() { session.showSettings() }
    @objc private func checkForUpdates() { session.checkForUpdates() }
    @objc private func newCaptain() { session.newCaptain() }
    @objc private func importFleet() { session.importFleet() }
    @objc private func restartAll() { session.restartAll() }
    @objc private func watchDemo() { session.watchDemo() }
    @objc private func openFleetFolder() { session.openFleetFolder() }
    @objc private func reopen() { session.reopenWindows() }
    @objc private func resetWidth() { session.resetSidebarWidth() }
    @objc private func showReport() { session.showReport() }
}
