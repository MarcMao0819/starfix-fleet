import Foundation

public enum CodeSignature {
    /// 用正在运行的这份的设计要求去验新包。同一张证书才算通过。
    public static func matches(candidate: URL, reference: URL) -> Bool {
        guard let requirement = designatedRequirement(of: reference), !requirement.isEmpty else {
            return false
        }
        let (status, _) = run(["--verify", "--deep", "--strict", "-R", "=\(requirement)", candidate.path])
        return status == 0
    }

    static func designatedRequirement(of bundle: URL) -> String? {
        let (_, text) = run(["-d", "-r-", bundle.path])
        let prefix = "designated => "
        for line in text.split(separator: "\n") {
            let raw = String(line).trimmingCharacters(in: .whitespaces)
            if raw.hasPrefix(prefix) {
                let requirement = String(raw.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces)
                return requirement.isEmpty ? nil : requirement
            }
        }
        return nil
    }

    static func runProcess(executableURL: URL, arguments: [String]) -> (Int32, String) {
        let proc = Process()
        proc.executableURL = executableURL
        proc.arguments = arguments
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = out
        do {
            try proc.run()
        } catch {
            return (1, "")
        }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        let text = String(data: data, encoding: .utf8) ?? ""
        return (proc.terminationStatus, text)
    }

    private static func run(_ arguments: [String]) -> (Int32, String) {
        runProcess(executableURL: URL(fileURLWithPath: "/usr/bin/codesign"), arguments: arguments)
    }
}
