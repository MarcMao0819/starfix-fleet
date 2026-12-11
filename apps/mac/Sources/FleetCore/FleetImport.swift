import Foundation

public struct FleetImport: Sendable {
    public enum Action: String, Codable, Sendable {
        case register
        case takeover
    }

    public struct Candidate: Codable, Equatable, Sendable {
        public var name: String
        public let vendor: String?
        public let iterm: String?
        public let tabName: String?
        public let cwd: String?
        public let session: String?
        public let sessionReason: String?
        public let originalCmd: String?
        public let cmd: String?
        public let pid: Int?
        public let started: String?
        public let launch: [String]?
        public let args: [String]?
        public let envNames: [String]?
        public let envKnown: Bool?
        public let live: Bool?
        public let foreground: Bool?
        public let processCount: Int?
        public let legacySession: String?
        public let key: String?
        public let reason: String?
        public var role: Member.Role?
        public var action: Action?
        public var captain: String?
        public var envFile: String?
        public var environmentReviewed: Bool?
    }

    public struct ApplyResult: Codable, Equatable, Sendable {
        public enum Status: String, Codable, Sendable {
            case ok = "OK"
            case skip = "SKIP"
            case error = "ERR"
        }

        public let status: Status
        public let key: String
        public let reason: String
    }

    public struct CommandError: Error, Equatable, Sendable, LocalizedError {
        public let message: String
        public var errorDescription: String? { message }
    }

    private let env: FleetEnv

    public init(_ env: FleetEnv) {
        self.env = env
    }

    public func scan() async throws -> [Candidate] {
        try await execute(["scan"])
    }

    public func fromTable(_ table: URL) async throws -> [Candidate] {
        try await execute(["from-table", table.path])
    }

    public func plan(_ candidates: [Candidate]) async throws -> [Candidate] {
        try await execute(["plan"], input: candidates)
    }

    public func apply(_ plan: [Candidate], dryRun: Bool = false) async throws -> [ApplyResult] {
        let results: [ApplyResult] = try await execute(["apply"], input: plan,
                                                      options: dryRun ? ["--dry-run"] : [],
                                                      reportRowErrors: true)
        guard results.count == plan.count else {
            throw CommandError(message: "导入结果缺少成员")
        }
        return results
    }

    private func execute<Result: Decodable & Sendable>(
        _ args: [String], input: [Candidate]? = nil, options: [String] = [],
        reportRowErrors: Bool = false
    ) async throws -> Result {
        try await Task.detached(priority: .userInitiated) {
            let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: false,
                                                    attributes: [.posixPermissions: 0o700])
            defer { try? FileManager.default.removeItem(at: temp) }
            var arguments = args
            if let input {
                let inputFile = temp.appendingPathComponent("input.json")
                let encoder = JSONEncoder()
                encoder.keyEncodingStrategy = .convertToSnakeCase
                try encoder.encode(input).write(to: inputFile, options: .atomic)
                arguments.append(inputFile.path)
            }

            let diagnostics = temp.appendingPathComponent("stderr")
            try Data().write(to: diagnostics)
            let errorHandle = try FileHandle(forWritingTo: diagnostics)
            defer { try? errorHandle.close() }
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            proc.arguments = ["python3", env.scriptsDir.appendingPathComponent("fleet-import.py").path]
                + arguments + options + ["--json"]
            proc.environment = env.scriptEnvironment
            let stdout = Pipe()
            proc.standardOutput = stdout
            proc.standardError = errorHandle
            try proc.run()
            let data = stdout.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()

            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            if proc.terminationStatus == 0 || (reportRowErrors && proc.terminationStatus == 1),
               let result = try? decoder.decode(Result.self, from: data) {
                return result
            }
            let detail = (try? String(contentsOf: diagnostics, encoding: .utf8))?
                .split(whereSeparator: \.isNewline).last.map(String.init)
            throw CommandError(message: detail ?? "导入命令返回无法解析的结果（退出码 \(proc.terminationStatus)）")
        }.value
    }
}
