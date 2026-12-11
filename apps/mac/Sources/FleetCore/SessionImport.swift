import Foundation

public enum SessionImportAction: String, Codable, Sendable {
    case resume, register, takeover, wait, desktop

    public var title: String {
        switch self {
        case .desktop: "登记桌面版会话"
        case .resume: "在 Starfix 里接着这段对话"
        case .register: "留在 iTerm2，Starfix 里也能看能说"
        case .takeover: "搬进 Starfix"
        case .wait: "等原会话关闭后再导入"
        }
    }

    public var help: String {
        switch self {
        case .desktop: "在原桌面窗口继续工作，Starfix 按会话号查看对话。"
        case .resume: "用原来的工作文件夹打开同一段对话。已有的聊天记录会保留。"
        case .register: "原来的 iTerm2 标签继续运行。Starfix 里可以查看状态、发消息，也可以跳回原标签。"
        case .takeover: "原标签里的程序会正常退出，Starfix 接着打开同一段对话。如果失败，会尝试在原标签恢复。"
        case .wait: "请先回到显示的程序里关闭这段对话。再回来重查，等状态变成「没开着」。"
        }
    }
}

public struct LocalAgentSession: Codable, Sendable {
    public var name: String
    public var role: Member.Role?
    public var captain: String?
    public var main: Bool?
    public var action: SessionImportAction?
    public let key: String?
    public let source: String?
    public let vendor: String?
    public let displayVendor: String?
    public let model: String?
    public let modelProvider: String?
    public let cwd: String?
    public var title: String?
    public let session: String?
    public let recordPath: String?
    public let entry: String?
    public let entryType: String?
    public let modified: Double?
    public let executionLocation: DesktopLocation?
    public let turns: Int?
    public let location: String?
    public let locationName: String?
    public let iterm: String?
    public let tabName: String?
    public let pid: Int?
    public let tty: String?
    public let started: String?
    public let live: Bool?
    public let foreground: Bool?
    public let processCount: Int?
    public let cmd: String?
    public let originalCmd: String?
    public let launch: [String]?
    public let args: [String]?
    public let envNames: [String]?
    public let envKnown: Bool?
    public let reason: String?
    public let moveReason: String?
    public let linkReason: String?
    public let sessionReason: String?
    public let legacyKey: String?
    public let legacyCaptain: String?

    public var id: String { [vendor, session ?? iterm, legacyKey].compactMap { $0 }.joined(separator: "|") }

    public var filterVendor: String? {
        if let source, source.hasSuffix("-desktop") { return source }
        let brand = displayVendor?.split(separator: " ").first?.lowercased()
        if vendor == "codex", brand == "glm" || brand == "minimax" { return brand }
        return vendor
    }

    public var entryName: String {
        switch entryType {
        case "desktop": "桌面程序"
        case "cli": "命令行"
        case "headless": "无界面运行"
        default: "来源未确认"
        }
    }

    public var stateLabel: String {
        switch location {
        case "closed": return "没开着"
        case "recent": return "刚刚有活动 · 位置未确认"
        case "unmatched": return "没找到对应会话"
        default:
            if let tabName, location == "iterm" { return "开在 iTerm2 · \(tabName)" }
            return locationName.map { "开在 \($0)" } ?? (live == true ? "开着" : "状态未确认")
        }
    }

    public var availableActions: [SessionImportAction] {
        switch action {
        case .register: moveReason == nil ? [.register, .takeover] : [.register]
        case .takeover: [.register, .takeover]
        case .desktop: [.desktop]
        case .resume: [.resume]
        default: []
        }
    }
}

public enum ImportCaptain: Hashable, Sendable {
    case existing(String)
    case selected(String)
}

public struct SessionImportDraft: Sendable {
    public var selected: Bool
    public var name: String
    public var role: Member.Role
    public var action: SessionImportAction
    public var captain: ImportCaptain?
    public var session: LocalAgentSession

    /// `joined`: iTerm2 sessions, lowercased, that are members already.
    public init(_ session: LocalAgentSession, joined: Set<String> = []) {
        name = session.name
        role = session.role ?? .captain
        action = session.availableActions.first ?? .wait
        // Open in iTerm2 and not a member yet: ticked, so one click on 导入 brings in what is running.
        selected = session.action == .register && !joined.contains(session.iterm?.lowercased() ?? "")
        self.session = session
    }

    public func issue(captains: Set<ImportCaptain>) -> String? {
        guard selected else { return nil }
        guard session.availableActions.contains(action) else {
            return session.reason ?? "这段对话目前还不能导入。"
        }
        guard NewMemberDraft.oneLine(name) else { return "请填一个一行以内的名字。" }
        if role == .deputy && !captains.contains(captain ?? .existing("")) { return "请选择副舰长的上级总舰长。" }
        if role == .crew && (captain == nil || !captains.contains(captain ?? .existing(""))) {
            return "请给舰员选择一位舰长。"
        }
        return nil
    }
}

public struct SessionImport: Sendable {
    let env: FleetEnv

    public init(_ env: FleetEnv) { self.env = env }

    public func scan(days: Int, table: URL?, linkITerm: Bool = false) async throws -> [LocalAgentSession] {
        let args = table.map { ["from-table", $0.path, "--sessions"] }
            ?? ["scan", "--sessions", "--days", String(days)]
        let rows: [LocalAgentSession] = try await run(args + (linkITerm ? ["--iterm-api"] : []))
        return try await plan(rows)
    }

    public func plan(_ rows: [LocalAgentSession]) async throws -> [LocalAgentSession] {
        let planned: [LocalAgentSession] = try await run(["plan", "-"], input: rows)
        guard planned.count == rows.count else { throw OnboardingCommandError("导入计划少了会话，请重新扫描。") }
        return zip(planned, rows).map { plan, row in
            var copy = plan
            copy.title = row.title
            return copy
        }
    }

    public func apply(_ row: LocalAgentSession, onProgress: @escaping @Sendable (String) async -> Void)
        async throws -> FleetImport.ApplyResult {
        let result: [FleetImport.ApplyResult] = try await run(["apply", "-", "--progress"], input: [row],
                                                              accepted: [0, 1], onProgress: onProgress)
        guard let first = result.first, result.count == 1 else {
            throw OnboardingCommandError("导入命令没返回这一行的结果，请先检查成员列表再重试。")
        }
        return first
    }

    private func run<T: Decodable>(
        _ args: [String], input: [LocalAgentSession]? = nil, accepted: Set<Int32> = [0],
        onProgress: (@Sendable (String) async -> Void)? = nil
    ) async throws -> T {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        let data = try input.map {
            try encoder.encode($0.map { var row = $0; row.title = nil; return row })
        }
        let output = try await OnboardingCommand(env: env).run(
            "fleet-import.py", args + ["--json"], input: data, accepted: accepted, onProgress: onProgress
        )
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(T.self, from: output)
    }
}
