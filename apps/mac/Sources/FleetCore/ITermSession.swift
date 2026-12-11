import Foundation

public enum ITermSession {
    public static func isValid(_ session: String) -> Bool {
        session.range(of: #"^[A-Za-z0-9][A-Za-z0-9_-]*\z"#, options: .regularExpression) != nil
    }

    public enum FocusResult: Equatable, Sendable {
        case focused
        case failed(String)
    }

    public static func focus(_ env: FleetEnv, session: String) async -> FocusResult {
        guard isValid(session) else { return .failed("缺少有效的 iTerm2 会话号") }
        return await Task.detached(priority: .userInitiated) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            proc.arguments = ["python3", env.scriptsDir.appendingPathComponent("fleet-import.py").path, "focus", session]
            var environment = env.scriptEnvironment
            environment["PATH"] = AgentProgram.searchPaths(environment).joined(separator: ":")
            proc.environment = environment
            let output = Pipe()
            proc.standardOutput = output
            proc.standardError = output
            do {
                try proc.run()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                proc.waitUntilExit()
                if proc.terminationStatus == 0 { return FocusResult.focused }
                let detail = String(decoding: data, as: UTF8.self)
                    .split(whereSeparator: \.isNewline).last.map(String.init) ?? ""
                return .failed(detail.isEmpty ? "无法跳到原 iTerm2 标签" : detail)
            } catch {
                return .failed(error.localizedDescription)
            }
        }.value
    }
}
