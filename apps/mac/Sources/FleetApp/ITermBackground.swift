import AppKit
import FleetCore

@MainActor
final class ITermBackground: NSObject {
    private let preferences: DisplayPreferences
    private let isFleetActive: () -> Bool
    private let hide: () -> Void
    static let bundleID = "com.googlecode.iterm2"

    init(preferences: DisplayPreferences, isFleetActive: @escaping () -> Bool = { NSApp.isActive },
         hide: @escaping () -> Void = {
             for app in NSRunningApplication.runningApplications(withBundleIdentifier: ITermBackground.bundleID)
                 where !app.isHidden { app.hide() }
         }) {
        self.preferences = preferences
        self.isFleetActive = isFleetActive
        self.hide = hide
    }

    func start() {
        NotificationCenter.default.addObserver(self, selector: #selector(fleetActivated),
                                                name: NSApplication.didBecomeActiveNotification, object: NSApp)
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(applicationLaunched(_:)),
            name: NSWorkspace.didLaunchApplicationNotification, object: nil)
        fleetActivated()
    }

    func stop() {
        NotificationCenter.default.removeObserver(self)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
    }

    @objc func fleetActivated() {
        if preferences.hideITerm { hide() }
    }

    func preferenceChanged() {
        if isFleetActive() { fleetActivated() }
    }

    @objc private func applicationLaunched(_ note: Notification) {
        let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        if app?.bundleIdentifier == Self.bundleID { preferenceChanged() }
    }
}
