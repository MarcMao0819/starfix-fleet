import Darwin
import Foundation
import FleetCore

enum DependencyProbe {
    static func run(home: String = HomeDirectory.current()) -> DependencyReport {
        let shellPaths = DependencyCheck.parseShellTable(loginShellOutput(home: home))
        var filePaths: [String: String] = [:]
        for name in DependencyCheck.toolOrder {
            if let path = DependencyCheck.commonPaths(for: name, home: home).first(where: {
                FileManager.default.isExecutableFile(atPath: $0)
            }) {
                filePaths[name] = path
            }
        }
        return DependencyCheck.evaluate(shellPaths: shellPaths, filePaths: filePaths)
    }

    private static func loginShell() -> String {
        if let shell = ProcessInfo.processInfo.environment["SHELL"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !shell.isEmpty,
           FileManager.default.isExecutableFile(atPath: shell) {
            return shell
        }
        if let pw = getpwuid(getuid()), let pointer = pw.pointee.pw_shell {
            let shell = String(cString: pointer)
            if FileManager.default.isExecutableFile(atPath: shell) {
                return shell
            }
        }
        return "/bin/zsh"
    }

    private static func loginShellOutput(home: String) -> String {
        let shell = loginShell()
        guard FileManager.default.isExecutableFile(atPath: shell) else { return "" }
        let script = """
        unset HISTFILE
        HISTFILE=/dev/null
        for t in tmux python3 claude codex cursor-agent agy opencode; do
          p=$(command -v "$t" 2>/dev/null || true)
          printf '%s\\t%s\\n' "$t" "$p"
        done
        """
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: shell)
        proc.arguments = ["-lc", script]
        var environment = ProcessInfo.processInfo.environment
        environment["HOME"] = home
        environment["HISTFILE"] = "/dev/null"
        proc.environment = environment
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        do {
            try proc.run()
        } catch {
            return ""
        }
        let deadline = Date().addingTimeInterval(8)
        while proc.isRunning && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
        }
        if proc.isRunning {
            proc.terminate()
            proc.waitUntilExit()
            return ""
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: data, encoding: .utf8) ?? ""
    }
}
