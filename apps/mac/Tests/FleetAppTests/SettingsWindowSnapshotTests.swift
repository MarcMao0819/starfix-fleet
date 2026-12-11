import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

/// SETTINGS-: 离屏渲染「Starfix 设置」窗口的布局巡检与截图工具。
/// 平时跑全套测试只做离屏布局断言、不写磁盘；仅当环境变量 `STARFIX_SETTINGS_SHOTS=<目录>` 非空时输出改后 PNG 及动画前后帧。
@Suite(.serialized) @MainActor
struct SettingsWindowSnapshotTests {
    private static let shotsEnvKey = "STARFIX_SETTINGS_SHOTS"

    private static let longTmuxPath =
        "/opt/homebrew/Cellar/tmux/3.5a/libexec/custom-toolchain/very-long-binary-wrapper-path/bin/tmux"
    private static let longTokensURL =
        "https://internal-telemetry.example.invalid/api/v2/workspaces/fleet-alpha/metrics/token-usage-stream?window=60s"
    private static let longQuotaCommand =
        "/usr/local/bin/python3 /opt/starfix-fleet-tools/workspace/scripts/fetch_subscription_quota_summary.py --format json"

    private struct Fixture {
        let root: URL
        let settingsHome: URL
        let longFleetHome: URL
        let blockerFile: URL
        let domain: String
        let defaults: UserDefaults

