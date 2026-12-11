import Foundation

public struct IdleMember: Equatable, Sendable {
    public var key: String
    public var name: String

    public init(key: String, name: String) {
        self.key = key
        self.name = name
    }
}

public enum SessionLiveness {
    /// Members whose tmux session is not in `liveSessions`. Other backends are left out of this list.
    public static func idleMembers(in table: FleetTable, liveSessions: Set<String>) -> [IdleMember] {
        table.members.compactMap { member in
            guard member.backend == "tmux" else { return nil }
            guard !liveSessions.contains(member.tmuxSession) else { return nil }
            return IdleMember(key: member.key, name: member.name)
        }
    }

    public static func parseSessionNames(_ output: String) -> Set<String> {
        Set(
            output.split(whereSeparator: \.isNewline)
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
        )
    }
}
