import Foundation

public enum HomeDirectory {
    /// 打包后的程序里，系统的家目录接口不看 HOME，会指到登录用户的家。
    /// 这里先认环境变量，隔离运行和测试才能用自己的家。
    public static func current(environment: [String: String] = ProcessInfo.processInfo.environment) -> String {
        let home = (environment["HOME"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !home.isEmpty { return home }
        return NSHomeDirectory()
    }
}

public enum SettingsStore {
    public static func fileURL(homeDirectory: String) -> URL {
        URL(fileURLWithPath: homeDirectory)
            .appendingPathComponent("Library/Application Support/org.multi-agent-commander.fleet", isDirectory: true)
            .appendingPathComponent("settings.json")
    }

    public static func load(from data: Data) -> SavedSettings {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return SavedSettings()
        }
        return SavedSettings(
            fleetHome: nonempty(object["fleet_home"] as? String),
            tmuxPath: nonempty(object["tmux_path"] as? String),
            language: language(object["language"] as? String)
        )
    }

    public static func load(homeDirectory: String) -> SavedSettings {
        let url = fileURL(homeDirectory: homeDirectory)
        guard let data = try? Data(contentsOf: url) else {
            return SavedSettings()
        }
        return load(from: data)
    }

    public static func save(_ settings: SavedSettings, homeDirectory: String) throws {
        let url = fileURL(homeDirectory: homeDirectory)
        var object: [String: String] = [:]
        if let fleetHome = nonempty(settings.fleetHome) {
            object["fleet_home"] = fleetHome
        }
        if let tmuxPath = nonempty(settings.tmuxPath) {
            object["tmux_path"] = tmuxPath
        }
        if let language = language(settings.language) {
            object["language"] = language
        }
        let data = try JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys])
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url, options: .atomic)
    }

    private static func language(_ value: String?) -> String? {
        value == "en" || value == "zh" ? value : nil
    }

    private static func nonempty(_ value: String?) -> String? {
        let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}
