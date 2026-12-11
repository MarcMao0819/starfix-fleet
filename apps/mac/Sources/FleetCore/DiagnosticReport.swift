import Darwin
import Foundation
import SystemConfiguration

/// Only these fields cross the wire. Source rows, process output and session paths are never encoded.
public struct DiagnosticReport: Encodable, Sendable {
    public struct Tool: Encodable, Sendable {
        public let program, path: String
        public let version: String?
    }
    public struct Store: Encodable, Sendable {
        public let program: String
        public let exists: Bool
        public let fileCount: Int?
    }
    public struct Crew: Encodable, Sendable {
        public let key, vendor, backend: String
        public let hasSession: Bool
    }

    public let computerName, version, build, commit, system, chip: String
    public let codexHomeExists: Bool
    public let tools: [Tool]
    public let stores: [Store]
    public let members: [Crew]?
    public let boardLog: String?

    public static func collect(fleetHome: String?) -> Self {
        let env = ProcessInfo.processInfo.environment
        return collect(fleetHome: fleetHome, home: FileManager.default.homeDirectoryForCurrentUser, environment: env,
                       programs: AgentProgram.installed(), computer: SCDynamicStoreCopyComputerName(nil, nil) as String? ?? "computer",
                       log: BoardErrorLog.directory(environment: env).appendingPathComponent(BoardErrorLog.fileName))
    }

    static func collect(fleetHome: String?, home: URL, environment: [String: String],
                        programs: [(AgentProgram, String)], computer: String, log: URL) -> Self {
        let os = ProcessInfo.processInfo.operatingSystemVersion
        let bundle = Bundle.main
        func info(_ key: String) -> String {
            scrub(bundle.object(forInfoDictionaryKey: key) as? String ?? "unknown")
        }
        var arm: Int32 = 0
        var size = MemoryLayout.size(ofValue: arm)
        sysctlbyname("hw.optional.arm64", &arm, &size, nil, 0)
        let installed = programs.map { program, path in
            let shown = path.hasPrefix(home.path + "/") ? "~" + path.dropFirst(home.path.count) : path
            return Tool(program: program.rawValue, path: scrub(shown), version: toolVersion(path))
        }
        let table = fleetHome.flatMap { try? Data(contentsOf: URL(fileURLWithPath: $0).appendingPathComponent("fleet-table.json")) }
        // Computer names may contain punctuation which would be unsafe in an inbox filename.
        let unsafe = CharacterSet.controlCharacters.union(.newlines).union(CharacterSet(charactersIn: "/\\:"))
        let name = scrub(computer).components(separatedBy: unsafe).joined(separator: "-")
            .replacingOccurrences(of: "..", with: "-").trimmingCharacters(in: .whitespaces).prefix(100)
        let codex = directory(variable: "CODEX_HOME", fallback: ".codex", home: home, environment: environment)
        var isDir: ObjCBool = false
        let hasCodexHome = FileManager.default.fileExists(atPath: codex.path, isDirectory: &isDir) && isDir.boolValue
        return Self(computerName: name.isEmpty ? "computer" : String(name),
                    version: info("CFBundleShortVersionString"), build: info("CFBundleVersion"),
                    commit: info("FleetCommit"), system: "\(os.majorVersion).\(os.minorVersion).\(os.patchVersion)",
                    chip: arm == 1 ? "Apple silicon" : "Intel", codexHomeExists: hasCodexHome, tools: installed,
                    stores: inventory(home: home, environment: environment),
                    members: table.flatMap(crew), boardLog: DiagnosticLog.tail(at: log))
    }

    static func scrub(_ raw: String) -> String {
        let patterns = [
            #"(?i)(?:github_pat_|gh[pousr]_|sk-|pk-|rk-|xox[baprs]-)[a-z0-9_-]+"#,
            #"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"#,
            #"(?i)bearer\s+[^\s]+"#,
            #"(?i)\b[a-z_][a-z0-9_]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s]+)"#,
            #"[A-Fa-f0-9]{16,}"#
        ]
        let masked = patterns.reduce(raw) { $0.replacingOccurrences(of: $1, with: "****", options: .regularExpression) }
        return LogRedaction.redact(masked)
    }

