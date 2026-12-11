import Foundation

public struct FleetFileConfig: Equatable, Sendable {
    public var tokensURL: String?
    public var quotaCommand: String?

    public init(tokensURL: String? = nil, quotaCommand: String? = nil) {
        self.tokensURL = tokensURL
        self.quotaCommand = quotaCommand
    }

    public static func parse(_ data: Data) -> FleetFileConfig {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return FleetFileConfig()
        }
        return FleetFileConfig(
            tokensURL: string(object, keys: ["tokens_url", "FLEET_TOKENS_URL"]),
            quotaCommand: string(object, keys: ["quota_cmd", "FLEET_QUOTA_CMD"])
        )
    }

    /// A non-empty environment value wins. An empty environment value does not hide the file.
    public static func resolve(environment: [String: String], file: FleetFileConfig) -> FleetFileConfig {
        FleetFileConfig(
            tokensURL: nonempty(environment["FLEET_TOKENS_URL"]) ?? file.tokensURL,
            quotaCommand: nonempty(environment["FLEET_QUOTA_CMD"]) ?? file.quotaCommand
        )
    }

    public static func load(home: String) -> FleetFileConfig {
        let url = configURL(home: home)
        guard let data = try? Data(contentsOf: url) else {
            return FleetFileConfig()
        }
        return parse(data)
    }

    /// Writes the two fields and keeps any other keys already in a readable file.
    public static func save(tokensURL: String?, quotaCommand: String?, home: String) throws {
        let url = configURL(home: home)
        var object: [String: Any] = [:]
        if let data = try? Data(contentsOf: url),
           let existing = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            object = existing
        }
        object["tokens_url"] = nonempty(tokensURL) ?? ""
        object["quota_cmd"] = nonempty(quotaCommand) ?? ""
        let data = try JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys])
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url, options: .atomic)
    }

    public static func configURL(home: String) -> URL {
        URL(fileURLWithPath: home).appendingPathComponent("config.json")
    }

    private static func string(_ object: [String: Any], keys: [String]) -> String? {
        for key in keys {
            if let value = nonempty(object[key] as? String) {
                return value
            }
        }
        return nil
    }

    private static func nonempty(_ value: String?) -> String? {
        let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}
