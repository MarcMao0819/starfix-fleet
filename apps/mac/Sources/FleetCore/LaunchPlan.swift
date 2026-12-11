import Foundation

public struct SavedSettings: Equatable, Sendable {
    public var fleetHome: String?
    public var tmuxPath: String?
    public var language: String?

    public init(fleetHome: String? = nil, tmuxPath: String? = nil, language: String? = nil) {
        self.fleetHome = fleetHome
        self.tmuxPath = tmuxPath
        self.language = language
    }
}

public struct LaunchResolution: Equatable, Sendable {
    public enum Origin: Equatable, Sendable {
        case environment
        case saved
        case discovered
        case missing
    }

    public var fleetHome: String?
    public var fleetHomeOrigin: Origin
    public var scriptsDir: String?
    public var scriptsFromBundle: Bool
    public var tmuxPath: String?
    public var tmuxOrigin: Origin
    public var needsFirstRun: Bool
    public var language: String

    public init(
        fleetHome: String?,
        fleetHomeOrigin: Origin,
        scriptsDir: String?,
        scriptsFromBundle: Bool,
        tmuxPath: String?,
        tmuxOrigin: Origin,
        needsFirstRun: Bool,
        language: String
    ) {
        self.fleetHome = fleetHome
        self.fleetHomeOrigin = fleetHomeOrigin
        self.scriptsDir = scriptsDir
        self.scriptsFromBundle = scriptsFromBundle
        self.tmuxPath = tmuxPath
        self.tmuxOrigin = tmuxOrigin
        self.needsFirstRun = needsFirstRun
        self.language = language
    }

    /// `boardDemo == nil` leaves the base value alone. `false` removes it so a demo fleet is not forced onto the sample directory.
    public func fleetEnvironment(
        base: [String: String],
        boardPort: Int? = nil,
        tmuxSocket: String? = nil,
        boardDemo: Bool? = nil
    ) -> [String: String] {
        var env = base
        if let fleetHome, !fleetHome.isEmpty {
            env["FLEET_HOME"] = fleetHome
        }
        if let scriptsDir, !scriptsDir.isEmpty {
            env["FLEET_SCRIPTS_DIR"] = scriptsDir
        }
        if let tmuxPath, !tmuxPath.isEmpty {
            env["FLEET_TMUX"] = tmuxPath
        }
        if let boardPort {
            env["FLEET_BOARD_PORT"] = String(boardPort)
        }
        if let tmuxSocket {
            env["FLEET_TMUX_SOCKET"] = tmuxSocket
        }
        if let boardDemo {
            if boardDemo {
                env["FLEET_BOARD_DEMO"] = "1"
            } else {
                env.removeValue(forKey: "FLEET_BOARD_DEMO")
            }
        }
        return env
    }
}

public enum LaunchPlan {
    public static let tmuxFallbacks = ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"]

    public static func resolve(
        environment: [String: String],
        saved: SavedSettings,
        bundledScripts: String?,
        bundledScriptsExist: Bool,
        isExecutable: (String) -> Bool,
        lookupInPath: (String, String) -> String?
    ) -> LaunchResolution {
        let envHome = trimmed(environment["FLEET_HOME"])
        let fleetHome: String?
        let fleetOrigin: LaunchResolution.Origin
        if !envHome.isEmpty {
            fleetHome = envHome
            fleetOrigin = .environment
        } else if let savedHome = normalize(saved.fleetHome) {
            fleetHome = savedHome
            fleetOrigin = .saved
        } else {
            fleetHome = nil
            fleetOrigin = .missing
        }

        let envScripts = trimmed(environment["FLEET_SCRIPTS_DIR"])
        let scriptsDir: String?
        let fromBundle: Bool
        if !envScripts.isEmpty {
            scriptsDir = envScripts
            fromBundle = false
        } else if bundledScriptsExist, let bundledScripts, !bundledScripts.isEmpty {
            scriptsDir = bundledScripts
            fromBundle = true
        } else {
            scriptsDir = nil
            fromBundle = false
        }

        let envTmux = trimmed(environment["FLEET_TMUX"])
        let tmuxPath: String?
        let tmuxOrigin: LaunchResolution.Origin
        if !envTmux.isEmpty {
            if isExecutable(envTmux) {
                tmuxPath = envTmux
                tmuxOrigin = .environment
            } else {
                tmuxPath = nil
                tmuxOrigin = .environment
            }
        } else if let savedTmux = normalize(saved.tmuxPath), isExecutable(savedTmux) {
            tmuxPath = savedTmux
            tmuxOrigin = .saved
        } else if let found = lookupInPath("tmux", environment["PATH"] ?? ""), isExecutable(found) {
            tmuxPath = found
            tmuxOrigin = .discovered
        } else if let found = tmuxFallbacks.first(where: isExecutable) {
            tmuxPath = found
            tmuxOrigin = .discovered
        } else {
            tmuxPath = nil
            tmuxOrigin = .missing
        }

        let language = (saved.language == "en" || saved.language == "zh") ? saved.language! : "zh"
        return LaunchResolution(
            fleetHome: fleetHome,
            fleetHomeOrigin: fleetOrigin,
            scriptsDir: scriptsDir,
            scriptsFromBundle: fromBundle,
            tmuxPath: tmuxPath,
            tmuxOrigin: tmuxOrigin,
            needsFirstRun: fleetHome == nil,
            language: language
        )
    }

    public static func lookup(name: String, path: String, isExecutable: (String) -> Bool) -> String? {
        for dir in path.split(separator: ":") {
            let directory = String(dir)
            guard !directory.isEmpty else { continue }
            let candidate = URL(fileURLWithPath: directory).appendingPathComponent(name).path
            if isExecutable(candidate) {
                return candidate
            }
        }
        return nil
    }

    private static func trimmed(_ value: String?) -> String {
        (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func normalize(_ value: String?) -> String? {
        let text = trimmed(value)
        return text.isEmpty ? nil : text
    }
}
