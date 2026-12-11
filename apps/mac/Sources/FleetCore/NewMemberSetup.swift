import Foundation

public enum AgentProgram: String, CaseIterable, Sendable {
    case claude, codex
    case cursor = "cursor-agent"
    case agy, opencode

    public static func searchPaths(_ environment: [String: String]) -> [String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let process = (environment["PATH"] ?? "").split(separator: ":").map(String.init)
        return process + ["\(home)/.local/bin", "\(home)/.cargo/bin", "\(home)/.opencode/bin",
                          "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    }

    public static func installed() -> [(program: Self, path: String)] {
        let paths = searchPaths(ProcessInfo.processInfo.environment)
        let files = FileManager.default
        return allCases.compactMap { program in
            let candidates = paths.map { "\($0)/\(program.rawValue)" }
                + DependencyCheck.commonPaths(for: program.rawValue, home: files.homeDirectoryForCurrentUser.path)
            return candidates
                .first { path in
                    var isDirectory: ObjCBool = false
                    return files.fileExists(atPath: path, isDirectory: &isDirectory)
                        && !isDirectory.boolValue && files.isExecutableFile(atPath: path)
                }
                .map { (program, $0) }
        }
    }

    public func launchCommand(path: String? = nil) -> String {
        let executable = path ?? rawValue
        guard executable.range(of: #"^[a-zA-Z0-9/._-]+$"#, options: .regularExpression) == nil else {
            return executable
        }
        return "'" + executable.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}

public struct NewMemberDraft: Sendable {
    public var name = ""
    public var program: AgentProgram?
    public var folder: URL?
    public var brief = ""
    public var role: Member.Role = .captain
    public var captain: String?
    public var command = ""
    public var main = false
    public var envFile: URL?

    public init() {}

    public static func key(name: String, used: Set<String>) -> String {
        let latin = name.applyingTransform(.toLatin, reverse: false) ?? name
        let normalized = latin.folding(options: [.diacriticInsensitive, .widthInsensitive],
                                       locale: Locale(identifier: "en_US_POSIX")).lowercased()
        let trimmed = normalized.replacingOccurrences(of: "[^a-z0-9]+", with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        let base = trimmed.isEmpty ? "member" : String(trimmed.prefix(48)).trimmingCharacters(
            in: CharacterSet(charactersIn: "-"))
        var candidate = base
        var suffix = 2
        while used.contains(candidate) {
            candidate = "\(base)-\(suffix)"
            suffix += 1
        }
        return candidate
    }

    public func issue(captains: Set<String>, desktop: Bool = false) -> String? {
        if role == .deputy && captains.isEmpty { return "请先创建一位总舰长，再为其添加副舰长。" }
        if role == .deputy {
            guard let captain, !captain.isEmpty, captains.contains(captain) else { return "请选择副舰长的上级总舰长。" }
        }
        if !desktop && program == nil { return "先安装一个对话程序，再回来创建。" }
        if !Self.oneLine(name) { return "请给这位成员填一个名字。" }
        if desktop && folder == nil { return "请选择桌面版对话使用的工作文件夹。" }
        if (!desktop || !brief.isEmpty) && !Self.oneLine(brief) { return "请用一句话写下它要负责的事。" }
        if !desktop && !Self.oneLine(command) { return "启动命令空着或包含换行。请在「高级」里检查。" }
        if role == .crew && (captain == nil || !captains.contains(captain ?? "")) {
            return "请选一位负责安排这位舰员的舰长。"
        }
        return nil
    }

    var registrationRoleArguments: [String] {
        var args = ["--role=\(role.rawValue)"]
        if role.hasParent, let captain { args.append("--captain=\(captain)") }
        return args
    }

    public static func oneLine(_ text: String) -> Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && text.unicodeScalars.allSatisfy { !CharacterSet.controlCharacters.contains($0) }
    }
}

public enum NewMemberStep: String, CaseIterable, Sendable {
    case register, launch, ready, welcome, finish

    public var label: String {
        switch self {
        case .register: "登记成员"
        case .launch: "打开会话"
        case .ready: "等程序准备好"
        case .welcome: "发送上任第一句话"
        case .finish: "完成创建"
        }
    }
}

@MainActor
public final class NewMemberProgress {
    public private(set) var next: NewMemberStep? = .register
    public private(set) var failure: String?
    public private(set) var busy = false
    public private(set) var undone = false
    public private(set) var uncertain = false
    private let run: (NewMemberStep) async throws -> Bool
    private let undo: () async throws -> Void

    /// The executor returns false if a message may already have been submitted.
    public init(run: @escaping (NewMemberStep) async throws -> Bool, undo: @escaping () async throws -> Void) {
        self.run = run
        self.undo = undo
    }

    public func advance(onChange: () -> Void) async {
        guard !busy, !undone, !uncertain else { return }
        busy = true
        failure = nil
        defer { busy = false; onChange() }
        while let step = next {
            onChange()
            do {
                guard try await run(step) else {
                    uncertain = true
                    failure = "无法确认第一句话是否已送达。可以打开终端核对，再完成创建或撤销。"
                    return
                }
                next = NewMemberStep.allCases.drop(while: { $0 != step }).dropFirst().first
            } catch {
                failure = error.localizedDescription
                return
            }
        }
    }

    public func confirmWelcome(onChange: () -> Void) async {
        guard uncertain else { return }
        uncertain = false
        next = .finish
        await advance(onChange: onChange)
    }

    public func retryUnsentWelcome(onChange: () -> Void) async {
        guard uncertain else { return }
        uncertain = false
        await advance(onChange: onChange)
    }

    public func cancel(onChange: () -> Void) async {
        guard !busy, !undone, next != nil else { return }
        busy = true
        onChange()
        defer { busy = false; onChange() }
        do {
            try await undo()
            undone = true
            failure = nil
        } catch {
            failure = "撤销没完成。\(error.localizedDescription) 再点一次「撤销」可以重试。"
        }
    }
}

public struct NewMemberSetup: Sendable {
    private let env: FleetEnv
    public let key: String
    private let token: String
    private let draft: NewMemberDraft
    private let folder: URL
    private let captainName: String?

    public init(env: FleetEnv, key: String, draft: NewMemberDraft, captainName: String?) {
        self.env = env
        self.key = key
        self.token = UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "")
        self.draft = draft
        self.folder = draft.folder ?? env.fleetHome.appendingPathComponent(draft.role.workspaceDirectory).appendingPathComponent(key)
        self.captainName = captainName
    }

    @MainActor
    public func progress() -> NewMemberProgress {
        NewMemberProgress(run: { try await run($0.rawValue) }, undo: { _ = try await run("undo") })
    }

    private func run(_ step: String) async throws -> Bool {
        guard let program = draft.program else { throw OnboardingCommandError("没有选择对话程序。") }
        var args = [step, "--key=\(key)", "--token=\(token)", "--vendor=\(program.rawValue)"]
        var input: Data?
        if step == "register" {
            let name = draft.name.trimmingCharacters(in: .whitespaces)
            args += ["--name=\(name)", "--command=\(draft.command)", "--cwd=\(folder.path)",
                     "--brief=\(draft.brief)"] + draft.registrationRoleArguments
            if draft.folder == nil { args.append("--default-folder") }
            if let file = draft.envFile { args.append("--env-file=\(file.path)") }
            _ = try welcome()
        }
        if step == "welcome" { input = try Data(welcome().utf8) }
        if step == "finish" && draft.main && draft.role == .captain { args.append("--main") }
        let output = try await OnboardingCommand(env: env).run("fleet-create-session.py", args, input: input)
        return String(decoding: output, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) != "UNCERTAIN"
    }

    func welcome(english: Bool = Locale.preferredLanguages.first?.hasPrefix("en") == true) throws -> String {
        let skill = env.scriptsDir.deletingLastPathComponent().appendingPathComponent("skill")
        let template = skill.appendingPathComponent(english ? "onboarding-first-message.en.md" : "onboarding-first-message.md")
        let playbook = skill.appendingPathComponent(english ? "SKILL.en.md" : "SKILL.md")
        guard FileManager.default.isReadableFile(atPath: playbook.path),
              let text = try? String(contentsOf: template, encoding: .utf8) else {
            throw OnboardingCommandError("找不到上任指南。请检查 Starfix 的 skill 文件夹是否完整。")
        }
        let role: String
        switch draft.role {
        case .deputy: role = english ? "Deputy" : "副舰长"
        case .captain: role = english ? "captain" : "舰长"
        case .secretary: role = english ? "Secretary" : "书记"
        case .crew: role = english ? "crew agent" : "舰员"
        }
        func shellQuote(_ value: String) -> String {
            "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
        }
        let home = shellQuote(env.fleetHome.path)
        let memberScript = shellQuote(env.scriptsDir.appendingPathComponent("fleet-member.py").path)
        let base = "FLEET_HOME=\(home) python3 \(memberScript)"
        var join = "\(base) join --role \(draft.role.rawValue) --name \(shellQuote(draft.name.trimmingCharacters(in: .whitespaces)))"
        if draft.role.hasParent {
            let parent = draft.role == .deputy ? draft.captain : (captainName ?? draft.captain)
            join += " --captain \(shellQuote(parent ?? "—"))"
        }
        if draft.role == .captain && draft.main { join += " --main" }
        let relayScript = shellQuote(env.scriptsDir.appendingPathComponent("relay/local-say.py").path)
        let replyText = english ? "<your reply>" : "<你的回复>"
        let reply = "FLEET_HOME=\(home) python3 \(relayScript) --from \(shellQuote(draft.name)) --to '负责人' \(shellQuote(replyText))"
        let checkinText = english ? "\(draft.name) is ready and reading the onboarding guide" : "\(draft.name) 已就位，开始读上任指南"
        let checkin = "FLEET_HOME=\(home) python3 \(relayScript) --from \(shellQuote(draft.name)) --to '负责人' \(shellQuote(checkinText))"
        let values = ["role": role, "name": draft.name, "brief": draft.brief, "skill": playbook.path,
                      "scripts": env.scriptsDir.path, "home": env.fleetHome.path, "key": key,
                      "captain": captainName ?? "—", "join": join, "list": "\(base) list", "reply": reply,
                      "checkin": checkin]
        let pattern = /\{\{([a-z]+)\}\}/
        // Same rule as the board: a member never receives a raw placeholder or a stray brace.
        let unfilled = OnboardingCommandError("欢迎话模板里有填不上的占位，没有发出。请检查 Starfix 的 skill 文件夹是否完整。")
        let rest = text.replacing(pattern, with: "")
        guard !rest.contains("{"), !rest.contains("}") else { throw unfilled }
        return try text.replacing(pattern) { match in
            guard let value = values[String(match.1)] else { throw unfilled }
            return value
        }
    }
}
