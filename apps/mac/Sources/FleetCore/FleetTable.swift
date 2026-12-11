import CoreFoundation
import Foundation

public enum DesktopLocation: String, Codable, Sendable {
    case local, cloud, unknown

    public var label: String {
        switch self {
        case .local: "本地"
        case .cloud: "云端"
        case .unknown: "看不出本地还是云端"
        }
    }
}

public struct Member: Equatable, Codable, Sendable {
    public enum Role: String, Codable, Sendable {
        case secretary
        case captain
        case deputy
        case crew

        public var isLead: Bool { self != .crew }
        public var hasParent: Bool { self == .crew || self == .deputy }
        public var workspaceDirectory: String { isLead ? "captains" : "workspaces" }

        public init(from decoder: Decoder) throws {
            let value = try decoder.singleValueContainer().decode(String.self)
            self = Self(rawValue: value) ?? .crew
        }
    }

    public let key: String
    public let name: String
    public let quotaSeat: String?
    public let displayVendor: String
    public let vendor: String
    public let role: Role
    public let captain: String?
    public let cwd: String?
    public let brief: String?
    public let main: Bool
    public let backend: String?
    public let session: String?
    public let agentSession: String?
    public let executionLocation: DesktopLocation?
    public let iterm: String?
    public let autoHandoff: Bool?

    private enum CodingKeys: String, CodingKey {
        case key, name, vendor, role, captain, cwd, brief, main, backend, session, iterm
        case quotaSeat = "quota_seat"
        case displayVendor = "display_vendor"
        case executionLocation = "execution_location"
        case agentSession = "agent_session"
        case autoHandoff = "auto_handoff"
    }

    public var tmuxSession: String {
        guard let session, !session.isEmpty else { return key }
        return session
    }

    public init(
        key: String, name: String, vendor: String, displayVendor: String? = nil, quotaSeat: String? = nil, role: Role? = nil,
        captain: String? = nil, cwd: String? = nil, brief: String? = nil,
        main: Bool = false, backend: String? = nil, session: String? = nil, iterm: String? = nil,
        agentSession: String? = nil, executionLocation: DesktopLocation? = nil, autoHandoff: Bool? = nil
    ) {
        self.key = key
        self.name = name
        self.vendor = vendor
        self.quotaSeat = quotaSeat ?? (vendor == "Codex" ? "Codex" : nil)
        self.displayVendor = displayVendor ?? vendor
        self.role = role ?? (key == "captain" ? .captain : .crew)
        self.captain = captain
        self.cwd = cwd
        self.brief = brief
        self.main = main
        self.backend = backend
        self.session = session
        self.agentSession = agentSession
        self.executionLocation = backend?.hasSuffix("-desktop") == true ? executionLocation ?? .unknown : nil
        self.iterm = iterm
        self.autoHandoff = autoHandoff
    }

    public init(from decoder: any Decoder) throws {
        let row = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            key: try row.decode(String.self, forKey: .key),
            name: try row.decode(String.self, forKey: .name),
            vendor: try row.decode(String.self, forKey: .vendor),
            displayVendor: try row.decodeIfPresent(String.self, forKey: .displayVendor),
            quotaSeat: try row.decodeIfPresent(String.self, forKey: .quotaSeat),
            role: try row.decodeIfPresent(Role.self, forKey: .role),
            captain: try row.decodeIfPresent(String.self, forKey: .captain),
            cwd: try row.decodeIfPresent(String.self, forKey: .cwd),
            brief: try row.decodeIfPresent(String.self, forKey: .brief),
            main: try row.decodeIfPresent(Bool.self, forKey: .main) ?? false,
            backend: try row.decodeIfPresent(String.self, forKey: .backend),
            session: try row.decodeIfPresent(String.self, forKey: .session),
            iterm: try row.decodeIfPresent(String.self, forKey: .iterm),
            agentSession: try row.decodeIfPresent(String.self, forKey: .agentSession),
            executionLocation: try row.decodeIfPresent(String.self, forKey: .executionLocation).flatMap(DesktopLocation.init(rawValue:)),
            autoHandoff: try row.decodeIfPresent(Bool.self, forKey: .autoHandoff)
        )
    }
}

public struct FleetTable: Equatable, Sendable {
    public let members: [Member]

    public init(members: [Member]) {
        self.members = members
    }

    public var secretaries: [Member] {
        members.filter { $0.role == .secretary }
    }

    public var captains: [Member] {
        members.filter { $0.role == .captain }
    }

    /// 书记在前，然后舰长。舰员可以归其中任何一位。
    public var leads: [Member] {
        secretaries + captains + members.filter { $0.role == .deputy }
    }

    public func parentChoices(for role: Member.Role) -> [Member] {
        role == .deputy ? captains : leads
    }

    public var mainCaptain: Member? {
        let captains = captains
        return captains.first(where: \.main) ?? captains.first
    }

