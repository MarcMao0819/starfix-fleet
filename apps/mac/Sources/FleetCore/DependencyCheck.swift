import Foundation

public struct ToolStatus: Equatable, Sendable {
    public var name: String
    public var found: Bool
    public var path: String?

    public init(name: String, found: Bool, path: String?) {
        self.name = name
        self.found = found
        self.path = path
    }
}

public struct DependencyReport: Equatable, Sendable {
    public var tools: [ToolStatus]
    public var canContinue: Bool

    public init(tools: [ToolStatus], canContinue: Bool) {
        self.tools = tools
        self.canContinue = canContinue
    }

    public func status(_ name: String) -> ToolStatus? {
        tools.first { $0.name == name }
    }
}

public enum DependencyCheck {
    public static let toolOrder = ["tmux", "python3", "claude", "codex", "cursor-agent", "agy", "opencode"]
    public static let agents = ["claude", "codex", "cursor-agent", "agy", "opencode"]

    public static func purpose(of name: String) -> String {
        switch name {
        case "tmux":
            return "用来在后台保持舰长和舰员的会话，关掉窗口也不会中断。"
        case "python3":
            return "用来跑看板和舰队脚本。"
        case "claude", "codex", "cursor-agent", "agy", "opencode":
            return "可以当舰长或舰员的一种程序。有一个就能继续。"
        default:
            return ""
        }
    }

    public static func installCommand(for name: String) -> String {
        switch name {
        case "tmux":
            return "brew install tmux"
        case "python3":
            return "brew install python"
        case "claude":
            return "curl -fsSL https://claude.ai/install.sh | bash"
        case "codex":
            return "npm install -g @openai/codex"
        case "cursor-agent":
            return "curl https://cursor.com/install -fsS | bash"
        case "agy":
            return "brew install --cask antigravity-cli"
        case "opencode":
            return "curl -fsSL https://opencode.ai/install | bash"
        default:
            return ""
        }
    }

    public static func commonPaths(for name: String, home: String) -> [String] {
        let root = URL(fileURLWithPath: home)
        switch name {
        case "tmux":
            return ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"]
        case "python3":
            return ["/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"]
        case "claude":
            return [root.appendingPathComponent(".local/bin/claude").path, "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
        case "codex":
            return [
                root.appendingPathComponent(".codex/bin/codex").path,
                root.appendingPathComponent(".local/bin/codex").path,
                "/opt/homebrew/bin/codex",
            ]
        case "cursor-agent":
            return [root.appendingPathComponent(".local/bin/cursor-agent").path, "/opt/homebrew/bin/cursor-agent"]
        case "agy":
            return [root.appendingPathComponent(".local/bin/agy").path, "/opt/homebrew/bin/agy"]
        case "opencode":
            return [
                root.appendingPathComponent(".opencode/bin/opencode").path,
                root.appendingPathComponent(".local/bin/opencode").path,
                "/opt/homebrew/bin/opencode",
            ]
        default:
            return []
        }
    }

    /// Shell hits win. File hits fill whatever the login shell did not see.
    public static func evaluate(shellPaths: [String: String], filePaths: [String: String]) -> DependencyReport {
        let tools = toolOrder.map { name -> ToolStatus in
            if let path = nonempty(shellPaths[name]) {
                return ToolStatus(name: name, found: true, path: path)
            }
            if let path = nonempty(filePaths[name]) {
                return ToolStatus(name: name, found: true, path: path)
            }
            return ToolStatus(name: name, found: false, path: nil)
        }
        let found = Set(tools.filter(\.found).map(\.name))
        let canContinue = found.contains("tmux") && found.contains("python3") && !found.isDisjoint(with: agents)
        return DependencyReport(tools: tools, canContinue: canContinue)
    }

    public static func parseShellTable(_ output: String) -> [String: String] {
        var result: [String: String] = [:]
        for line in output.split(whereSeparator: \.isNewline) {
            let parts = line.split(separator: "\t", maxSplits: 1, omittingEmptySubsequences: false)
            guard parts.count == 2 else { continue }
            let name = String(parts[0]).trimmingCharacters(in: .whitespacesAndNewlines)
            let path = String(parts[1]).trimmingCharacters(in: .whitespacesAndNewlines)
            if !name.isEmpty && !path.isEmpty {
                result[name] = path
            }
        }
        return result
    }

    private static func nonempty(_ value: String?) -> String? {
        let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}
