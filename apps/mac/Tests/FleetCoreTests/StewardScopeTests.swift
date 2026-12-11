import Foundation
import Testing
@testable import FleetCore

/// The universal context steward scope: off unless the preference names one of the three values.
final class StewardScopeTests {
    private let suite: String
    private let values: UserDefaults
    private let p: DisplayPreferences

    init() {
        suite = "fleet.tests.steward.\(UUID().uuidString)"
        values = UserDefaults(suiteName: suite)!
        p = DisplayPreferences(values)
    }
    deinit { values.removePersistentDomain(forName: suite) }

    @Test func testMissingSettingIsOffAndReadingWritesNothing() {
        #expect(p.stewardScope == .off)
        #expect(StewardScope.read(in: values) == .off)
        #expect(DisplayChoice.stewardScope(.off).selected(in: p))
        #expect(!DisplayChoice.stewardScope(.nonClaudeOnly).selected(in: p))
        #expect(!DisplayChoice.stewardScope(.all).selected(in: p))
        #expect((values.persistentDomain(forName: suite) ?? [:]).isEmpty)
    }

    @Test func testRawValuesMatchThePythonReader() {
        #expect(StewardScope.allCases == [.off, .nonClaudeOnly, .all])
        #expect(StewardScope.allCases.map(\.rawValue) == ["off", "non-claude-only", "all"])
        #expect(StewardScope.key == "fleet.feature.universalSteward")
        for raw in ["off", "non-claude-only", "all"] {
            #expect(StewardScope(rawValue: raw) != nil)
        }
    }

    @Test func testEachScopePersistsThroughTheSettingsChoice() {
        for scope in StewardScope.allCases {
            DisplayChoice.stewardScope(scope).apply(to: p)
            let reopened = DisplayPreferences(UserDefaults(suiteName: suite)!)
            #expect(reopened.stewardScope == scope)
            #expect(values.string(forKey: StewardScope.key) == scope.rawValue)
            #expect(DisplayChoice.stewardScope(scope).selected(in: reopened))
            for other in StewardScope.allCases where other != scope {
                #expect(!DisplayChoice.stewardScope(other).selected(in: reopened))
            }
        }
    }

    @Test func testUnknownOrWronglyTypedValuesReadAsOff() {
        for raw in ["on", "ALL", "all ", " non-claude-only", "non-claude", "全厂商", ""] {
            values.set(raw, forKey: StewardScope.key)
            #expect(StewardScope.read(in: values) == .off, "raw value \(raw.debugDescription)")
            #expect(DisplayPreferences(UserDefaults(suiteName: suite)!).stewardScope == .off)
        }
        let wrong: [Any] = [1, 0, true, ["all"], ["scope": "all"], Data("all".utf8)]
        for value in wrong {
            values.set(value, forKey: StewardScope.key)
            #expect(StewardScope.read(in: values) == .off)
            #expect(DisplayChoice.stewardScope(.off).selected(in: p))
        }
    }

    @Test func testSettingAfterAWrongValueReplacesIt() {
        values.set(1, forKey: StewardScope.key)
        #expect(p.stewardScope == .off)
        p.setStewardScope(.nonClaudeOnly)
        #expect(DisplayPreferences(UserDefaults(suiteName: suite)!).stewardScope == .nonClaudeOnly)
        p.setStewardScope(.off)
        #expect(DisplayPreferences(UserDefaults(suiteName: suite)!).stewardScope == .off)
        #expect(values.string(forKey: StewardScope.key) == "off")
    }
}