        func cleanup() {
            defaults.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: root)
        }
    }

    private func makeFixture() throws -> Fixture {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("settings-ui-shots-\(UUID().uuidString)", isDirectory: true)
        let settingsHome = root.appendingPathComponent("home", isDirectory: true)
        let longFleetHome = root
            .appendingPathComponent("very-long-workspace-root", isDirectory: true)
            .appendingPathComponent("organization-division", isDirectory: true)
            .appendingPathComponent("starfix-fleet-data", isDirectory: true)
            .appendingPathComponent("production-archive", isDirectory: true)
            .appendingPathComponent("fleet-home-directory", isDirectory: true)
        let blockerFile = root.appendingPathComponent("not-a-directory")
        try FileManager.default.createDirectory(at: settingsHome, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: longFleetHome, withIntermediateDirectories: true)
        try Data("blocker".utf8).write(to: blockerFile)

        let saved = SavedSettings(
            fleetHome: longFleetHome.path,
            tmuxPath: Self.longTmuxPath,
            language: "zh"
        )
        try SettingsStore.save(saved, homeDirectory: settingsHome.path)
        try FleetFileConfig.save(
            tokensURL: Self.longTokensURL,
            quotaCommand: Self.longQuotaCommand,
            home: longFleetHome.path
        )

        let domain = "settings-ui-shots-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        return Fixture(
            root: root,
            settingsHome: settingsHome,
            longFleetHome: longFleetHome,
            blockerFile: blockerFile,
            domain: domain,
            defaults: defaults
        )
    }

    private func allViews(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(allViews)
    }

    private func layout(_ window: NSWindow, appearance: NSAppearance.Name) throws {
        window.appearance = NSAppearance(named: appearance)
        let content = try #require(window.contentView)
        content.needsLayout = true
        content.layoutSubtreeIfNeeded()
        if let scroll = allViews(content).compactMap({ $0 as? NSScrollView }).first,
           let document = scroll.documentView {
            document.needsLayout = true
            document.layoutSubtreeIfNeeded()
        }
        content.layoutSubtreeIfNeeded()
    }

    private func scrollToView(_ target: NSView, in content: NSView) {
        guard let scroll = allViews(content).compactMap({ $0 as? NSScrollView }).first,
              let document = scroll.documentView else { return }
        content.layoutSubtreeIfNeeded()
        document.layoutSubtreeIfNeeded()
        let frameInDoc = target.convert(target.bounds, to: document)
        let maxY = max(0, document.bounds.height - scroll.contentView.bounds.height)
        let targetY = min(maxY, max(0, frameInDoc.minY - 14))
        scroll.contentView.scroll(to: NSPoint(x: 0, y: targetY))
        scroll.reflectScrolledClipView(scroll.contentView)
        content.layoutSubtreeIfNeeded()
    }

    private func scrollToTop(in content: NSView) {
        guard let scroll = allViews(content).compactMap({ $0 as? NSScrollView }).first else { return }
        scroll.contentView.scroll(to: .zero)
        scroll.reflectScrolledClipView(scroll.contentView)
        content.layoutSubtreeIfNeeded()
    }

    private func renderOffscreen(_ window: NSWindow, appearance name: NSAppearance.Name) throws -> Data {
        #expect(!window.isVisible, "Settings snapshot must stay offscreen")
        let appearance = try #require(NSAppearance(named: name))
        try layout(window, appearance: name)
        let content = try #require(window.contentView)
        let bounds = content.bounds
        #expect(bounds.width > 0 && bounds.height > 0)

        let contentRep = try #require(content.bitmapImageRepForCachingDisplay(in: bounds))
        appearance.performAsCurrentDrawingAppearance {
            content.cacheDisplay(in: bounds, to: contentRep)
        }

        let composite = try #require(NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: contentRep.pixelsWide,
            pixelsHigh: contentRep.pixelsHigh,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ))
        composite.size = bounds.size
        NSGraphicsContext.saveGraphicsState()
        if let ctx = NSGraphicsContext(bitmapImageRep: composite) {
            NSGraphicsContext.current = ctx
            var bgColor: NSColor = name == .darkAqua
                ? NSColor(srgbRed: 0.145, green: 0.145, blue: 0.145, alpha: 1)
                : NSColor(srgbRed: 0.925, green: 0.925, blue: 0.925, alpha: 1)
            appearance.performAsCurrentDrawingAppearance {
                if let resolved = NSColor.windowBackgroundColor.usingColorSpace(.sRGB) {
                    bgColor = resolved
                }
            }
            bgColor.setFill()
            bounds.fill()
            contentRep.draw(
                in: bounds,
                from: .zero,
                operation: .sourceOver,
                fraction: 1.0,
                respectFlipped: false,
                hints: nil
            )
        }
        NSGraphicsContext.restoreGraphicsState()

        return try #require(composite.representation(using: .png, properties: [:]))
    }

    private func assertLayoutIntegrity(_ window: NSWindow, context label: String) throws {
        #expect(!window.isVisible, "[\(label)] window must never orderFront during layout checks")
        let content = try #require(window.contentView)
        let contentBounds = content.bounds
        let views = allViews(content)
        let scroll = try #require(views.compactMap { $0 as? NSScrollView }.first)
        let document = try #require(scroll.documentView)
        #expect(document.bounds.width <= scroll.contentView.bounds.width + 1, "[\(label)] document wider than clip view")

        // 1. 滚动区外的控件不能越界
        for view in views where !view.isDescendant(of: scroll) && !view.isHiddenOrHasHiddenAncestor {
            guard view is NSControl else { continue }
            let rect = view.convert(view.bounds, to: content)
            #expect(rect.minX >= -1, "[\(label)] control \(type(of: view)) clipped on left: \(rect)")
            #expect(rect.maxX <= contentBounds.width + 1, "[\(label)] control \(type(of: view)) overflows right: \(rect.maxX) > \(contentBounds.width)")
            #expect(rect.minY >= -1 && rect.maxY <= contentBounds.height + 1, "[\(label)] control vertical overflow: \(rect)")
        }

        // 2. 滚动区内所有可见控件不能超出 document 范围
        for view in allViews(document) where !view.isHiddenOrHasHiddenAncestor {
            guard view is NSControl else { continue }
            let rect = view.convert(view.bounds, to: document)
            #expect(rect.width > 0 && rect.height > 0, "[\(label)] zero-sized control \(type(of: view))")
            #expect(rect.minX >= -1, "[\(label)] doc control left overflow: \(rect)")
            #expect(rect.maxX <= document.bounds.width + 1, "[\(label)] doc control right overflow: \(rect.maxX) > \(document.bounds.width)")
            #expect(rect.minY >= -1 && rect.maxY <= document.bounds.height + 1, "[\(label)] doc control vertical overflow: \(rect)")
        }

        // 3. 水平 NSStackView 内相邻可见子视图互不重叠
        for stack in views.compactMap({ $0 as? NSStackView })
            where stack.orientation == .horizontal && !stack.isHiddenOrHasHiddenAncestor {
            let visible = stack.arrangedSubviews.filter { !$0.isHidden }
            for (lhs, rhs) in zip(visible, visible.dropFirst()) {
                let a = lhs.convert(lhs.bounds, to: stack)
                let b = rhs.convert(rhs.bounds, to: stack)
                #expect(a.maxX <= b.minX + 1, "[\(label)] horizontal overlap in stack: \(a) vs \(b)")
            }
        }

        // 4. 所有可见按钮宽度足够，标题不被裁切
        for button in views.compactMap({ $0 as? NSButton }) where !button.isHiddenOrHasHiddenAncestor {
            let needed = ceil(button.intrinsicContentSize.width)
            let hostWidth = button.isDescendant(of: document) ? document.bounds.width : contentBounds.width
            if needed > 0 && needed <= hostWidth - 36 {
                #expect(
                    button.bounds.width + 1 >= needed,
                    "[\(label)] button '\(button.title)' clipped: width \(button.bounds.width) < intrinsic \(needed)"
                )
            }
        }

        // 5. 侧栏分组项与表单字段标题不被横裁；多行说明文本不被竖向裁切
        for nav in views.compactMap({ $0 as? SettingsSidebarItemView }) where !nav.isHiddenOrHasHiddenAncestor {
            if let titleField = nav.subviews.compactMap({ $0 as? NSTextField }).first {
                let needed = ceil(titleField.intrinsicContentSize.width)
                #expect(
                    titleField.bounds.width + 1 >= needed,
                    "[\(label)] sidebar item '\(nav.title)' truncated: width \(titleField.bounds.width) < \(needed)"
                )
            }
        }
        for field in views.compactMap({ $0 as? NSTextField })
            where !field.isEditable && !field.isHiddenOrHasHiddenAncestor && !field.stringValue.isEmpty {
            if field is SettingsWrappingLabel, let cell = field.cell, field.bounds.width > 20 {
                let needed = cell.cellSize(forBounds: NSRect(x: 0, y: 0, width: field.bounds.width, height: .greatestFiniteMagnitude))
                #expect(
                    field.bounds.height + 2 >= ceil(needed.height),
                    "[\(label)] wrapping label clipped vertically '\(field.stringValue.prefix(24))': height \(field.bounds.height) < \(needed.height)"
                )
            } else if field.maximumNumberOfLines == 1,
                      field.lineBreakMode != .byTruncatingMiddle,
                      field.lineBreakMode != .byTruncatingTail,
                      field.contentCompressionResistancePriority(for: .horizontal) == .required {
                let needed = ceil(field.intrinsicContentSize.width)
                #expect(
                    field.bounds.width + 1 >= needed,
                    "[\(label)] label '\(field.stringValue)' clipped horizontally: width \(field.bounds.width) < \(needed)"
                )
            }
        }
    }

    private func commit(_ field: NSTextField, _ text: String) {
        field.stringValue = text
        _ = field.sendAction(field.action, to: field.target)
    }

    private func findById<T: NSView>(_ root: NSView, _ id: String, as type: T.Type = T.self) throws -> T {
        try #require(allViews(root).compactMap { $0 as? T }.first { $0.identifier?.rawValue == id })
    }

    private func findButton(_ root: NSView, title: String) throws -> NSButton {
        try #require(allViews(root).compactMap { $0 as? NSButton }.first { $0.title == title })
    }

    @Test("设置窗离屏布局巡检（含环境变量触发的改后多分组截图与动画前后帧）")
    func offscreenLayoutAuditAndOptionalSnapshots() throws {
        _ = NSApplication.shared
        let shotsDir = ProcessInfo.processInfo.environment[Self.shotsEnvKey]
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0, isDirectory: true) }
        let motionDir = shotsDir?.appendingPathComponent("motion", isDirectory: true)
        if let shotsDir {
            try FileManager.default.createDirectory(at: shotsDir, withIntermediateDirectories: true)
        }
        if let motionDir {
            try FileManager.default.createDirectory(at: motionDir, withIntermediateDirectories: true)
        }

        let themes: [(String, NSAppearance.Name)] = [("light", .aqua), ("dark", .darkAqua)]
        let languages = ["zh", "en"]

        for lang in languages {
            for (themeName, appearance) in themes {
                let fixture = try makeFixture()
                defer { fixture.cleanup() }

                let prefs = DisplayPreferences(fixture.defaults)
                let settings = SettingsController(
                    language: lang,
                    preferences: prefs,
                    settingsHome: fixture.settingsHome.path,
                    motion: .fixed(reduceMotion: true)
                )
                let window = settings.window
                let content = try #require(window.contentView)
                let defaultSize = window.contentLayoutRect.size
                let suffix = "\(lang)-\(themeName)"

                // 验证 7 个侧栏分组导航均存在且默认宽窗模式可见
                #expect(!settings.isNarrowMode)
                for category in SettingsCategory.allCases {
                    let navItem: SettingsSidebarItemView = try findById(content, "settings.nav." + category.rawValue)
                    #expect(!navItem.isHiddenOrHasHiddenAncestor)
                }

                // 验证 4 个长路径输入框：单行中间截断 + toolTip 保留完整值
                let expectedPaths: [(SettingsPathTextField, String, String?)] = [
                    (settings.homeField, fixture.longFleetHome.path, nil),
                    (settings.tmuxField, Self.longTmuxPath, nil),
                    (settings.tokensField, Self.longTokensURL, "FLEET_TOKENS_URL"),
                    (settings.quotaField, Self.longQuotaCommand, "FLEET_QUOTA_CMD"),
                ]
                for (field, expected, envOverride) in expectedPaths {
                    #expect(field.usesSingleLineMode)
                    #expect(field.lineBreakMode == .byTruncatingMiddle)
                    if envOverride == nil || ProcessInfo.processInfo.environment[envOverride!] == nil {
                        #expect(field.stringValue == expected)
                        #expect(field.toolTip == expected)
                    }
                }

                func capture(_ name: String, to dir: URL? = shotsDir) throws {
                    guard dir != nil || name == "01-general-paths" else { return }
                    let png = try renderOffscreen(window, appearance: appearance)
                    #expect(png.count > 1000)
                    if let dir {
                        try png.write(to: dir.appendingPathComponent("\(name)-\(suffix).png"))
                    }
                }

                // 01: 通用与路径（含 4 项超长路径中间截断）
                settings.selectCategory(.general, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "01-general-\(suffix)")
                try capture("01-general-paths")

                // 动画前后帧 m01（分组切换）与 m02（可折叠卡片展开 -> 收起）
                if motionDir != nil {
                    try capture("m01-category-before", to: motionDir)
                    try capture("m02-collapse-before", to: motionDir)
                    let pathsCard = try #require(settings.sectionCard(id: "general.paths"))
                    pathsCard.setExpanded(false, animated: true)
                    try layout(window, appearance: appearance)
                    try assertLayoutIntegrity(window, context: "m02-collapsed-\(suffix)")
                    try capture("m02-collapse-after", to: motionDir)
                    pathsCard.setExpanded(true, animated: true)
                    try layout(window, appearance: appearance)
                }

                // 02: 界面与布局
                settings.selectCategory(.appearance, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "02-appearance-\(suffix)")
                try capture("02-layout-windows")
                if motionDir != nil {
                    try capture("m01-category-after", to: motionDir)
                }

                // 03: 浮动输入框与附件
                settings.selectCategory(.composer, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "03-composer-\(suffix)")
                try capture("03-composer")

                // 04: 信息与提醒
                settings.selectCategory(.notifications, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "04-info-alerts-\(suffix)")
                try capture("04-info-alerts")

                // 05: 额度告警（双项逐项行内校验错误态 + 动画前后帧 m03）
                let quotaCard = try #require(settings.sectionCard(id: "notifications.quotaAlert"))
                scrollToView(quotaCard, in: content)
                try layout(window, appearance: appearance)
                if motionDir != nil {
                    try capture("m03-inline-error-before", to: motionDir)
                }
                let shortField: SettingsValidatedTextField = try findById(content, "quotaAlert.short")
                let weekField: SettingsValidatedTextField = try findById(content, "quotaAlert.week")
                commit(shortField, "80,abc")
                commit(weekField, "95,85")
                try layout(window, appearance: appearance)
                scrollToView(quotaCard, in: content)
                try assertLayoutIntegrity(window, context: "05-quota-error-\(suffix)")
                try capture("05-quota-alerts")
                if motionDir != nil {
                    try capture("m03-inline-error-after", to: motionDir)
                }
                commit(shortField, "80,90,95")
                commit(weekField, "85,95")
                try layout(window, appearance: appearance)

                // 06: 成员与交接
                settings.selectCategory(.members, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "06-members-\(suffix)")
                try capture("06-members")

                // 07: 接入与更新
                settings.selectCategory(.connections, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "07-sources-\(suffix)")
                try capture("07-sources")

                // 动画前后帧 m04（底栏保存提示胶囊出现前后）
                let saveButton = try findButton(content, title: L("保存", "Save", lang))
                if motionDir != nil {
                    settings.selectCategory(.general, animated: false)
                    scrollToTop(in: content)
                    try layout(window, appearance: appearance)
                    try capture("m04-status-banner-before", to: motionDir)
                }

                // 08: 鼠标操作 + 底部保存成功胶囊
                saveButton.performClick(nil)
                try layout(window, appearance: appearance)
                if motionDir != nil {
                    try capture("m04-status-banner-after", to: motionDir)
                }
                settings.selectCategory(.pointer, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "08-saved-\(suffix)")
                try capture("08-pointer-help-saved")

                // 动画前后帧 m05（宽窗双栏 -> 窄窗顶部紧凑切换）
                settings.selectCategory(.general, animated: false)
                settings.statusBanner.update(kind: .hidden, message: "", motion: settings.motion, animated: false)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                if motionDir != nil {
                    try capture("m05-responsive-before", to: motionDir)
                }

                // 09: 窄窗（最小宽度 390×480）+ 顶部紧凑切换 + 超长路径 + 底部保存失败胶囊
                let minSize = window.contentMinSize
                window.setContentSize(NSSize(width: minSize.width, height: max(minSize.height, 480)))
                settings.syncResponsiveLayout(animated: false)
                try layout(window, appearance: appearance)
                #expect(settings.isNarrowMode)
                let narrowPopup: NSPopUpButton = try findById(content, "settings.nav.narrowPopup")
                #expect(!narrowPopup.isHiddenOrHasHiddenAncestor)
                if motionDir != nil {
                    try capture("m05-responsive-after", to: motionDir)
                }

                settings.homeField.stringValue = fixture.blockerFile.appendingPathComponent("cannot-write").path
                saveButton.performClick(nil)
                scrollToTop(in: content)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "09-narrow-error-\(suffix)")
                try capture("09-narrow-save-error")

                // 同时验证极端最小尺寸 390×320 布局无越界
                window.setContentSize(minSize)
                settings.syncResponsiveLayout(animated: false)
                try layout(window, appearance: appearance)
                try assertLayoutIntegrity(window, context: "min-size-\(suffix)")

                // 恢复默认大小验证切回宽窗双栏且无残留异常
                window.setContentSize(defaultSize)
                settings.syncResponsiveLayout(animated: false)
                try layout(window, appearance: appearance)
                #expect(!settings.isNarrowMode)
                try assertLayoutIntegrity(window, context: "restore-default-\(suffix)")
                withExtendedLifetime(settings) {}
            }
        }
    }
}