    public func crew(of captainKey: String) -> [Member] {
        guard let parent = leads.first(where: { $0.key == captainKey }) else { return [] }
        return members.filter { member in
            if member.role == .deputy { return parent.role == .captain && member.captain == captainKey }
            return member.role == .crew && (member.captain ?? "captain") == captainKey
        }
    }

    private struct FileStat: Equatable, Hashable, Sendable {
        let dev: Int32
        let ino: UInt64
        let size: Int64
        let mtimeSec: Int
        let mtimeNsec: Int
        let ctimeSec: Int
        let ctimeNsec: Int

        static func of(_ path: String) -> FileStat? {
            var sb = stat()
            guard stat(path, &sb) == 0 else { return nil }
            return FileStat(
                dev: sb.st_dev,
                ino: sb.st_ino,
                size: sb.st_size,
                mtimeSec: sb.st_mtimespec.tv_sec,
                mtimeNsec: sb.st_mtimespec.tv_nsec,
                ctimeSec: sb.st_ctimespec.tv_sec,
                ctimeNsec: sb.st_ctimespec.tv_nsec
            )
        }
    }

    private struct DecodeCacheKey: Equatable, Hashable, Sendable {
        let tablePath: String
        let tableStat: FileStat
        let configPath: String
        let configStat: FileStat?
    }

    private final class DecodeCache: @unchecked Sendable {
        private let lock = NSLock()
        private var entries: [DecodeCacheKey: FleetTable] = [:]

        func get(_ key: DecodeCacheKey) -> FleetTable? {
            lock.lock()
            defer { lock.unlock() }
            return entries[key]
        }

        func set(_ table: FleetTable, for key: DecodeCacheKey) {
            lock.lock()
            defer { lock.unlock() }
            if entries.count >= 8 {
                entries.removeAll(keepingCapacity: true)
            }
            entries[key] = table
        }
    }

    private static let decodeCache = DecodeCache()

    private static func cachedUnfilteredTable(at url: URL, config: URL = VendorLabels.configURL) -> FleetTable? {
        guard let tableStat = FileStat.of(url.path) else { return nil }
        let key = DecodeCacheKey(
            tablePath: url.path,
            tableStat: tableStat,
            configPath: config.path,
            configStat: FileStat.of(config.path)
        )
        if let hit = decodeCache.get(key) {
            return hit
        }
        guard let data = try? Data(contentsOf: url),
              let table = try? decode(data, config: config) else {
            return nil
        }
        decodeCache.set(table, for: key)
        return table
    }

    public static func read(_ env: FleetEnv) -> FleetTable {
        guard let table = cachedUnfilteredTable(at: env.fleetTable) else {
            return FleetTable(members: [])
        }
        let defaults = FeaturePreferences.preferences.defaults
        return FleetTable(members: table.members.filter { member in
            switch member.backend {
            case "codex-desktop": fleetFeatures.codexDesktop.enabled(in: defaults)
            case "cursor-desktop": fleetFeatures.cursorDesktop.enabled(in: defaults)
            case "gemini-desktop": fleetFeatures.geminiDesktop.enabled(in: defaults)
            default: true
            }
        })
    }

    public enum Inspection: Equatable, Sendable {
        case absent
        case ready(FleetTable)
        case unreadable
    }

    /// Missing file is an empty fleet. A file that is not a member list is a startup problem, not silence.
    public static func inspect(at url: URL) -> Inspection {
        guard FileManager.default.fileExists(atPath: url.path) else {
            return .absent
        }
        guard let table = cachedUnfilteredTable(at: url) else {
            return .unreadable
        }
        return .ready(table)
    }

    public var terminalMembers: [Member] {
        members.filter { $0.backend == "tmux" || $0.backend == "iterm" }
    }

    public var chatMembers: [Member] {
        members.filter { ["tmux", "iterm"].contains($0.backend ?? "") || $0.backend?.hasSuffix("-desktop") == true }
    }

    // The tmux bridge uses only tmux session aliases.
    public static func load(_ env: FleetEnv) -> [Member] {
        read(env).members.filter { $0.backend == "tmux" }
    }

    static func decode(_ data: Data, config: URL = VendorLabels.configURL) throws -> FleetTable {
        guard let rawText = String(data: data, encoding: .utf8),
              let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw CocoaError(.fileReadCorruptFile)
        }

