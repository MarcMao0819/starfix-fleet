import Foundation
import Testing
import FleetCore
@testable import FleetApp

@MainActor
struct MemoryPressureMonitorTests {
    @Test func systemPressureWithoutDispatchAndOverlappingSignals() throws {
        let suite = "lowspec.kernel." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        var notices: [String] = []
        let monitor = MemoryPressureMonitor(preferences: defaults, onNotice: { notices.append($0) }, language: { "en" })

        monitor.sample(.warning, at: 0)
        monitor.receive(.warning, at: 2)
        monitor.receive(.normal, at: 3)
        monitor.sample(.warning, at: 1900)
        #expect(notices == ["Memory pressure: 0 members open."])

        monitor.receive(.critical, at: 1901)
        monitor.sample(.critical, at: 1902)
        monitor.sample(.normal, at: 1903)
        monitor.receive(.normal, at: 1904)
        monitor.sample(.warning, at: 1905)
        #expect(notices.count == 2)
        #expect(notices.last == "Critical memory pressure: 0 members open.")
        monitor.sample(.warning, at: 3701)
        #expect(notices.count == 3)
    }

    @Test func forwardsSystemLevelsAndHonorsLivePreference() throws {
        let suite = "lowspec.events." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        var notices: [String] = []
        let monitor = MemoryPressureMonitor(preferences: defaults, onNotice: { notices.append($0) }, language: { "zh" })
        monitor.receive(.normal, at: 0)
        monitor.receive(.warning, at: 1)
        monitor.receive(.warning, at: 5)
        monitor.receive([.warning, .critical], at: 6)
        monitor.receive(.critical, at: 7)
        #expect(notices == ["内存紧张：现在开着 0 位成员。", "内存非常紧张：现在开着 0 位成员。"])
        defaults.set(false, forKey: MemoryAdvice.preference)
        monitor.receive(.warning, at: 4000)
        #expect(notices.count == 2)
        defaults.set(true, forKey: MemoryAdvice.preference)
        monitor.receive(.warning, at: 4001)
        #expect(notices.count == 3)
    }
}
