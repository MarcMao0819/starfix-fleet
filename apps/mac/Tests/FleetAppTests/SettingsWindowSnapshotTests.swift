import AppKit
import Darwin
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

extension SettingsWindowSnapshotTests {
    private func allowanceClient(_ fixture: Fixture) -> APIAllowanceClient {
        let repo = (0..<5).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        return APIAllowanceClient(home: fixture.settingsHome.path, fleet: fixture.longFleetHome,
                                  scripts: repo.appendingPathComponent("scripts"))
    }

    private func allowanceDates() -> (start: String, reset: String) {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "Asia/Singapore")
        formatter.dateFormat = "yyyy/MM/dd"
        return (formatter.string(from: Date().addingTimeInterval(-86400)),
                formatter.string(from: Date().addingTimeInterval(14 * 86400)))
    }

    @Test("本档已写入但刷新忙时只补读一次，不重放写入")
    func apiRefreshAfterWrite() async throws {
        let fixture = try makeFixture()
        defer { fixture.cleanup() }
        let scripts = fixture.root.appendingPathComponent("scripts")
        let usage = scripts.appendingPathComponent("usage")
        try FileManager.default.createDirectory(at: usage, withIntermediateDirectories: true)
        let helper = usage.appendingPathComponent("api_settings.py")
        try """
        import json, pathlib, sys
        action = sys.argv[1]
        sys.stdin.buffer.read()
        with pathlib.Path(__file__).with_name("actions").open("a") as stream:
            print(action, file=stream)
        print(json.dumps({"profiles": {}} if action == "status" else {"applied": True, "refresh_error": "busy"}))
        """.write(to: helper, atomically: true, encoding: .utf8)
        let client = APIAllowanceClient(home: fixture.settingsHome.path, fleet: fixture.longFleetHome, scripts: scripts)
        let service = APIAllowanceService(client: client)
        defer { service.shutdown() }
        let result = await service.request(.put, profile: "openai-api", payload: Data(String(UInt64.random(in: 1...UInt64.max)).utf8))
        try #require(result == nil)
        let ready = try await AppTestWait.until(timeout: .seconds(6)) { service.snapshot?.profiles != nil }
        try #require(ready)
        let log = try String(contentsOf: usage.appendingPathComponent("actions"), encoding: .utf8)
        #expect(log.split(separator: "\n") == ["put", "status"])
    }

    @Test("转发端口被占和配置无效分别提示，释放测试端口后恢复派单")
    func apiGatewayReadiness() async throws {
        let fixture = try makeFixture()
        defer { fixture.cleanup() }
        let listener = try ManifestServer(responses: [])
        defer { listener.stop() }
        let config = fixture.settingsHome.appendingPathComponent(".config/starfix")
        try FileManager.default.createDirectory(at: config, withIntermediateDirectories: true)
        let helper = fixture.root.appendingPathComponent("fleet-kick.py")
        try Data().write(to: helper)
        let data: [String: Any] = ["secretary": "role", "fleet_kick": helper.path, "port": listener.port]
        try JSONSerialization.data(withJSONObject: data).write(to: config.appendingPathComponent("api-allowance.json"))
        let service = APIAllowanceService(client: allowanceClient(fixture))
        defer { service.shutdown() }
        let settings = SettingsController(language: "zh", preferences: DisplayPreferences(fixture.defaults),
                                          settingsHome: fixture.settingsHome.path, motion: .fixed(reduceMotion: true))
        settings.selectCategory(.apiAllowance, animated: false)
        settings.apiPage.connect(service)
        let profile = "openai-api"
        let key = Data(String(UInt64.random(in: 1...UInt64.max)).utf8)
        let stored = await service.request(.put, profile: profile, payload: key)
        try #require(stored == nil)
        let dates = allowanceDates()
        let fields = ["start": dates.start.replacingOccurrences(of: "/", with: "-"),
                      "reset": dates.reset.replacingOccurrences(of: "/", with: "-"), "limit_usd": "200"]
        let result = await service.request(.enable, profile: profile, payload: try JSONEncoder().encode(fields))
        try #require(result == nil)
        let occupied = try await AppTestWait.until { service.gateway == .portBusy }
        try #require(occupied)
        #expect(settings.apiPage.gateway.stringValue == "端口被别的程序占了")
        #expect(service.snapshot?.profiles?[profile]?.stopped == true)
        #expect(listener.requests().isEmpty)
        listener.stop()
        let recovered = try await AppTestWait.until { service.gateway == .running }
        try #require(recovered)
        #expect(service.snapshot?.profiles?[profile]?.stopped == false)
        let original = try #require(service.process)
        do {
            let fd = open(config.path, O_RDONLY | O_DIRECTORY)
            try #require(fd >= 0)
            defer { close(fd) }
            try #require(flock(fd, LOCK_EX | LOCK_NB) == 0)
            let refresh = await service.request(.status)
            #expect(refresh == "busy")
            #expect(service.process === original && original.isRunning)
            #expect(service.gateway == .running)
            #expect(service.snapshot?.profiles?[profile]?.limit_usd == "200")
            #expect(settings.apiPage.gateway.stringValue.contains("稍后重查"))
            let file = config.appendingPathComponent("api-allowance.json")
            var options = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
            var seat = try #require(options[profile] as? [String: Any])
            seat["limit_usd"] = "210"
            options[profile] = seat
            try JSONSerialization.data(withJSONObject: options).write(to: file, options: .atomic)
        }
        let reread = try await AppTestWait.until(timeout: .seconds(6)) {
            service.snapshot?.profiles?[profile]?.limit_usd == "210"
        }
        try #require(reread)
        #expect(service.process === original && original.isRunning)
        #expect(!settings.apiPage.gateway.stringValue.contains("稍后重查"))
        try FileManager.default.setAttributes([.posixPermissions: 0o400],
                                               ofItemAtPath: config.appendingPathComponent(profile + ".key").path)
        let child = try #require(service.process)
        child.terminate()
        let invalid = try await AppTestWait.until { service.gateway == .invalidConfiguration }
        try #require(invalid)
        #expect(settings.apiPage.gateway.stringValue == "配置无效")
        #expect(service.snapshot?.profiles?[profile]?.stopped == true)
        let cleared = await service.request(.clear, profile: profile)
        try #require(cleared == nil)
        #expect(service.gateway == .off)
    }

    @Test("API 额度原生窗口、私有管道、账本、转发重拉和离屏截图")
    func apiAllowanceLifecycle() async throws {
        let fixture = try makeFixture()
        defer { fixture.cleanup() }
        let config = fixture.settingsHome.appendingPathComponent(".config/starfix")
        try FileManager.default.createDirectory(at: config, withIntermediateDirectories: true)
        let helper = fixture.root.appendingPathComponent("fleet-kick.py")
        try Data().write(to: helper)
        let draft: [String: Any] = [
            "secretary": "role", "fleet_kick": helper.path,
            "gemini-api": ["limit_usd": "180", "opening_usd": "31.50", "start": "", "reset": "", "valid_until": ""],
            "openai-api": ["limit_usd": "100", "opening_usd": "0"]
        ]
        let file = config.appendingPathComponent("api-allowance.json")
        try JSONSerialization.data(withJSONObject: draft).write(to: file)
        let service = APIAllowanceService(client: allowanceClient(fixture))
        defer { service.shutdown() }
        let settings = SettingsController(language: "zh", preferences: DisplayPreferences(fixture.defaults),
                                          settingsHome: fixture.settingsHome.path, motion: .fixed(reduceMotion: true))
        let window = settings.window
        let content = try #require(window.contentView)
        settings.selectCategory(.apiAllowance, animated: false)
        settings.apiPage.connect(service)
        let loadError = await service.request(.status)
        try #require(loadError == nil)
        let rows = settings.apiPage.rows
        #expect(rows.map(\.id) == ["gemini-api", "openai-api", "claude-api-1", "claude-api-2"])
        let row = try #require(rows.first)
        #expect(row.limit.stringValue == "180")
        #expect(row.opening.stringValue == "31.50")
        #expect(row.start.stringValue.isEmpty)
        #expect(service.gateway == .off)
        _ = try findButton(content, title: "登录 Ultra")
        let value = String(UInt64.random(in: 1...UInt64.max))
        row.secret.stringValue = value
        row.storeKey()
        #expect(row.secret.stringValue.isEmpty)
        let stored = try await AppTestWait.until { service.snapshot?.profiles?[row.id]?.key == "ready" }
        try #require(stored)
        let fileBytes = try Data(contentsOf: file)
        #expect(fileBytes.range(of: Data(value.utf8)) == nil)
        let dates = allowanceDates()
        row.start.stringValue = dates.start
        row.reset.stringValue = dates.reset
        row.enablePeriod()
        #expect(rows.allSatisfy { row.takeover.stringValue.contains($0.name) })
        #expect(row.takeover.stringValue.contains("手动管理"))
        #expect(service.gateway == .off)
        try capture("04-接管前四档状态", NSSize(width: 820, height: 960), .aqua)
        row.cancelTakeover()
        #expect(service.snapshot?.profiles?[row.id]?.manual == true)
        row.enablePeriod()
        row.confirmTakeover()
        let started = try await AppTestWait.until { service.gateway == .running }
        try #require(started)
        #expect(service.snapshot?.profiles?[row.id]?.manual == false)
        #expect(service.snapshot?.profiles?[rows[1].id]?.manual == true)
        #expect(service.snapshot?.profiles?[row.id]?.remaining == "148.50")
        #expect(service.snapshot?.profiles?[row.id]?.stopped == false)
        #expect(row.valid.stringValue == row.reset.stringValue)
        #expect(!row.opening.isEnabled && !row.reset.isEnabled && !row.start.isEnabled)
        let first = try #require(service.process)
        #expect(first.standardError as? FileHandle === FileHandle.nullDevice)
        #expect(first.arguments?.contains(value) == false)
        #expect(first.environment?.values.contains(value) == false)
        first.terminate()
        let restarted = try await AppTestWait.until {
            service.gateway == .running && service.process !== first && service.process?.isRunning == true
        }
        try #require(restarted)

        func capture(_ name: String, _ size: NSSize, _ theme: NSAppearance.Name) throws {
            window.setContentSize(size)
            settings.syncResponsiveLayout(animated: false)
            try layout(window, appearance: theme)
            scrollToTop(in: content)
            let png = try renderOffscreen(window, appearance: theme)
            try assertLayoutIntegrity(window, context: name)
            if let path = ProcessInfo.processInfo.environment["STARFIX_API_SETTINGS_SHOTS"], !path.isEmpty {
                try png.write(to: URL(fileURLWithPath: path).appendingPathComponent(name + ".png"))
            }
        }
        try capture("01-额度与转发", NSSize(width: 820, height: 780), .aqua)
        let draftRow = rows[1]
        draftRow.onToggle?()
        draftRow.secret.stringValue = value
        try capture("02-录入钥匙", NSSize(width: 760, height: 760), .darkAqua)
        settings.selectCategory(.general, animated: false)
        #expect(draftRow.secret.stringValue.isEmpty)
        row.onToggle?()
        settings.selectCategory(.apiAllowance, animated: false)
        try capture("03-窄窗", NSSize(width: 390, height: 810), .aqua)
        settings.updateLanguage("en")
        try layout(window, appearance: .aqua)
        try assertLayoutIntegrity(window, context: "英文窄窗")
        let second = try #require(service.process)
        await Task.yield()
        let ready = try await AppTestWait.until { !service.busy }
        try #require(ready)
        row.disablePeriod()
        let stopped = try await AppTestWait.until { service.gateway == .off && !second.isRunning }
        try #require(stopped)
        #expect(row.opening.isEnabled && row.reset.isEnabled && row.start.isEnabled)
        #expect(service.snapshot?.profiles?[row.id]?.stopped == true)
        #expect(service.snapshot?.profiles?[row.id]?.remaining == "148.50")
        settings.updateLanguage("zh")
        for (amount, message) in [("25.50", "超额 6.00 美元"), ("31.50", "剩余 $0.00")] {
            let payload = try JSONSerialization.data(withJSONObject: ["limit_usd": amount])
            let result = await service.request(.save, profile: row.id, payload: payload)
            try #require(result == nil)
            #expect(row.balance.stringValue.contains(message))
            #expect(service.snapshot?.profiles?[row.id]?.stopped == true)
            if amount == "25.50" {
                try capture("05-超额停派", NSSize(width: 820, height: 780), .aqua)
            }
        }
        let journal = fixture.longFleetHome.appendingPathComponent("api-ledger/\(row.id).jsonl")
        let copy = try Data(contentsOf: journal)
        try FileManager.default.removeItem(at: journal)
        let refreshed = await service.request(.status)
        try #require(refreshed == nil)
        #expect(row.balance.stringValue.contains("找回本期账本并核账"))
        #expect(service.snapshot?.profiles?[row.id]?.recovery == true)
        try capture("06-找回账本", NSSize(width: 820, height: 780), .aqua)
        try copy.write(to: journal)
        let cleared = await service.request(.clear, profile: row.id)
        #expect(cleared == nil)
        #expect(!FileManager.default.fileExists(atPath: config.appendingPathComponent(row.id + ".key").path))
    }
}
