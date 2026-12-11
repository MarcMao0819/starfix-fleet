import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@Suite(.serialized) @MainActor
struct FeatureSettingsTests {
    private func views(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(views)
    }

    @Test func handoffQuotaKeepsItsPreferenceKey() {
        let feature = fleetFeatures.handoffQuota
        #expect(feature.rawValue == "handoffQuota")
        #expect(feature.key == "fleet.feature.handoffQuota")
        #expect(feature.zh == "交接时附上舰队额度")
        #expect(feature.explanation == "交接时读取舰队各家订阅的剩余额度和重置日期，附在给接班成员的消息末尾。")
    }

    @Test func defaultsAndMenuUseTheSameIsolatedPreferences() async throws {
        let domain = "settings-test-" + UUID().uuidString
        let otherDomain = domain + "-other"
        let defaults = try #require(UserDefaults(suiteName: domain))
        let other = try #require(UserDefaults(suiteName: otherDomain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let path = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).path
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: path)
        let content = try #require(settings.window.contentView)
        #expect(!FleetFeature.allCases.isEmpty)
        #expect(Set(FleetFeature.allCases.map(\.key)).count == FleetFeature.allCases.count)
        let buttons = views(content).compactMap { $0 as? NSButton }
        for feature in FleetFeature.allCases {
            let initial = feature != fleetFeatures.newHandoff
            let button = try #require(buttons.first { $0.title == feature.zh })
            #expect(feature.enabled(in: defaults) == initial)
            #expect((button.state == .on) == initial)
            button.performClick(nil)
            #expect(feature.enabled(in: defaults) != initial)
            #expect(feature.enabled(in: other) == initial)
        }
        var openedPermissions = false
        settings.onPermissions = { openedPermissions = true }
        let permissions = try #require(buttons.first { $0.title == "权限…" })
        permissions.performClick(nil)
        #expect(openedPermissions)
        #expect(!ComposerAccessory.bubbles.visible(in: defaults))
        ComposerAccessory.bubbles.set(true, in: defaults)
        try await Task.sleep(for: .milliseconds(50))
        #expect(buttons.first { $0.title == "回复气泡" }?.state == .on)
        let memberBar = try #require(buttons.first { $0.title == "成员栏" })
        #expect(!DisplayChoice.visible.selected(in: prefs))
        DisplayChoice.visible.apply(to: prefs)
        try await Task.sleep(for: .milliseconds(100))
        #expect(memberBar.state == .on)
        settings.window.setContentSize(NSSize(width: 390, height: 320))
        content.layoutSubtreeIfNeeded()
        let scroll = try #require(views(content).compactMap { $0 as? NSScrollView }.first)
        let document = try #require(scroll.documentView)
        #expect(document.frame.height > scroll.contentView.bounds.height)
        #expect(document.frame.width == scroll.contentView.bounds.width)
        for button in buttons where button.isDescendant(of: document) {
            #expect(button.convert(button.bounds, to: document).maxX <= document.bounds.width)
        }
    }

    @Test func stewardScopePickerOffersTheThreeValuesAndWritesThePreference() throws {
        let domain = "settings-steward-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let path = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).path
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: path)
        let content = try #require(settings.window.contentView)
        #expect(DisplayChoice.stewardScopes == [.stewardScope(.off), .stewardScope(.nonClaudeOnly), .stewardScope(.all)])
        let popup = try #require(views(content).compactMap { $0 as? NSPopUpButton }.first {
            $0.itemTitles == DisplayChoice.stewardScopes.map { $0.title("zh") }
        })
        #expect(popup.titleOfSelectedItem == "关")
        #expect(DisplayChoice.stewardScopes.map { $0.title("en") } == ["Off", "Non-Claude only", "All vendors"])
        for (scope, title) in [(StewardScope.nonClaudeOnly, "只接非 Claude"), (.all, "全厂商"), (.off, "关")] {
            popup.selectItem(withTitle: title)
            popup.sendAction(popup.action, to: popup.target)
            #expect(DisplayPreferences(UserDefaults(suiteName: domain)!).stewardScope == scope)
            #expect(DisplayChoice.stewardScope(scope).selected(in: prefs))
            #expect(popup.titleOfSelectedItem == title)
        }
    }

    @Test func stewardScopeNoteCoversNonClaudeVendorsAndSwapSessions() throws {
        let domain = "settings-steward-note-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let path = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).path
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: path)
        let content = try #require(settings.window.contentView)

        let zhNotes = views(content).compactMap { $0 as? NSTextField }.map(\.stringValue)
        let zhNote = try #require(zhNotes.first { $0.contains("只接非 Claude") && $0.contains("全厂商") })
        for vendor in ["Codex", "GLM", "MiniMax", "agy", "Cursor", "opencode"] {
            #expect(zhNote.contains(vendor), "Chinese steward scope note should mention \(vendor)")
        }
        #expect(zhNote.contains("顶班"))
        #expect(zhNote.contains("不让路"))

        settings.updateLanguage("en")
        let enNotes = views(content).compactMap { $0 as? NSTextField }.map(\.stringValue)
        let enNote = try #require(enNotes.first { $0.contains("Non-Claude only") && $0.contains("All vendors") })
        for vendor in ["Codex", "GLM", "MiniMax", "agy", "Cursor", "opencode"] {
            #expect(enNote.contains(vendor), "English steward scope note should mention \(vendor)")
        }
        #expect(enNote.contains("swap"))
        #expect(enNote.contains("do not yield"))
    }

    @Test func idleMembersStartupAlertAndWelcomeCardKeepButtonsInBoundsAndSyncLanguage() throws {
        _ = NSApplication.shared
        let manyMembers = (1...24).map { IdleMember(key: "m\($0)", name: "成员 \($0)") }
        let idle = IdleMembersWindow(members: manyMembers, language: "zh")
        let idleContent = try #require(idle.window.contentView)
        idleContent.layoutSubtreeIfNeeded()
        let reopenButton = try #require(views(idleContent).compactMap { $0 as? NSButton }.first)
        let reopenRect = reopenButton.convert(reopenButton.bounds, to: idleContent)
        #expect(reopenRect.minY >= 0 && reopenRect.maxY <= idleContent.bounds.height)
        #expect(reopenButton.title == "全部重新开")

        idle.setRestarting(true)
        #expect(!reopenButton.isEnabled)
        idle.setRowState(.restarted, for: "m1")
        idle.updateLanguage("en")
        #expect(idle.window.title == "Inactive Members")
        #expect(reopenButton.title == "Reopening…")
        idle.setRestarting(false)
        #expect(reopenButton.isEnabled && reopenButton.title == "Reopen All")
        #expect(views(idleContent).compactMap { $0 as? NSTextField }.contains { $0.stringValue.contains("Reopened") })
        idle.updateLanguage("zh")
        idle.setRowState(.pending, for: "m1")
        #expect(views(idleContent).compactMap { $0 as? NSTextField }.contains { $0.stringValue.contains("待恢复") })
        idle.setRowState(.probe, for: "m1")
        #expect(views(idleContent).compactMap { $0 as? NSTextField }.contains { $0.stringValue.contains("没能确认是否在跑") })

        let longText = Array(repeating: "diagnostic/path/segment/for/startup/check/remedy", count: 18)
            .joined(separator: "\n")
        let problem = StartupProblem(step: "检查失败", why: longText, remedy: longText)
        let startup = StartupAlert(problem: problem, language: "zh")
        let startupContent = try #require(startup.window.contentView)
        startupContent.layoutSubtreeIfNeeded()
        let startupButtons = views(startupContent).compactMap { $0 as? NSButton }
        #expect(startupButtons.count == 3)
        for button in startupButtons {
            let rect = button.convert(button.bounds, to: startupContent)
            #expect(rect.minY >= 0 && rect.maxY <= startupContent.bounds.height)
            #expect(rect.maxX <= startupContent.bounds.width)
        }
        startup.updateLanguage("en")
        #expect(startup.window.title == "Startup Check Failed")
        #expect(startupButtons.map(\.title) == ["Copy Diagnostics", "Check Again", "Quit"])

        let welcome = WelcomeCard(language: "zh", onNewCaptain: {}, onImport: {}, onDemo: {})
        welcome.frame = NSRect(x: 0, y: 0, width: 720, height: 480)
        welcome.layoutSubtreeIfNeeded()
        welcome.updateLanguage("en")
        let welcomeTitles = views(welcome).compactMap { $0 as? NSButton }.map(\.title)
        #expect(welcomeTitles == ["New Captain", "Import Fleet", "Watch Demo"])
        #expect(views(welcome).compactMap { $0 as? NSTextField }.contains { $0.stringValue == "Your fleet is empty" })
    }

    @Test func defaultFleetHomeLoadsAndSavesTokenAndQuotaSourcesWithoutCustomHomeOverride() throws {
        let domain = "settings-default-home-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let prefs = DisplayPreferences(defaults)
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let defaultHome = FleetFolder.defaultPath(homeDirectory: root.path)
        let settings = SettingsController(language: "zh", preferences: prefs, settingsHome: root.path)
        let content = try #require(settings.window.contentView)
        let editableFields = views(content).compactMap { $0 as? NSTextField }.filter(\.isEditable)
        try #require(editableFields.count >= 4)
        #expect(editableFields[0].placeholderString == defaultHome)
        #expect(editableFields[0].stringValue.isEmpty)

        editableFields[2].stringValue = "https://example.invalid/tokens"
        editableFields[3].stringValue = "/usr/bin/true --quota"
        let saveButton = try #require(views(content).compactMap { $0 as? NSButton }.first { $0.title == "保存" })
        saveButton.performClick(nil)

        let savedConfig = FleetFileConfig.load(home: defaultHome)
        #expect(savedConfig.tokensURL == "https://example.invalid/tokens")
        #expect(savedConfig.quotaCommand == "/usr/bin/true --quota")
        #expect(SettingsStore.load(homeDirectory: root.path).fleetHome == nil)

        let reopened = SettingsController(language: "zh", preferences: prefs, settingsHome: root.path)
        let reopenedFields = views(try #require(reopened.window.contentView)).compactMap { $0 as? NSTextField }.filter(\.isEditable)
        #expect(reopenedFields[2].stringValue == "https://example.invalid/tokens")
        #expect(reopenedFields[3].stringValue == "/usr/bin/true --quota")
    }

    private func waitFor(_ predicate: () async throws -> Bool) async throws {
        for _ in 0..<100 {
            if try await predicate() { return }
            try await Task.sleep(for: .milliseconds(40))
        }
        try #require(Bool(false), "Timed out waiting for the test window")
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["FLEET_PREFERENCES_SUITE"] == "SETTINGS"))
    func liveFeaturesAndSettingsPages() async throws {
        let domain = try #require(DisplayEnvironment.suite)
        let prefs = DisplayEnvironment.preferences
        let old = prefs.defaults.persistentDomain(forName: domain)
        defer {
            if let old { prefs.defaults.setPersistentDomain(old, forName: domain) }
            else { prefs.defaults.removePersistentDomain(forName: domain) }
        }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME":root.path, "FLEET_SCRIPTS_DIR":root.path, "FLEET_TMUX":"/usr/bin/false"])
        let terminalID = UUID().uuidString
        try Data(#"{"a":{"role":"captain","name":"演示舰长","backend":"iterm","iterm":"\#(terminalID)"},"c":{"role":"crew","captain":"a","name":"桌面成员","backend":"codex-desktop","execution_location":"cloud","agent_session":"synthetic-cloud"}}"#.utf8).write(to: env.fleetTable)
        for feature in FleetFeature.allCases { feature.set(feature.initial, in: prefs.defaults) }
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        let island = IslandPanel(env: env, feed: feed)
        let client = ClientWindow(env:env,moduleDefaults:prefs.defaults,moduleDisplays:{
            let r = CGRect(x:0,y:0,width:1200,height:800)
            return [RailDisplay(frame:r,visible:r,id:"fixture")]
        })
        let controller = SettingsController(language: "zh", preferences: prefs, settingsHome: root.path)
        defer {
            controller.window.orderOut(nil)
            island.teardown()
            drawer.teardown()
            client.teardown()
            client.orderOut(nil)
            feed.stop()
        }
        let output = ProcessInfo.processInfo.environment["FLEET_SETTINGS_TEST_SHOTS"].map { URL(fileURLWithPath: $0) }
        let content = try #require(controller.window.contentView)
        let scroll = try #require(views(content).compactMap { $0 as? NSScrollView }.first)
        if let output {
            try #require(ProcessInfo.processInfo.environment["FLEET_PREFERENCES_SUITE"] == "SETTINGS")
            try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
            for lang in ["zh", "en"] {
                controller.updateLanguage(lang)
                for (label, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
                    let window = controller.window
                    window.appearance = NSAppearance(named: appearance)
                    window.setContentSize(NSSize(width: 570, height: 620))
                    content.layoutSubtreeIfNeeded()
                    let height = try #require(scroll.documentView?.frame.height)
                    window.setContentSize(NSSize(width: 570, height: height + 60))
                    content.layoutSubtreeIfNeeded()
                    try await Task.sleep(for: .milliseconds(100))
                    let frame = try #require(content.superview)
                    try snapshot(frame, file: output.appendingPathComponent("settings-\(lang)-\(label).png"))
                }
            }
        }

        let update = UpdateController { ("zh", nil) }
        update.setAutomatic(false)
        #expect(!update.automaticScheduled)
        update.setAutomatic(true)
        #expect(update.automaticScheduled)
        update.setAutomatic(false)
        #expect(!update.automaticScheduled)

        prefs.setIsland(.on)
        island.show()
        drawer.show()
        #expect(island.isVisible && island.hoverInstalled)
        #expect(drawer.hoverInstalled && drawer.scrollInstalled)
        fleetFeatures.railHover.set(false, in: prefs.defaults)
        drawer.refreshPreferences()
        #expect(!drawer.hoverInstalled && drawer.scrollInstalled)
        fleetFeatures.railScroll.set(false, in: prefs.defaults)
        drawer.refreshPreferences()
        #expect(!drawer.scrollInstalled)
        fleetFeatures.islandHover.set(false, in: prefs.defaults)
        island.refreshPreferences()
        #expect(island.isVisible && !island.hoverInstalled)
        #expect(!MouseWatch.shared.installed)
        fleetFeatures.island.set(false, in: prefs.defaults)
        island.refreshPreferences()
        #expect(!island.isVisible && !feed.islandDraws)
        fleetFeatures.codexDesktop.set(false, in: prefs.defaults)
        #expect(FleetTable.read(env).members.map(\.key) == ["a"])

        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)
        try await waitFor { client.bridge.pageLoaded }
        // Check new registrations through the actual CLI in the very same suite.
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let registration = repo.appendingPathComponent("scripts/fleet-member.py")
        for (key, enabled) in [("first", true), ("second", false)] {
            fleetFeatures.newHandoff.set(enabled, in: prefs.defaults)
            let command = Process()
            command.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            command.arguments = [registration.path, "add", "--key", key, "--role", "crew", "--captain", "a",
                                 "--name", key, "--cmd", "claude"]
            command.environment = ProcessInfo.processInfo.environment.merging([
                "FLEET_HOME":root.path, "FLEET_TABLE":env.fleetTable.path,
                "PYTHONDONTWRITEBYTECODE":"1",
            ]) { _, new in new }
            try command.run()
            command.waitUntilExit()
            try #require(command.terminationStatus == 0)
            let rows = FleetTable.read(env).members
            #expect(rows.first { $0.key == key }?.autoHandoff == enabled)
            #expect(rows.first { $0.key == "first" }?.autoHandoff == true)
            #expect(rows.first { $0.key == "a" }?.autoHandoff == nil)
        }

        // An isolated recorder stands in for the desktop sender. No desktop is contacted.
        try """
            import json, os, sys
            from pathlib import Path
            Path(os.environ["FLEET_HOME"], "sent.json").write_text(json.dumps(sys.argv[1:]))
            print("DELIVERED")
            """.write(to: root.appendingPathComponent("send-desktop.py"), atomically: true, encoding: .utf8)
        let sent = root.appendingPathComponent("sent.json")
        fleetFeatures.codexDesktop.set(true, in: prefs.defaults)
        client.bridge.pushFeatures()
        client.bridge.refreshMembers()
        let say = """
            window.webkit.messageHandlers.fleet.postMessage({type:'say',id:'example',to:'c',
              text:'augmented text',plainText:'typed text'}); true
            """
        _ = try await web.evaluateJavaScript("window.confirmations=0; MemberChat.confirmCloud=async()=>{window.confirmations++;return false}; true")
        _ = try await web.evaluateJavaScript(say)
        try await waitFor { try await web.evaluateJavaScript("window.confirmations === 1") as? Bool == true }
        #expect(!FileManager.default.fileExists(atPath: sent.path))
        fleetFeatures.cloudConfirm.set(false, in: prefs.defaults)
        _ = try await web.evaluateJavaScript(say)
        try await waitFor { FileManager.default.fileExists(atPath: sent.path) }
        let args = try JSONDecoder().decode([String].self, from: Data(contentsOf: sent))
        #expect(args.contains("typed text") && !args.contains("augmented text"))
        #expect(try await web.evaluateJavaScript("window.confirmations") as? Int == 1)

        func usage() async throws {
            _ = try await web.evaluateJavaScript("""
                Fleet.receiveBoard({members:[{key:'a',role:'captain',name:'演示舰长'}],questions:[],crew:[]});
                Fleet.receiveUsage({quota:[{name:'Claude',week:40,short:20}],tokens:{per_min:125,spark:[1,2,3]}});
                """)
        }
        func webShot(_ name: String) async throws {
            guard let output else { return }
            let image = try await web.takeSnapshot(configuration: nil)
            let data = try #require(image.tiffRepresentation.flatMap(NSBitmapImageRep.init(data:))?.representation(using:.png, properties:[:]))
            try data.write(to: output.appendingPathComponent(name + ".png"))
        }
        try await usage()
        fleetFeatures.quota.set(false, in: prefs.defaults)
        client.bridge.pushFeatures()
        try await waitFor { try await web.evaluateJavaScript("quotaModule.hidden && !tokenModule.hidden") as? Bool == true }
        try await webShot("quota-off")
        fleetFeatures.quota.set(true, in: prefs.defaults)
        fleetFeatures.tokens.set(false, in: prefs.defaults)
        client.bridge.pushFeatures()
        try await usage()
        try await waitFor { try await web.evaluateJavaScript("!quotaModule.hidden && tokenModule.hidden") as? Bool == true }
        try await webShot("tokens-off")
        client.setMoveMode(true, language: "zh")
        _ = try await web.evaluateJavaScript("""
            FleetClient.openMember({key:'a',name:'演示舰长'});
            const input = FleetModules.find('memberInput');
            input.value='未发草稿'; input.dispatchEvent(new Event('input'));
            const grip = document.querySelector('[data-module=composer]');
            grip.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:4,clientX:60,clientY:60}));
            for (const type of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(type,{pointerId:4,clientX:innerWidth+40,clientY:60}));
            true
            """)
        try await waitFor { client.modules.panels["composer"] != nil }
        client.setMoveMode(false, language: "zh")
        let composerPanel = try #require(client.modules.panels["composer"])
        drawer.dock(to: composerPanel)
        #expect(drawer.dockOutsideClickInstalled && !drawer.hoverInstalled)
        fleetFeatures.dockDismiss.set(false, in: prefs.defaults)
        drawer.refreshPreferences()
        #expect(!drawer.dockOutsideClickInstalled)
        drawer.dock(to: nil)
        let edge = client.modules.screenEdge
        edge.restore("left", sleeping: true)
        #expect(edge.tucked)
        fleetFeatures.edgeTuck.set(false, in: prefs.defaults)
        client.modules.applyMotionSettings()
        #expect(!edge.tucked && !edge.hasIdleTask && edge.handle?.isVisible != true)
        edge.resumeSleepAfterLayout()
        #expect(!edge.tucked && !edge.hasIdleTask)
        fleetFeatures.joinMotion.set(false, in: prefs.defaults)
        client.modules.applyMotionSettings()
        let panel = try #require(client.modules.panels["composer"])
        let target = panel.frame.origin
        panel.setFrameOrigin(CGPoint(x:target.x+1,y:target.y))
        panel.settle(at:target) {}
        #expect(panel.frame.origin == target)
        let effects = ModuleEffects()
        let a = CGRect(x:100,y:100,width:80,height:100)
        let b = a.offsetBy(dx:90,dy:0)
        effects.bridge(a,toward:[b])
        #expect(effects.liquidPanel.isVisible)
        effects.motion = false
        effects.bridge(a,toward:[b])
        #expect(!effects.liquidPanel.isVisible)
        fleetFeatures.floatingComposer.set(false, in: prefs.defaults)
        client.bridge.pushFeatures()
        client.modules.sync()
        try await waitFor { client.modules.panels["composer"] == nil }
        #expect(try await web.evaluateJavaScript("document.querySelector('#memberInput').value") as? String == "未发草稿")
        // Detach a real module, turn the feature off and check both sides of the bridge.
        client.setMoveMode(true, language:"zh")
        _ = try await web.evaluateJavaScript("""
            const handle = document.querySelector('[data-module=title]');
            const pos = handle.getBoundingClientRect();
            handle.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:3,clientX:pos.x+4,clientY:pos.y+4}));
            for (const type of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(type,{pointerId:3,clientX:innerWidth+40,clientY:65}));
            true
            """)
        try await waitFor { client.modules.panels["title"] != nil }
        fleetFeatures.modules.set(false, in: prefs.defaults)
        client.bridge.pushFeatures()
        client.modules.load(force:true)
        client.setMoveMode(true, language:"zh")
        try await waitFor { client.modules.panels.isEmpty }
        #expect(!client.modules.editing)
        #expect(try await web.evaluateJavaScript("!document.body.classList.contains('editing-modules')") as? Bool == true)
        client.setMoveMode(false, language:"zh")

        fleetFeatures.preview.set(false, in: prefs.defaults)
        client.openTerminalTab(key:"a")
        client.refreshPreviewPolicy()
        var refused = false
        ITermPreviewConnection.shared.watch(terminalID, token: "test") { refused = $0 == nil }
        #expect(refused && !ITermPreviewConnection.shared.running)
        let clientContent = try #require(client.contentView)
        let tab = try #require(views(clientContent).compactMap { $0 as? TerminalTab }.first)
        #expect(views(tab).compactMap { $0 as? NSTextField }.contains { $0.stringValue.contains("预览已关闭") })
        if let output {
            try snapshot(tab, file: output.appendingPathComponent("preview-off.png"))
        }
    }

    private func snapshot(_ view: NSView, file: URL) throws {
        view.layoutSubtreeIfNeeded()
        let rep = try #require(view.bitmapImageRepForCachingDisplay(in: view.bounds))
        view.cacheDisplay(in: view.bounds, to: rep)
        try #require(rep.representation(using: .png, properties: [:])).write(to: file)
    }
}
