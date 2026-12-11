import AppKit
import FleetCore
import Testing
@testable import FleetApp

/// Covers the quota alert settings and the four `fleet.feature.quotaAlert.*` keys.
@Suite(.serialized) @MainActor
struct QuotaAlertSettingsTests {
    private static let keys = [
        QuotaAlertSettings.enabledKey, QuotaAlertSettings.Span.short.key,
        QuotaAlertSettings.Span.week.key, QuotaAlertSettings.pushKey,
    ]

    private func views(_ root: NSView) -> [NSView] {
        [root] + root.subviews.flatMap(views)
    }

    // Controls keep weak targets: callers hold the controller until their last click.
    private func page(_ defaults: UserDefaults, _ lang: String = "zh") throws -> (SettingsController, [NSView]) {
        let path = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString).path
        let settings = SettingsController(language: lang, preferences: DisplayPreferences(defaults), settingsHome: path)
        return (settings, views(try #require(settings.window.contentView)))
    }

    private func find<T: NSView>(_ all: [NSView], _ id: String, as type: T.Type = T.self) throws -> T {
        try #require(all.compactMap { $0 as? T }.first { $0.identifier?.rawValue == id })
    }

    private func withDefaults(_ body: (UserDefaults) throws -> Void) throws {
        let domain = "quota-alert-settings-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        try body(defaults)
    }

    private func commit(_ field: NSTextField, _ text: String) {
        field.stringValue = text
        _ = field.sendAction(field.action, to: field.target)
    }

    @Test func keysMatchTheBoardContract() {
        #expect(Self.keys == [
            "fleet.feature.quotaAlert.enabled", "fleet.feature.quotaAlert.short",
            "fleet.feature.quotaAlert.week", "fleet.feature.quotaAlert.push",
        ])
        #expect(QuotaAlertSettings.Span.short.defaultLevels == "80,90,95")
        #expect(QuotaAlertSettings.Span.week.defaultLevels == "85,95")
    }

    @Test func missingKeysReadAsDefaultsAndOpeningThePageWritesNothing() throws {
        try withDefaults { defaults in
            #expect(QuotaAlertSettings.enabled(in: defaults))
            #expect(QuotaAlertSettings.levels(.short, in: defaults) == "80,90,95")
            #expect(QuotaAlertSettings.levels(.week, in: defaults) == "85,95")
            #expect(QuotaAlertSettings.push(in: defaults) == .auto)
            let (settings, all) = try page(defaults)
            let toggle: NSButton = try find(all, "quotaAlert.enabled")
            let short: SettingsValidatedTextField = try find(all, "quotaAlert.short")
            let week: SettingsValidatedTextField = try find(all, "quotaAlert.week")
            let push: NSPopUpButton = try find(all, "quotaAlert.push")
            let shortError: NSTextField = try find(all, "quotaAlert.short.error")
            let weekError: NSTextField = try find(all, "quotaAlert.week.error")
            let shortBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.short.errorBanner")
            let weekBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.week.errorBanner")
            #expect(toggle.title == "开启额度告警")
            #expect(toggle.state == .on)
            #expect(short.stringValue == "80,90,95")
            #expect(week.stringValue == "85,95")
            #expect(push.itemTitles == ["自动", "关"])
            #expect(push.titleOfSelectedItem == "自动")
            #expect(shortError.isHidden && shortBanner.isHidden && !short.isInvalid)
            #expect(weekError.isHidden && weekBanner.isHidden && !week.isInvalid)
            // Leaving a field without changing it is not a change either.
            commit(short, "80,90,95")
            commit(week, " 85 , 95 ")
            for key in Self.keys { #expect(defaults.object(forKey: key) == nil, "\(key) was written") }
            withExtendedLifetime(settings) {}
        }
    }

    @Test func validValuesAreSavedInCanonicalForm() throws {
        try withDefaults { defaults in
            try #expect(QuotaAlertSettings.setLevels(" 70, 90 ,99 ", for: .short, in: defaults) == "70,90,99")
            #expect(defaults.string(forKey: "fleet.feature.quotaAlert.short") == "70,90,99")
            try #expect(QuotaAlertSettings.setLevels("60，80", for: .week, in: defaults) == "60,80")
            #expect(QuotaAlertSettings.levels(.week, in: defaults) == "60,80")
            try #expect(QuotaAlertSettings.setLevels("1", for: .week, in: defaults) == "1")
            try #expect(QuotaAlertSettings.setLevels("100", for: .week, in: defaults) == "100")

            let (settings, all) = try page(defaults)
            let short: SettingsValidatedTextField = try find(all, "quotaAlert.short")
            let shortError: NSTextField = try find(all, "quotaAlert.short.error")
            let weekError: NSTextField = try find(all, "quotaAlert.week.error")
            #expect(short.stringValue == "70,90,99")
            commit(short, "75, 85, 95")
            #expect(defaults.string(forKey: QuotaAlertSettings.Span.short.key) == "75,85,95")
            #expect(short.stringValue == "75,85,95")
            #expect(shortError.isHidden && weekError.isHidden && !short.isInvalid)

            let toggle: NSButton = try find(all, "quotaAlert.enabled")
            toggle.performClick(nil)
            #expect(defaults.object(forKey: QuotaAlertSettings.enabledKey) as? Bool == false)
            #expect(!QuotaAlertSettings.enabled(in: defaults))
            toggle.performClick(nil)
            #expect(QuotaAlertSettings.enabled(in: defaults))

            let push: NSPopUpButton = try find(all, "quotaAlert.push")
            push.selectItem(at: 1)
            _ = push.sendAction(push.action, to: push.target)
            #expect(defaults.string(forKey: QuotaAlertSettings.pushKey) == "off")
            #expect(push.titleOfSelectedItem == "关")
            withExtendedLifetime(settings) {}
        }
    }

    @Test func unreadableStoredValuesFallBackToTheDefaults() throws {
        try withDefaults { defaults in
            defaults.set("abc", forKey: QuotaAlertSettings.Span.short.key)
            defaults.set(42, forKey: QuotaAlertSettings.Span.week.key)
            defaults.set("loud", forKey: QuotaAlertSettings.pushKey)
            defaults.set("yes", forKey: QuotaAlertSettings.enabledKey)
            #expect(QuotaAlertSettings.levels(.short, in: defaults) == "80,90,95")
            #expect(QuotaAlertSettings.levels(.week, in: defaults) == "85,95")
            #expect(QuotaAlertSettings.push(in: defaults) == .auto)
            #expect(QuotaAlertSettings.enabled(in: defaults))
        }
    }

    @Test(arguments: [
        ("0,90", QuotaAlertSettings.LevelError.outOfRange), ("80,101", .outOfRange), ("-5", .notInteger),
        ("90,80", .notAscending), ("80,95,90", .notAscending),
        ("80,80", .duplicate), ("80,90,80", .duplicate),
        ("80,x", .notInteger), ("80.5", .notInteger), ("八十", .notInteger), ("80,,90", .notInteger), ("80,", .notInteger),
        ("", .empty), ("  ", .empty), (",", .empty),
    ])
    func invalidLevelsAreRejectedAndNothingIsSaved(text: String, expected: QuotaAlertSettings.LevelError) throws {
        try withDefaults { defaults in
            #expect(QuotaAlertSettings.normalize(text) == .failure(expected))
            #expect(throws: expected) { try QuotaAlertSettings.setLevels(text, for: .short, in: defaults) }
            defaults.set("70,90", forKey: QuotaAlertSettings.Span.week.key)
            #expect(throws: expected) { try QuotaAlertSettings.setLevels(text, for: .week, in: defaults) }
            #expect(defaults.object(forKey: QuotaAlertSettings.Span.short.key) == nil)
            #expect(defaults.string(forKey: QuotaAlertSettings.Span.week.key) == "70,90")
        }
    }

    @Test func thePageShowsTheProblemInPlaceAndKeepsTheTypedText() throws {
        try withDefaults { defaults in
            let (settings, all) = try page(defaults)
            let short: SettingsValidatedTextField = try find(all, "quotaAlert.short")
            let week: SettingsValidatedTextField = try find(all, "quotaAlert.week")
            let shortError: NSTextField = try find(all, "quotaAlert.short.error")
            let weekError: NSTextField = try find(all, "quotaAlert.week.error")
            let shortBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.short.errorBanner")
            let weekBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.week.errorBanner")

            commit(week, "95,85")
            #expect(defaults.object(forKey: QuotaAlertSettings.Span.week.key) == nil)
            #expect(!weekError.isHidden && !weekBanner.isHidden && week.isInvalid)
            #expect(shortError.isHidden && shortBanner.isHidden && !short.isInvalid)
            #expect(weekError.stringValue == "周档位没保存：要从小到大排。")
            #expect(week.stringValue == "95,85")

            commit(short, "80,abc")
            #expect(!shortError.isHidden && !shortBanner.isHidden && short.isInvalid)
            #expect(shortError.stringValue == "五小时档位没保存：只能填整数，用逗号隔开。")
            #expect(weekError.stringValue == "周档位没保存：要从小到大排。")
            #expect(!weekError.isHidden && week.isInvalid)

            // Another preference changing must not wipe what the user is fixing.
            QuotaAlertSettings.setPush(.off, in: defaults)
            settings.updateLanguage("en")
            #expect(short.stringValue == "80,abc")
            #expect(week.stringValue == "95,85")
            #expect(shortError.stringValue == "5-hour levels not saved: Use whole numbers separated by commas.")
            #expect(weekError.stringValue == "Weekly levels not saved: List the levels from low to high.")
            #expect(shortError.stringValue.unicodeScalars.allSatisfy { $0.isASCII })
            #expect(weekError.stringValue.unicodeScalars.allSatisfy { $0.isASCII })
            let push: NSPopUpButton = try find(all, "quotaAlert.push")
            #expect(push.itemTitles == ["Auto", "Off"])
            #expect(push.titleOfSelectedItem == "Off")

            commit(week, "85,95,100")
            commit(short, "")
            #expect(defaults.string(forKey: QuotaAlertSettings.Span.week.key) == "85,95,100")
            #expect(weekError.isHidden && !week.isInvalid)
            #expect(!shortError.isHidden && short.isInvalid)
            #expect(shortError.stringValue == "5-hour levels not saved: Enter at least one level.")

            commit(short, "80,95")
            #expect(shortError.isHidden && !short.isInvalid)
            #expect(weekError.isHidden && !week.isInvalid)
            #expect(defaults.string(forKey: QuotaAlertSettings.Span.short.key) == "80,95")
            withExtendedLifetime(settings) {}
        }
    }

    @Test func theSectionHasNoChineseInEnglishAndKeepsItsInsertionPointLast() throws {
        try withDefaults { defaults in
            let (settings, all) = try page(defaults, "en")
            let card: SettingsCardView = try find(all, "settings.card.notifications.quotaAlert")
            let toggle: NSButton = try find(all, "quotaAlert.enabled")
            let short: NSTextField = try find(all, "quotaAlert.short")
            let week: NSTextField = try find(all, "quotaAlert.week")
            let shortBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.short.errorBanner")
            let weekBanner: SettingsInlineErrorBanner = try find(all, "quotaAlert.week.errorBanner")

            #expect(card.titleLabel.stringValue == "Quota Alerts")
            #expect(toggle.title == "Turn on quota alerts")
            let cardViews = views(card)
            let texts = cardViews.compactMap { ($0 as? NSTextField)?.stringValue }
            for text in ["Quota Alerts", "5-hour levels", "Weekly levels", "Notify the secretary"] {
                #expect(texts.contains(text))
            }

            // Each inline error banner sits directly beneath its corresponding input row.
            let shortRow = try #require(short.superview)
            let shortGroup = try #require(shortRow.superview as? NSStackView)
            #expect(shortGroup.arrangedSubviews.count == 2)
            #expect(shortGroup.arrangedSubviews[0] === shortRow)
            #expect(shortGroup.arrangedSubviews[1] === shortBanner)

            let weekRow = try #require(week.superview)
            let weekGroup = try #require(weekRow.superview as? NSStackView)
            #expect(weekGroup.arrangedSubviews.count == 2)
            #expect(weekGroup.arrangedSubviews[0] === weekRow)
            #expect(weekGroup.arrangedSubviews[1] === weekBanner)

            let section = try #require(toggle.superview as? NSStackView)
            let shortIdx = try #require(section.arrangedSubviews.firstIndex(of: shortGroup))
            let weekIdx = try #require(section.arrangedSubviews.firstIndex(of: weekGroup))
            #expect(shortIdx < weekIdx)

            let push: NSPopUpButton = try find(all, "quotaAlert.push")
            let pushRow = try #require(push.superview)
            let pushIdx = try #require(section.arrangedSubviews.firstIndex(of: pushRow))
            // The quota push note precedes the swap settings.
            let note = try #require(section.arrangedSubviews[pushIdx + 1] as? NSTextField)
            #expect(note.stringValue.hasPrefix("Auto: "))
            #expect(pushIdx + 1 == section.arrangedSubviews.count - 1)

            for label in cardViews.compactMap({ $0 as? NSTextField }) {
                let words = label.stringValue
                #expect(words.unicodeScalars.allSatisfy { $0.isASCII || $0 == "–" }, "\(words)")
            }
            withExtendedLifetime(settings) {}
        }
    }
}