        let rows = orderedKeys(in: rawText).compactMap { key -> (String, [String: Any], String)? in
            guard !key.isEmpty, !key.hasPrefix("_"),
                  let row = json[key] as? [String: Any], row["import_token"] == nil else { return nil }
            let backend = row["backend"] as? String
            let vendor: String
            if let backend, backend.hasSuffix("-desktop") {
                vendor = VendorName.standard((row["vendor"] as? String) ?? String(backend.dropLast("-desktop".count))) + " 桌面版"
            } else if let saved = row["vendor"] as? String, !saved.isEmpty {
                vendor = VendorName.standard(saved)
            } else {
                let fromCmd = detectVendor(from: row["cmd"] as? String ?? "")
                vendor = fromCmd.isEmpty ? detectVendor(from: row["original_cmd"] as? String ?? "") : fromCmd
            }
            return (key, row, vendor)
        }
        var queries: [String: [String: String]] = [:]
        for (key, row, vendor) in rows where !vendor.isEmpty {
            var query = row.filter { ["cmd", "model", "model_provider", "display_vendor", "seat", "cc_seat"].contains($0.key) }
                .compactMapValues { $0 as? String }
            query["vendor"] = vendor.replacingOccurrences(of:" 桌面版",with:"")
            if vendor.hasSuffix(" 桌面版") { query["display_vendor"] = vendor }
            queries[key] = query
        }
        let labels = VendorLabels.resolve(queries, config: config)
        let members = rows.map { key, row, vendor in
            let rawName = (row["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let role: Member.Role? = (row["role"] as? String).map { raw in
                Member.Role(rawValue: raw) ?? .crew
            }
            return Member(
                key: key, name: rawName.isEmpty ? key : rawName, vendor: vendor,
                displayVendor: vendor.hasSuffix(" 桌面版") ? vendor : labels[key]?.label ?? (row["display_vendor"] as? String), quotaSeat: labels[key]?.seat,
                role: role, captain: row["captain"] as? String, cwd: row["cwd"] as? String,
                brief: row["brief"] as? String, main: jsonBool(row["main"]) ?? false,
                backend: row["backend"] as? String, session: row["session"] as? String,
                iterm: row["iterm"] as? String, agentSession: row["agent_session"] as? String,
                executionLocation: (row["execution_location"] as? String).flatMap(DesktopLocation.init(rawValue:)),
                autoHandoff: jsonBool(row["auto_handoff"])
            )
        }
        return FleetTable(members: members)
    }

    private static func jsonBool(_ value: Any?) -> Bool? {
        guard let number = value as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() else { return nil }
        return number.boolValue
    }

    private static let pythonScriptPattern = try! NSRegularExpression(
        pattern: #"^(?:[^\s]+/)?python3?\s+(?:"([^"]+\.py)"|'([^']+\.py)'|([^\s"']+\.py))$"#
    )

    public static func detectVendor(from cmd: String) -> String {
        var lower = cmd.lowercased()
        // A Python script can live in a checkout named after a different client.
        let nsLower = lower as NSString
        if let match = pythonScriptPattern.firstMatch(in: lower, range: NSRange(location: 0, length: nsLower.length)) {
            for group in 1...3 where match.range(at: group).location != NSNotFound {
                let path = nsLower.substring(with: match.range(at: group))
                lower = URL(fileURLWithPath: path).lastPathComponent
                break
            }
        }
        if lower == "cursor-desktop" || lower.contains("cursor-agent") {
            return "Cursor"
        }
        if lower.contains("claude") {
            return "Claude"
        }
        if lower.contains("codex") {
            return "Codex"
        }
        if lower.contains("opencode") {
            return "opencode"
        }
        if lower.contains("agy") {
            return "agy"
        }
        if lower == "gemini-desktop" || lower.contains("gemini") {
            return "Gemini"
        }
        return ""
    }

    // JSONSerialization does not preserve object order. Only a quoted token following
    // the opening brace or a top-level comma can name a member.
    private static let tokens = try! NSRegularExpression(pattern: #""(?:[^"\\]|\\.)*"|[{},\[\]]"#)

    private static func orderedKeys(in text: String) -> [String] {
        let source = text as NSString
        var depth = 0
        var expectingKey = false
        var keys: [String] = []
        var seen: Set<String> = []
        for match in tokens.matches(in: text, range: NSRange(location: 0, length: source.length)) {
            let token = source.substring(with: match.range)
            switch token {
            case "{", "[":
                depth += 1
                expectingKey = depth == 1 && token == "{"
            case "}", "]":
                depth -= 1
                expectingKey = false
            case ",":
                expectingKey = depth == 1
            default:
                if depth == 1 && expectingKey,
                   let key = try? JSONDecoder().decode(String.self, from: Data(token.utf8)),
                   seen.insert(key).inserted {
                    keys.append(key)
                }
                expectingKey = false
            }
        }
        return keys
    }
}

/// 厂商名的标准写法。认不得的厂商照旧首字母大写，别的字不动。
/// `agy` 不进表：投递按 `agy` 精确匹配，改写法会改投递行为，另单处理。
public enum VendorName {
    private static let known: [String: String] = [
        "claude": "Claude", "codex": "Codex", "glm": "GLM", "minimax": "MiniMax",
        "cursor": "Cursor", "opencode": "opencode",
    ]

    public static func standard(_ raw: String) -> String {
        known[raw.lowercased()] ?? raw.capitalized
    }
}
