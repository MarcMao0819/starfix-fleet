import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

@Suite(.serialized) @MainActor
struct InterfaceStyleAppTests {
    private func allViews(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(allViews)
    }

    private let laptopScreens = [
        RailDisplay(
            frame: CGRect(x: 0, y: 0, width: 1512, height: 993),
            visible: CGRect(x: 0, y: 62, width: 1512, height: 893),
            id: "laptop-main"
        )
    ]

    private let wideScreens = [
        RailDisplay(
            frame: CGRect(x: 0, y: 0, width: 2560, height: 1440),
            visible: CGRect(x: 0, y: 60, width: 2560, height: 1355),
            id: "wide-main"
        )
    ]

    @Test("界面样式中英文标题与菜单项完整")
    func interfaceStyleTitles() {
        #expect(DisplayChoice.interfaceStyle(.full).title("zh") == "完整")
        #expect(DisplayChoice.interfaceStyle(.minimal).title("zh") == "极简")
        #expect(DisplayChoice.interfaceStyle(.full).title("en") == "Full")
        #expect(DisplayChoice.interfaceStyle(.minimal).title("en") == "Minimal")
        #expect(DisplayChoice.interfaceStyles == [.interfaceStyle(.full), .interfaceStyle(.minimal)])
    }

    @Test("设置窗口包含界面样式选项并支持中英文与回调")
    func settingsWindowIncludesInterfaceStylePicker() throws {
        let domain = "settings-style-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).path
        let controller = SettingsController(language: "zh", preferences: prefs, settingsHome: home)
        let content = try #require(controller.window.contentView)

        let labels = allViews(content).compactMap { $0 as? NSTextField }.map(\.stringValue)
        #expect(labels.contains("界面样式"))
        #expect(labels.contains("答题与提醒位置"))

        let popups = allViews(content).compactMap { $0 as? NSPopUpButton }
        let stylePopup = try #require(popups.first { popup in
            popup.itemTitles == ["完整", "极简"]
        })
        #expect(stylePopup.selectedItem?.representedObject as? DisplayChoice == .interfaceStyle(.full))

        var picked: [DisplayChoice] = []
        controller.onDisplayChoice = { choice in
            picked.append(choice)
            choice.apply(to: prefs, among: self.laptopScreens)
        }
        stylePopup.selectItem(at: 1)
        stylePopup.sendAction(stylePopup.action, to: stylePopup.target)
        #expect(picked == [.interfaceStyle(.minimal)])
        #expect(prefs.interfaceStyle == .minimal)

        controller.updateLanguage("en")
        let enLabels = allViews(content).compactMap { $0 as? NSTextField }.map(\.stringValue)
        #expect(enLabels.contains("Interface Style"))
        #expect(stylePopup.itemTitles == ["Full", "Minimal"])
        #expect(stylePopup.selectedItem?.representedObject as? DisplayChoice == .interfaceStyle(.minimal))
    }

    @Test("首次开始设置提供界面样式选择并支持中英文")
    func firstRunWindowOffersInterfaceStyleChoice() throws {
        let domain = "firstrun-style-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let previousLang = FormCopy.language
        defer { FormCopy.language = previousLang }

        FormCopy.language = "zh"
        let zhController = FirstRunController(
            startAt: .choice,
            preferences: prefs,
            displays: { self.laptopScreens }
        )
        let zhContent = try #require(zhController.window.contentView)
        let zhButtons = allViews(zhContent).compactMap { $0 as? NSButton }
        let fullBtn = try #require(zhButtons.first { $0.title == "完整" })
        let minimalBtn = try #require(zhButtons.first { $0.title == "极简" })
        #expect(fullBtn.state == .on)
        #expect(minimalBtn.state == .off)

        minimalBtn.performClick(nil)
        #expect(prefs.interfaceStyle == .minimal)
        #expect(minimalBtn.state == .on)
        #expect(fullBtn.state == .off)

        fullBtn.performClick(nil)
        #expect(prefs.interfaceStyle == .full)
        #expect(fullBtn.state == .on)
        #expect(minimalBtn.state == .off)

        FormCopy.language = "en"
        let enController = FirstRunController(
            startAt: .choice,
            preferences: prefs,
            displays: { self.laptopScreens }
        )
        let enContent = try #require(enController.window.contentView)
        let enButtons = allViews(enContent).compactMap { $0 as? NSButton }
        #expect(enButtons.contains { $0.title == "Full" })
        #expect(enButtons.contains { $0.title == "Minimal" })
        zhContent.layoutSubtreeIfNeeded()
        #expect(fullBtn.convert(fullBtn.bounds, to: zhContent).minY >= 0)
        #expect(minimalBtn.convert(minimalBtn.bounds, to: zhContent).minY >= 0)
    }

    @Test("ModuleWindows 切换极简、不同屏幕适配、切回完整与保留挪动位置")
    func moduleWindowsSwitchesAndPreservesStyles() throws {
        let domain = "module-style-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let laptop = laptopScreens
        let wide = wideScreens
        let modules = ModuleWindows(defaults: defaults, displays: { laptop })
        defer { modules.teardown() }

        var restoredPayloads: [[String: Any]] = []
        modules.invoke = { method, payload in
            if method == "restore", let map = payload as? [String: Any] {
                restoredPayloads.append(map)
            }
        }

        // Start in Full with a custom status bar position.
        let priorStatus = ModulePlacement(CGRect(x: 64, y: 840, width: 90, height: 24), desktop: true)
        let fullKey = ScreenTopology.key(for: laptop)
        modules.restoreTopologies([fullKey: try JSONEncoder().encode(["status": priorStatus])])
        #expect(Set(modules.placements.keys) == Set(["status"]))

        // Switch to Minimal -> loads all 4 modules from relative template and notifies web restore.
        #expect(modules.applyInterfaceStyle(.minimal))
        #expect(Set(modules.placements.keys) == Set(["status", "quota", "composer", "member"]))
        let lastMinimalPayload = try #require(restoredPayloads.last)
        #expect(Set(lastMinimalPayload.keys) == Set(["status", "quota", "composer", "member"]))

        // Move status in Minimal and persist.
        var movedMinimal = modules.placements
        movedMinimal["status"]?.rect = .init(CGRect(x: 180, y: 905, width: 88, height: 24))
        modules.restoreTopologies([fullKey: try JSONEncoder().encode(movedMinimal)])

        // Switch back to Full -> restores prior custom Full status placement.
        #expect(modules.applyInterfaceStyle(.full))
        #expect(modules.placements == ["status": priorStatus])

        // Switch back to Minimal -> restores moved Minimal status placement.
        #expect(modules.applyInterfaceStyle(.minimal))
        #expect(modules.placements["status"]?.rect.cgRect == CGRect(x: 180, y: 905, width: 88, height: 24))

        // On a fresh suite with a different screen size, Minimal adapts proportionally to the wide screen.
        let wideDomain = "module-style-wide-" + UUID().uuidString
        let wideDefaults = try #require(UserDefaults(suiteName: wideDomain))
        defer { wideDefaults.removePersistentDomain(forName: wideDomain) }
        let wideModules = ModuleWindows(defaults: wideDefaults, displays: { wide })
        defer { wideModules.teardown() }
        #expect(wideModules.applyInterfaceStyle(.minimal))
        let wideComposer = try #require(wideModules.placements["composer"]?.rect.cgRect)
        let laptopComposer = try #require(modules.placements["composer"]?.rect.cgRect)
        #expect(wideComposer.width > laptopComposer.width)
        #expect(wide[0].visible.contains(wideComposer))
    }

    @Test(": 极简模式启动不强呼大主窗口，且外置模块存在时优先唤起浮窗")
    func minimalModeAvoidsStealingFocusWithMainWindow() throws {
        let domain = "minimal-focus-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }

        #expect(FleetSession.shouldPresentMainWindowOnLaunch(defaults: defaults, hasMembers: true, isDemo: false))
        #expect(InterfaceStyleStore(defaults).switchStyle(to: .minimal, screens: laptopScreens))
        #expect(!FleetSession.shouldPresentMainWindowOnLaunch(defaults: defaults, hasMembers: true, isDemo: false))
        #expect(!FleetSession.shouldPresentMainWindowOnLaunch(defaults: defaults, hasMembers: false, isDemo: true))
        #expect(FleetSession.shouldPresentMainWindowOnLaunch(defaults: defaults, hasMembers: false, isDemo: false))

        let modules = ModuleWindows(defaults: defaults, displays: { self.laptopScreens })
        defer { modules.teardown() }
        #expect(modules.prefersFloatingSurface)
        #expect(!modules.revealFloatingModules(preferring: ["member", "composer"], focus: true))

        let composer = ModulePanel(view: NSView(frame: CGRect(x: 0, y: 0, width: 520, height: 120)))
        let member = ModulePanel(view: NSView(frame: CGRect(x: 0, y: 0, width: 520, height: 320)))
        modules.install(composer, id: "composer", frame: CGRect(x: 420, y: 220, width: 520, height: 120), name: "输入框")
        modules.install(member, id: "member", frame: CGRect(x: 420, y: 340, width: 520, height: 320), name: "对话")
        modules.composerOrb.collapse(animated: false)
        #expect(modules.composerOrb.collapsed)

        let revealed = modules.revealFloatingModules(preferring: ["member", "composer"], focus: true)
        #expect(revealed)
        #expect(!modules.composerOrb.collapsed)
        #expect(member.alphaValue > 0.5)
        #expect(composer.alphaValue > 0.5)
    }

    @Test(": 个人布局存档完整保存并恢复圆球落点、外置对话折叠态与界面模式")
    func personalLayoutPersistsOrbRestMemberCollapsedAndInterfaceStyle() throws {
        let domain = "personal-layout-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let layoutStore = WindowLayoutStore(defaults)

        let topo = ScreenTopology.key(for: laptopScreens)
        let orbData = Data("{\"x\":120,\"y\":240}".utf8)
        let groupOrbData = Data("{\"status\":{\"x\":300,\"y\":400}}".utf8)
        defaults.set([topo: orbData], forKey: ModuleWindows.orbRestKey)
        defaults.set([topo: groupOrbData], forKey: ModuleWindows.groupOrbRestKey)
        defaults.set(true, forKey: ModuleWindows.memberCollapsedKey)
        defaults.set(InterfaceStyle.minimal.rawValue, forKey: InterfaceStyleStore.styleKey)

        let snapshot = FleetSession.capturePersonalLayout(
            defaults: defaults,
            layoutStore: layoutStore,
            modules: [topo: Data("{}".utf8)],
            screens: laptopScreens,
            dockSide: .left
        )

        // Mutate everything away from the saved snapshot.
        defaults.removeObject(forKey: ModuleWindows.orbRestKey)
        defaults.removeObject(forKey: ModuleWindows.groupOrbRestKey)
        defaults.set(false, forKey: ModuleWindows.memberCollapsedKey)
        defaults.set(InterfaceStyle.full.rawValue, forKey: InterfaceStyleStore.styleKey)

        let restored = try #require(FleetSession.applyPersonalLayout(snapshot, to: defaults, layoutStore: layoutStore))
        #expect(restored.dockSide == .left)
        #expect((defaults.dictionary(forKey: ModuleWindows.orbRestKey)?[topo] as? Data) == orbData)
        #expect((defaults.dictionary(forKey: ModuleWindows.groupOrbRestKey)?[topo] as? Data) == groupOrbData)
        #expect(defaults.bool(forKey: ModuleWindows.memberCollapsedKey) == true)
        #expect(InterfaceStyleStore(defaults).currentStyle == .minimal)
    }

    @Test("空舰队欢迎卡采用自适应毛玻璃材质并随深浅色切换实时刷新背景色")
    func welcomeCardUsesAdaptiveMaterialAndRefreshesBackdropAcrossAppearances() throws {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 320),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        defer { window.orderOut(nil) }
        let card = WelcomeCard(language: "zh", onNewCaptain: {}, onImport: {}, onDemo: {})
        card.frame = NSRect(x: 0, y: 0, width: 480, height: 320)
        window.contentView = card

        let effect = try #require(allViews(card).compactMap { $0 as? NSVisualEffectView }.first)
        #expect(effect.material == .popover)

        window.appearance = NSAppearance(named: .aqua)
        card.viewDidChangeEffectiveAppearance()
        let lightLum = try #require(card.layer?.backgroundColor.flatMap { NSColor(cgColor: $0)?.usingColorSpace(.sRGB) })

        window.appearance = NSAppearance(named: .darkAqua)
        card.viewDidChangeEffectiveAppearance()
        let darkLum = try #require(card.layer?.backgroundColor.flatMap { NSColor(cgColor: $0)?.usingColorSpace(.sRGB) })

        #expect(lightLum.brightnessComponent > 0.8)
        #expect(darkLum.brightnessComponent < 0.35)
    }
}
