import Foundation

public enum ApplyWatch {
    public static func isRunning() -> Bool {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
        proc.arguments = ["-f", "ask-inbox-apply.sh"]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            let data = outPipe.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            guard proc.terminationStatus == 0 else { return false }
            let out = (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return !out.isEmpty
        } catch {
            return false
        }
    }

    public static func isRunningAsync() async -> Bool {
        await Task.detached(priority: .utility) {
            isRunning()
        }.value
    }
}
