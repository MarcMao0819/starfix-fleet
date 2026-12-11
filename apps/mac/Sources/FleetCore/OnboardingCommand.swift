import Foundation

public struct OnboardingCommandError: Error, LocalizedError, Sendable {
    public let message: String
    public var errorDescription: String? { message }

    public init(_ message: String) { self.message = message }
}

struct OnboardingCommand: Sendable {
    let env: FleetEnv

    func run(_ script: String, _ arguments: [String], input: Data? = nil,
             accepted: Set<Int32> = [0], onProgress: (@Sendable (String) async -> Void)? = nil) async throws -> Data {
        try await Task.detached(priority: .userInitiated) {
            let files = FileManager.default
            let temp = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try files.createDirectory(at: temp, withIntermediateDirectories: false,
                                      attributes: [.posixPermissions: 0o700])
            defer { try? files.removeItem(at: temp) }

            let diagnostics = temp.appendingPathComponent("diagnostics")
            try Data().write(to: diagnostics)
            let stdout = Pipe()
            let stderr = try FileHandle(forWritingTo: diagnostics)
            defer { try? stderr.close() }

            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            proc.arguments = ["python3", env.scriptsDir.appendingPathComponent(script).path] + arguments
            var environment = env.scriptEnvironment
            environment["PATH"] = AgentProgram.searchPaths(environment).joined(separator: ":")
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            proc.environment = environment
            proc.standardOutput = stdout
            proc.standardError = stderr
            let source = temp.appendingPathComponent("input")
            try (input ?? Data()).write(to: source)
            let stdin = try FileHandle(forReadingFrom: source)
            defer { try? stdin.close() }
            proc.standardInput = stdin

            try proc.run()
            let data: Data
            let reader = stdout.fileHandleForReading
            if let onProgress {
                var pending = Data()
                var output = Data()
                let prefix = Data("PROGRESS ".utf8)
                while true {
                    let chunk = reader.availableData
                    if chunk.isEmpty { break }
                    pending.append(chunk)
                    while let newline = pending.firstIndex(of: 10) {
                        let line = pending[..<newline]
                        if line.starts(with: prefix) {
                            await onProgress(String(decoding: line.dropFirst(prefix.count), as: UTF8.self))
                        } else {
                            output.append(contentsOf: line)
                            output.append(10)
                        }
                        pending.removeSubrange(...newline)
                    }
                }
                output.append(pending)
                data = output
            } else {
                data = reader.readDataToEndOfFile()
            }
            proc.waitUntilExit()
            if accepted.contains(proc.terminationStatus), proc.terminationStatus == 0 || !data.isEmpty {
                return data
            }
            let detail = (try? String(contentsOf: diagnostics, encoding: .utf8))?
                .split(whereSeparator: \.isNewline).last.map(String.init)
            throw OnboardingCommandError(detail?.replacingOccurrences(of: "^ERR ", with: "",
                options: .regularExpression) ?? "操作没完成，请检查配置后再试。")
        }.value
    }
}
