import Foundation

public enum FleetEnvError: Error, Equatable, Sendable, CustomStringConvertible {
    case missingFleetHome
    case missingScriptsDir
    case tmuxNotFound

    public var description: String {
        switch self {
        case .missingFleetHome:
            return "缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md"
        case .missingScriptsDir:
            return "缺少环境变量 FLEET_SCRIPTS_DIR（仓库 scripts 目录）。见 scripts/README-env.md"
        case .tmuxNotFound:
            return "找不到 tmux，请先安装（如 brew install tmux）或设置 FLEET_TMUX。"
        }
    }
}

public struct FleetEnv: Equatable, Sendable {
    public let fleetHome: URL
    public let scriptsDir: URL
    public let askInbox: URL
    public let ownerChat: URL
    public let fleetTable: URL
    public let boardPort: Int
    public let tmuxPath: String
    public let tmuxSocket: String?
    public let boardDemo: Bool
    public let sendWait: String?
    public let deliveryTimeout: String?

    // 聊天室标记只由本次聊天室投递显式写入，其他子进程不能从应用继承。
    public static var childEnvironment: [String: String] {
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "FLEET_ROOM")
        return environment
    }

    public var scriptEnvironment: [String: String] {
        var environment = Self.childEnvironment
        environment["STARFIX_FEATURE_DOMAIN"] = FeaturePreferences.suite
        environment["FLEET_HOME"] = fleetHome.path
        environment["FLEET_TABLE"] = fleetTable.path
        environment["FLEET_SCRIPTS_DIR"] = scriptsDir.path
        environment["FLEET_TMUX"] = tmuxPath
        environment["FLEET_TMUX_SOCKET"] = tmuxSocket
        environment["FLEET_OWNER_CHAT"] = ownerChat.path
        environment["FLEET_ASK_INBOX"] = askInbox.path
        if let sendWait {
            environment["FLEET_SEND_WAIT"] = sendWait
        }
        if let deliveryTimeout {
            environment["FLEET_DELIVERY_TIMEOUT"] = deliveryTimeout
        }
        // 只给测试用来停在「字已进框、还没回车」。正式投递不能继承它，否则每句都会被判忙。
        environment.removeValue(forKey: "FLEET_SEND_HOLD_DRAFT")
        return environment
    }

    public init(
        fleetHome: URL,
        scriptsDir: URL,
        askInbox: URL,
        ownerChat: URL,
        fleetTable: URL,
        boardPort: Int,
        tmuxPath: String,
        tmuxSocket: String?,
        boardDemo: Bool = false,
        sendWait: String? = nil,
        deliveryTimeout: String? = nil
    ) {
        self.fleetHome = fleetHome
        self.scriptsDir = scriptsDir
        self.askInbox = askInbox
        self.ownerChat = ownerChat
        self.fleetTable = fleetTable
        self.boardPort = boardPort
        self.tmuxPath = tmuxPath
        self.tmuxSocket = tmuxSocket
        self.boardDemo = boardDemo
        self.sendWait = sendWait
        self.deliveryTimeout = deliveryTimeout
    }

    public static func load(_ env: [String: String] = ProcessInfo.processInfo.environment) throws(FleetEnvError) -> FleetEnv {
        let rawHome = (env["FLEET_HOME"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawHome.isEmpty else {
            throw .missingFleetHome
        }
        let rawScripts = (env["FLEET_SCRIPTS_DIR"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawScripts.isEmpty else {
            throw .missingScriptsDir
        }

        let fleetHome = URL(fileURLWithPath: rawHome)
        let scriptsDir = URL(fileURLWithPath: rawScripts)

        let rawInbox = (env["FLEET_ASK_INBOX"] ?? env["ASK_INBOX"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let askInbox = rawInbox.isEmpty
            ? fleetHome.appendingPathComponent("ask-inbox.jsonl")
            : URL(fileURLWithPath: rawInbox)

        let rawChat = (env["FLEET_OWNER_CHAT"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let ownerChat = rawChat.isEmpty
            ? fleetHome.appendingPathComponent("owner-chat.jsonl")
            : URL(fileURLWithPath: rawChat)

        let fleetTable = fleetHome.appendingPathComponent("fleet-table.json")

        let defaultPort = Self.defaultBoardPort(in: scriptsDir)
        let port: Int
        if let rawPort = env["FLEET_BOARD_PORT"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !rawPort.isEmpty,
           let parsed = Int(rawPort),
           parsed >= 0 && parsed <= 65535 { // 非端口
            port = parsed
        } else {
            port = defaultPort
        }

        let tmuxPath = try resolveTmux(env)
        let rawSock = (env["FLEET_TMUX_SOCKET"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let tmuxSocket = rawSock.isEmpty ? nil : rawSock
        let boardDemo = (env["FLEET_BOARD_DEMO"]?.trimmingCharacters(in: .whitespacesAndNewlines) == "1")
        let rawWait = (env["FLEET_SEND_WAIT"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let sendWait = rawWait.isEmpty ? nil : rawWait
        let rawTimeout = (env["FLEET_DELIVERY_TIMEOUT"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let deliveryTimeout = rawTimeout.isEmpty ? nil : rawTimeout

        return FleetEnv(
            fleetHome: fleetHome,
            scriptsDir: scriptsDir,
            askInbox: askInbox,
            ownerChat: ownerChat,
            fleetTable: fleetTable,
            boardPort: port,
            tmuxPath: tmuxPath,
            tmuxSocket: tmuxSocket,
            boardDemo: boardDemo,
            sendWait: sendWait,
            deliveryTimeout: deliveryTimeout
        )
    }

    public static func defaultBoardPort(in scriptsDir: URL) -> Int {
        let config = scriptsDir.appendingPathComponent("fleet-board/default-port")
        guard let raw = try? String(contentsOf: config, encoding: .utf8),
              let port = Int(raw.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...65535).contains(port) else { return 0 }
        return port
    }

    private static func resolveTmux(_ env: [String: String]) throws(FleetEnvError) -> String {
        let fm = FileManager.default
        if let explicit = env["FLEET_TMUX"]?.trimmingCharacters(in: .whitespacesAndNewlines), !explicit.isEmpty {
            if fm.isExecutableFile(atPath: explicit) {
                return explicit
            }
            throw .tmuxNotFound
        }

        let pathVar = env["PATH"] ?? ProcessInfo.processInfo.environment["PATH"] ?? ""
        for dir in pathVar.split(separator: ":").map(String.init) where !dir.isEmpty {
            let candidate = URL(fileURLWithPath: dir).appendingPathComponent("tmux").path
            if fm.isExecutableFile(atPath: candidate) {
                return candidate
            }
        }

        for fallback in ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"] {
            if fm.isExecutableFile(atPath: fallback) {
                return fallback
            }
        }

        throw .tmuxNotFound
    }
}
