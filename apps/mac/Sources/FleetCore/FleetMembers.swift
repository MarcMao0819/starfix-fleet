import Foundation

public enum FleetMemberSource: Equatable, Sendable {
    case command(String)
    case attach(String)
    case desktop(String)
}

public struct FleetMemberError: Error, Equatable, Sendable, LocalizedError {
    public let message: String

    public var errorDescription: String? { message }
}

public struct FleetMembers: Sendable {
    private let env: FleetEnv

    public init(_ env: FleetEnv) {
        self.env = env
    }

    /// A session startup or brief delivery error can occur after the row is saved.
    public func add(
        key: String, name: String, role: Member.Role, captain: String? = nil,
        source: FleetMemberSource, cwd: String? = nil, brief: String? = nil,
        main: Bool = false, start: Bool = false
    ) async throws {
        var args = ["add", "--key=\(key)", "--name=\(name)", "--role=\(role.rawValue)"]
        switch source {
        case .command(let command): args.append("--cmd=\(command)")
        case .attach(let session): args.append("--attach=\(session)")
        case .desktop(let vendor): args.append("--desktop=\(vendor)")
        }
        if let captain { args.append("--captain=\(captain)") }
        if let cwd { args.append("--cwd=\(cwd)") }
        if let brief { args.append("--brief=\(brief)") }
        if main { args.append("--main") }
        if start { args.append("--start") }
        try await mutate(args, expected: "OK add \(key)")
    }

    public func remove(_ key: String, stop: Bool = false) async throws {
        let args = stop ? ["remove", "--stop", "--", key] : ["remove", "--", key]
        try await mutate(args, expected: "OK remove \(key)")
    }

    public func setAutoHandoff(_ key: String, on: Bool) async throws {
        let value = on ? "on" : "off"
        try await mutate(["set", "--auto-handoff", value, "--", key], expected: "OK set \(key)")
    }

    public func setHandoffPercent(_ key: String, percent: Int?) async throws {
        let value = percent.map(String.init) ?? "clear"
        try await mutate(["set", "--handoff-percent", value, "--", key], expected: "OK set \(key)")
    }

    public func setTeamHandoffPercent(_ percent: Int?) async throws {
        let value = percent.map(String.init) ?? "clear"
        try await mutate(["set", "--team-handoff-percent", value], expected: "OK set team")
    }

    public func setRole(_ key: String, role: Member.Role) async throws {
        try await mutate(["set", "--role", role.rawValue, "--", key], expected: "OK set \(key)")
    }

    /// The folder must already exist; its absolute path is what gets stored.
    public func setCwd(_ key: String, cwd: String) async throws {
        try await mutate(["set", "--cwd", cwd, "--", key], expected: "OK set \(key)")
    }

    public struct Desktop: Decodable, Sendable {
        public let id: String
        public let name: String
    }

    public func desktops() async throws -> [Desktop] {
        try await JSONDecoder().decode([Desktop].self, from: run(["desktops"]))
    }

    public func list() async throws -> FleetTable {
        let output = try await run(["list", "--json"])
        do {
            return try FleetTable.decode(output)
        } catch {
            throw FleetMemberError(message: "无法读取成员清单：\(error.localizedDescription)")
        }
    }

    /// Retain the returned observation for as long as changes are needed.
    /// Changes can be coalesced. Reload the table from the callback on the background queue.
    public func watch(onChange: @escaping @Sendable () -> Void) throws -> FleetTableWatch {
        try FleetTableWatch(file: env.fleetTable, onChange: onChange)
    }

    private func mutate(_ args: [String], expected: String) async throws {
        let output = try await run(args)
        guard String(decoding: output, as: UTF8.self).trimmingCharacters(in: .newlines) == expected else {
            throw FleetMemberError(message: "登记命令返回了无法识别的结果")
        }
    }

    private func run(_ args: [String]) async throws -> Data {
        try await Task.detached(priority: .userInitiated) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            proc.arguments = ["python3", env.scriptsDir.appendingPathComponent("fleet-member.py").path] + args
            proc.environment = env.scriptEnvironment
            let output = Pipe()
            proc.standardOutput = output
            proc.standardError = output
            do {
                try proc.run()
            } catch {
                throw FleetMemberError(message: error.localizedDescription)
            }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            if proc.terminationStatus == 0 { return data }

            let message = String(decoding: data, as: UTF8.self)
                .split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
            let detail = message.hasPrefix("ERR ") ? String(message.dropFirst(4)) : message
            throw FleetMemberError(message: detail.isEmpty ? "登记命令失败（退出码 \(proc.terminationStatus)）" : detail)
        }.value
    }
}
