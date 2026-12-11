import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

/// SETTINGS-: 验证设置窗口动画时长策略（0.15–0.25s）与可注入「减少动态效果」开关行为。
@Suite(.serialized) @MainActor
struct SettingsMotionTests {
    private func allViews(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(allViews)
    }

    private func findById<T: NSView>(_ root: NSView, _ id: String, as type: T.Type = T.self) throws -> T {
        try #require(allViews(root).compactMap { $0 as? T }.first { $0.identifier?.rawValue == id })
    }

    private func waitUntil(
        timeout: Duration = .milliseconds(5000),
        pollInterval: Duration = .milliseconds(25),
        _ condition: () -> Bool
    ) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + timeout
        while !condition(), clock.now < deadline {
            try await Task.sleep(for: pollInterval)
        }
    }

    private func withTempEnv(_ body: @MainActor (URL, URL, UserDefaults) async throws -> Void) async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("settings-motion-\(UUID().uuidString)", isDirectory: true)
        let settingsHome = root.appendingPathComponent("settings", isDirectory: true)
        let fleetHome = root.appendingPathComponent("fleet", isDirectory: true)
        try FileManager.default.createDirectory(at: settingsHome, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: fleetHome, withIntermediateDirectories: true)
        let domain = "settings-motion-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer {
            defaults.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
        try await body(settingsHome, fleetHome, defaults)
    }

    @Test func motionDurationsStayWithinRangeAndDropToZeroWhenReduced() {
        let normal = SettingsMotionPolicy.fixed(reduceMotion: false)
        let reduced = SettingsMotionPolicy.fixed(reduceMotion: true)
        #expect(!normal.shouldReduceMotion)
        #expect(reduced.shouldReduceMotion)

        for kind in SettingsMotionPolicy.Kind.allCases {
            let duration = normal.duration(for: kind)
            #expect(duration >= 0.15 && duration <= 0.25, "Duration out of range for \(kind): \(duration)")
            #expect(reduced.duration(for: kind) == 0, "Reduce motion must zero duration for \(kind)")
        }

        // 可注入动态开关实时生效
        var reduceFlag = false
        let dynamic = SettingsMotionPolicy(reduceMotion: { reduceFlag })
        #expect(dynamic.duration(for: .categorySwitch) >= 0.15)
        reduceFlag = true
        #expect(dynamic.duration(for: .categorySwitch) == 0)

        // 减少动态效果下 perform 同步立即执行且上下文时长为 0
        var ranAnimations = false
        var ranCompletion = false
        var observedDuration: TimeInterval = -1
        var observedImplicit = true
        reduced.perform(.statusFeedback, animated: true, animations: {
            ranAnimations = true
            observedDuration = NSAnimationContext.current.duration
            observedImplicit = NSAnimationContext.current.allowsImplicitAnimation
        }, completion: {
            ranCompletion = true
        })
        #expect(ranAnimations)
        #expect(ranCompletion)
        #expect(observedDuration == 0)
        #expect(!observedImplicit)
    }

    @Test func reduceMotionAppliesAllFiveTransitionsImmediatelyWithoutActivatingWindow() async throws {
        _ = NSApplication.shared
        try await withTempEnv { settingsHome, fleetHome, defaults in
            let prefs = DisplayPreferences(defaults)
            let settings = SettingsController(
                language: "zh",
                preferences: prefs,
                settingsHome: settingsHome.path,
                motion: .fixed(reduceMotion: true)
            )
            let window = settings.window
            let content = try #require(window.contentView)
            #expect(!window.isVisible)

            // 1. 所有可折叠卡片默认展开，折叠/展开在减少动态效果下同步到位
            let collapsibleCards = settings.cardsById.values.filter(\.collapsible)
            #expect(!collapsibleCards.isEmpty)
            for card in collapsibleCards {
                #expect(card.isExpanded, "Collapsible card \(card.sectionId) must default to expanded")
            }
            let pathsCard = try #require(settings.sectionCard(id: "general.paths"))
            pathsCard.setExpanded(false, animated: true)
            #expect(!pathsCard.isExpanded)
            pathsCard.setExpanded(true, animated: true)
            #expect(pathsCard.isExpanded)

            // 2. 分组切换同步到位
            settings.selectCategory(.notifications, animated: true)
            let notifPage = try #require(settings.pageViews[.notifications])
            let generalPage = try #require(settings.pageViews[.general])
            #expect(settings.selectedCategory == .notifications)
            #expect(!notifPage.isHidden && notifPage.alphaValue == 1)
            #expect(generalPage.isHidden && generalPage.alphaValue == 0)

            // 3. 额度告警行内校验错误出现与消失同步到位
            let shortField: SettingsValidatedTextField = try findById(content, "quotaAlert.short")
            let shortBanner: SettingsInlineErrorBanner = try findById(content, "quotaAlert.short.errorBanner")
            shortField.stringValue = "80,abc"
            _ = shortField.sendAction(shortField.action, to: shortField.target)
            #expect(shortField.isInvalid)
            #expect(!shortBanner.isHidden && shortBanner.alphaValue == 1 && !shortBanner.messageLabel.isHidden)

            shortField.stringValue = "80,90,95"
            _ = shortField.sendAction(shortField.action, to: shortField.target)
            #expect(!shortField.isInvalid)
            #expect(shortBanner.isHidden && shortBanner.alphaValue == 0 && shortBanner.messageLabel.isHidden)

            // 4. 底部保存成功/失败提示同步到位，且不延迟保存
            var savedLang: String?
            settings.onSaved = { savedLang = $0 }
            settings.homeField.stringValue = fleetHome.path
            settings.save()
            #expect(savedLang == "zh")
            #expect(SettingsStore.load(homeDirectory: settingsHome.path).fleetHome == fleetHome.path)
            #expect(settings.statusBanner.kind == .success)
            #expect(!settings.statusBanner.isHidden && settings.statusBanner.alphaValue == 1)

            let blocker = settingsHome.appendingPathComponent("file-not-dir")
            try Data("x".utf8).write(to: blocker)
            settings.homeField.stringValue = blocker.appendingPathComponent("child").path
            settings.save()
            #expect(settings.statusBanner.kind == .error)
            #expect(!settings.statusBanner.isHidden && settings.statusBanner.alphaValue == 1)

            settings.statusBanner.update(kind: .hidden, message: "", motion: settings.motion, animated: true)
            #expect(settings.statusBanner.kind == .hidden)
            #expect(settings.statusBanner.isHidden && settings.statusBanner.alphaValue == 0)

            // 5. 宽窄窗口模式切换同步到位
            #expect(!settings.isNarrowMode)
            window.setContentSize(NSSize(width: 420, height: 520))
            settings.syncResponsiveLayout(animated: true)
            #expect(settings.isNarrowMode)
            window.setContentSize(SettingsController.defaultWindowSize)
            settings.syncResponsiveLayout(animated: true)
            #expect(!settings.isNarrowMode)

            #expect(!window.isVisible)
            withExtendedLifetime(settings) {}
        }
    }

    @Test func normalMotionSavesSynchronouslyAndSettlesTransitionsCleanly() async throws {
        _ = NSApplication.shared
        try await withTempEnv { settingsHome, fleetHome, defaults in
            let prefs = DisplayPreferences(defaults)
            let settings = SettingsController(
                language: "zh",
                preferences: prefs,
                settingsHome: settingsHome.path,
                motion: .fixed(reduceMotion: false)
            )
            let window = settings.window
            let content = try #require(window.contentView)
            #expect(!window.isVisible)

            // 保存动作必须同步立即落盘，不被动画延迟
            var savedCallbackFired = false
            settings.onSaved = { _ in savedCallbackFired = true }
            settings.homeField.stringValue = fleetHome.path
            settings.save()
            #expect(savedCallbackFired)
            #expect(SettingsStore.load(homeDirectory: settingsHome.path).fleetHome == fleetHome.path)
            #expect(settings.statusBanner.kind == .success)
            #expect(!settings.statusBanner.isHidden)

            // 触发分组切换、卡片折叠与行内错误出现/清除动画
            settings.selectCategory(.notifications, animated: true)
            let infoCard = try #require(settings.sectionCard(id: "notifications.info"))
            infoCard.setExpanded(false, animated: true)
            #expect(!infoCard.isExpanded)

            let shortField: SettingsValidatedTextField = try findById(content, "quotaAlert.short")
            let shortBanner: SettingsInlineErrorBanner = try findById(content, "quotaAlert.short.errorBanner")
            shortField.stringValue = "99,50"
            _ = shortField.sendAction(shortField.action, to: shortField.target)
            #expect(shortField.isInvalid && !shortBanner.isHidden)

            let notifPage = try #require(settings.pageViews[.notifications])
            try await waitUntil {
                !notifPage.isHidden
                    && notifPage.alphaValue == 1
                    && shortBanner.alphaValue == 1
                    && settings.statusBanner.alphaValue == 1
            }
            #expect(!notifPage.isHidden && notifPage.alphaValue == 1)
            #expect(shortBanner.alphaValue == 1)
            #expect(settings.statusBanner.alphaValue == 1)

            // 清除错误与展开卡片后，等待过渡完成验证最终态干净
            shortField.stringValue = "80,90,95"
            _ = shortField.sendAction(shortField.action, to: shortField.target)
            infoCard.setExpanded(true, animated: true)
            settings.statusBanner.update(kind: .hidden, message: "", motion: settings.motion, animated: true)

            try await waitUntil {
                shortBanner.isHidden && settings.statusBanner.isHidden
            }
            #expect(!shortField.isInvalid)
            #expect(shortBanner.isHidden)
            #expect(infoCard.isExpanded)
            #expect(settings.statusBanner.isHidden)
            #expect(!window.isVisible)
            withExtendedLifetime(settings) {}
        }
    }
}