    static func crew(_ data: Data) -> [Crew]? {
        guard let rows = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return rows.keys.sorted().compactMap { key in
            guard !key.hasPrefix("_"), let row = rows[key] as? [String: Any], row["import_token"] == nil else { return nil }
            let backend = row["backend"] as? String ?? ""
            // Legacy rows can identify the provider only by their command.
            let candidates = ["vendor", "cmd", "original_cmd"].compactMap { row[$0] as? String } + [backend]
            let vendor = candidates.lazy.map(FleetTable.detectVendor).first { !$0.isEmpty } ?? "other"
            let safeKey = key.range(of: #"^[\p{L}\p{N}_-]{1,100}$"#, options: .regularExpression) == nil ? "****" : scrub(key)
            let session = (row["agent_session"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return Crew(key: safeKey, vendor: vendor, backend: backend == "tmux" ? "tmux" : backend == "iterm" ? "iTerm2" : "other",
                        hasSession: !session.isEmpty)
        }
    }

    static func toolVersion(_ path: String, timeout: TimeInterval = 3) -> String? {
        let proc = Process()
        let pipe = Pipe()
        let done = DispatchSemaphore(value: 0)
        proc.executableURL = URL(fileURLWithPath: path)
        proc.arguments = ["--version"]
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = pipe
        proc.standardError = FileHandle.nullDevice
        proc.terminationHandler = { _ in done.signal() }
        do { try proc.run() } catch { return nil }
        guard done.wait(timeout: .now() + timeout) == .success else {
            if proc.isRunning { kill(proc.processIdentifier, SIGKILL) }
            return nil
        }
        guard proc.terminationStatus == 0 else { return nil }
        // A grandchild might still own the pipe. Never wait for EOF.
        let fd = pipe.fileHandleForReading.fileDescriptor
        guard fcntl(fd, F_SETFL, O_NONBLOCK) == 0 else { return nil }
        var bytes = [UInt8](repeating: 0, count: 512)
        let count = read(fd, &bytes, bytes.count)
        guard count > 0, let line = String(bytes: bytes.prefix(count), encoding: .utf8)?.split(whereSeparator: \.isNewline).first else { return nil }
        // Keep the version only, even if the executable prints warnings or configuration.
        let version = #/(?:^|\s)v?(\d{1,4}[.-]\d{1,3}[.-]\d{1,4}(?:-(?:(?:alpha|beta|rc|pre|dev)(?:[.-]?\d{1,4})?|[a-fA-F0-9]{6,12}))?)(?![\d.])/#
        return line.firstMatch(of: version).map { String($0.1) }
    }

    private static func directory(variable: String, fallback: String, home: URL, environment: [String: String]) -> URL {
        guard let path = environment[variable], !path.isEmpty else { return home.appendingPathComponent(fallback) }
        return URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    }

    static func inventory(home: URL, environment: [String: String]) -> [Store] {
        func base(_ key: String, _ fallback: String) -> URL {
            directory(variable: key, fallback: fallback, home: home, environment: environment)
        }
        let roots: [(AgentProgram, URL)] = [
            (.codex, base("CODEX_HOME", ".codex").appendingPathComponent("sessions")),
            (.claude, base("CLAUDE_CONFIG_DIR", ".claude").appendingPathComponent("projects")),
            (.cursor, home.appendingPathComponent(".cursor/projects")),
            (.agy, home.appendingPathComponent(".gemini/antigravity-cli/conversations")),
            (.opencode, base("XDG_DATA_HOME", ".local/share").appendingPathComponent("opencode"))
        ]
        let fm = FileManager.default
        return roots.map { program, root in
            var dir: ObjCBool = false
            guard fm.fileExists(atPath: root.path, isDirectory: &dir), dir.boolValue else {
                return Store(program: program.rawValue, exists: false, fileCount: 0)
            }
            let keys: Set<URLResourceKey> = [.isRegularFileKey, .isSymbolicLinkKey]
            // OpenCode stores all sessions in one database. Count the file without traversing
            // its caches or querying rows from the database.
            if program == .opencode {
                let db = root.appendingPathComponent("opencode.db")
                let values = try? db.resourceValues(forKeys: keys)
                let found = values?.isRegularFile == true && values?.isSymbolicLink == false
                return Store(program: program.rawValue, exists: true, fileCount: found ? 1 : 0)
            }
            var readable = true
            var count = 0
            guard let items = fm.enumerator(at: root, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles],
                                            errorHandler: { _, _ in readable = false; return true }) else {
                return Store(program: program.rawValue, exists: true, fileCount: nil)
            }
            for case let url as URL in items {
                let matches: Bool = switch program {
                case .opencode: false
                case .agy: url.pathExtension == "db"
                case .cursor: url.pathExtension == "jsonl" && url.pathComponents.contains("agent-transcripts")
                case .claude, .codex: url.pathExtension == "jsonl"
                }
                if matches, let values = try? url.resourceValues(forKeys: keys), values.isRegularFile == true,
                   values.isSymbolicLink != true { count += 1 }
            }
            return Store(program: program.rawValue, exists: true, fileCount: readable ? count : nil)
        }
    }
}
