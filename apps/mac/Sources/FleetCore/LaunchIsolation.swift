import Foundation

/// 命令行只查一次更新，或标明是并排测试的那一份时，不打开主界面。
public enum UpdateLaunch {
    public static func presentsInterface(checkOnLaunch: Bool, parallel: Bool) -> Bool {
        !checkOnLaunch && !parallel
    }

    public static func endsWhenCheckFinishes(checkOnLaunch: Bool) -> Bool {
        checkOnLaunch
    }
}

/// `FLEET_PREFERENCES_SUITE` 有值时，偏好写到这个名字下，不写进程序平时用的系统偏好。
public enum PreferenceDomain {
    public static func suiteName(in environment: [String: String]) -> String? {
        let raw = environment["FLEET_PREFERENCES_SUITE"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !raw.isEmpty else { return nil }
        let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-_")
        guard raw.unicodeScalars.allSatisfy({ allowed.contains($0) }) else { return nil }
        return raw
    }

    public static var current: UserDefaults {
        if let name = suiteName(in: ProcessInfo.processInfo.environment),
           let suite = UserDefaults(suiteName: name) {
            return suite
        }
        return .standard
    }
}
