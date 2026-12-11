import FleetCore
import Foundation
import IOKit.pwr_mgt
import Testing
@testable import FleetApp

@Suite @MainActor
struct PowerAwakeGuardTests {
    @Test func defaultsToEnabledOnACPowerAndReleasesOnBatteryOrDisable() throws {
        let suite = "power-awake-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let prefs = DisplayPreferences(defaults)

        #expect(fleetFeatures.keepAwakeOnPower.key == "fleet.feature.keepAwakeOnPower")
        #expect(fleetFeatures.keepAwakeOnPower.enabled(in: defaults) == true)

        var onAC = true
        var nextID: IOPMAssertionID = 100
        var acquired: [IOPMAssertionID] = []
        var released: [IOPMAssertionID] = []
        var triggerPowerChange: (@MainActor () -> Void)?
        var monitorCleanedUp = false

        let guardObj = PowerAwakeGuard(
            preferences: prefs,
            isOnACPower: { onAC },
            acquireAssertion: {
                nextID += 1
                acquired.append(nextID)
                return nextID
            },
            releaseAssertion: { id in
                released.append(id)
            },
            installPowerMonitor: { callback in
                triggerPowerChange = callback
                return {
                    monitorCleanedUp = true
                    triggerPowerChange = nil
                }
            }
        )

        #expect(!guardObj.isAsserting)
        guardObj.start()
        #expect(guardObj.isAsserting)
        #expect(acquired == [101] && released.isEmpty)

        // Repeated refresh while already asserting must be idempotent.
        guardObj.refresh()
        #expect(acquired == [101] && released.isEmpty)

        // Unplugging AC adapter releases the display-sleep assertion immediately.
        onAC = false
        triggerPowerChange?()
        #expect(!guardObj.isAsserting)
        #expect(released == [101])

        // Plugging AC back in re-acquires a fresh assertion.
        onAC = true
        triggerPowerChange?()
        #expect(guardObj.isAsserting)
        #expect(acquired == [101, 102])

        // Disabling the feature in Settings releases immediately even on AC power.
        fleetFeatures.keepAwakeOnPower.set(false, in: defaults)
        guardObj.refresh()
        #expect(!guardObj.isAsserting)
        #expect(released == [101, 102])

        // Re-enabling while on battery stays idle until AC returns.
        onAC = false
        fleetFeatures.keepAwakeOnPower.set(true, in: defaults)
        guardObj.refresh()
        #expect(!guardObj.isAsserting)
        onAC = true
        triggerPowerChange?()
        #expect(guardObj.isAsserting)
        #expect(acquired == [101, 102, 103])

        // Stopping releases active assertion and removes the power-source monitor.
        guardObj.stop()
        #expect(!guardObj.isAsserting)
        #expect(released == [101, 102, 103])
        #expect(monitorCleanedUp)
        #expect(triggerPowerChange == nil)
    }

    @Test func systemIOKitDisplayAssertionAcquiresAndReleasesCleanly() throws {
        let id = try #require(PowerAwakeGuard.systemAcquireDisplayAssertion())
        PowerAwakeGuard.systemReleaseAssertion(id)
    }
}
