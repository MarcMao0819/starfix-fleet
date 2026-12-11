import FleetCore
import Foundation
import IOKit.ps
import IOKit.pwr_mgt

private final class PowerSourceCallbackBox: @unchecked Sendable {
    let onChange: @MainActor () -> Void
    init(_ onChange: @escaping @MainActor () -> Void) {
        self.onChange = onChange
    }
}

private func powerSourceChangedCallback(_ context: UnsafeMutableRawPointer?) {
    guard let context else { return }
    let box = Unmanaged<PowerSourceCallbackBox>.fromOpaque(context).takeUnretainedValue()
    DispatchQueue.main.async {
        MainActor.assumeIsolated {
            box.onChange()
        }
    }
}

/// Prevents idle display sleep and automatic screen lock while Starfix is running on AC power.
/// Automatically releases when unplugged (battery), when disabled in Settings, or on shutdown.
@MainActor
final class PowerAwakeGuard {
    private let preferences: DisplayPreferences
    private let isOnACPower: () -> Bool
    private let acquireAssertion: () -> IOPMAssertionID?
    private let releaseAssertion: (IOPMAssertionID) -> Void
    private let installPowerMonitor: @MainActor (@escaping @MainActor () -> Void) -> (@MainActor () -> Void)

    private var started = false
    private var assertionID: IOPMAssertionID?
    private var stopMonitor: (@MainActor () -> Void)?

    var isAsserting: Bool { assertionID != nil }

    init(
        preferences: DisplayPreferences = DisplayEnvironment.preferences,
        isOnACPower: @escaping () -> Bool = PowerAwakeGuard.systemIsOnACPower,
        acquireAssertion: @escaping () -> IOPMAssertionID? = PowerAwakeGuard.systemAcquireDisplayAssertion,
        releaseAssertion: @escaping (IOPMAssertionID) -> Void = PowerAwakeGuard.systemReleaseAssertion,
        installPowerMonitor: @escaping @MainActor (@escaping @MainActor () -> Void) -> (@MainActor () -> Void) = PowerAwakeGuard.systemInstallPowerMonitor
    ) {
        self.preferences = preferences
        self.isOnACPower = isOnACPower
        self.acquireAssertion = acquireAssertion
        self.releaseAssertion = releaseAssertion
        self.installPowerMonitor = installPowerMonitor
    }

    func start() {
        guard !started else {
            refresh()
            return
        }
        started = true
        stopMonitor = installPowerMonitor { [weak self] in
            self?.refresh()
        }
        refresh()
    }

    func refresh() {
        let shouldAssert = started
            && fleetFeatures.keepAwakeOnPower.enabled(in: preferences.defaults)
            && isOnACPower()
        if shouldAssert {
            if assertionID == nil {
                assertionID = acquireAssertion()
            }
        } else if let id = assertionID {
            assertionID = nil
            releaseAssertion(id)
        }
    }

    func stop() {
        started = false
        stopMonitor?()
        stopMonitor = nil
        if let id = assertionID {
            assertionID = nil
            releaseAssertion(id)
        }
    }

    // MARK: - macOS IOKit integration

    nonisolated static func systemIsOnACPower() -> Bool {
        guard let blob = IOPSCopyPowerSourcesInfo()?.takeRetainedValue() else {
            return false
        }
        guard let providing = IOPSGetProvidingPowerSourceType(blob)?.takeRetainedValue() as String? else {
            return false
        }
        return providing == kIOPSACPowerValue
    }

    nonisolated static func systemAcquireDisplayAssertion() -> IOPMAssertionID? {
        var id: IOPMAssertionID = 0
        let result = IOPMAssertionCreateWithName(
            kIOPMAssertionTypePreventUserIdleDisplaySleep as CFString,
            IOPMAssertionLevel(kIOPMAssertionLevelOn),
            "Starfix: keep display awake on AC power" as CFString,
            &id
        )
        return result == kIOReturnSuccess ? id : nil
    }

    nonisolated static func systemReleaseAssertion(_ id: IOPMAssertionID) {
        _ = IOPMAssertionRelease(id)
    }

    static func systemInstallPowerMonitor(_ onChange: @escaping @MainActor () -> Void) -> (@MainActor () -> Void) {
        let box = PowerSourceCallbackBox(onChange)
        let opaque = Unmanaged.passRetained(box).toOpaque()
        guard let source = IOPSNotificationCreateRunLoopSource(powerSourceChangedCallback, opaque)?.takeRetainedValue() else {
            Unmanaged<PowerSourceCallbackBox>.fromOpaque(opaque).release()
            return {}
        }
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        var cleanedUp = false
        return {
            guard !cleanedUp else { return }
            cleanedUp = true
            CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes)
            CFRunLoopSourceInvalidate(source)
            Unmanaged<PowerSourceCallbackBox>.fromOpaque(opaque).release()
        }
    }
}
