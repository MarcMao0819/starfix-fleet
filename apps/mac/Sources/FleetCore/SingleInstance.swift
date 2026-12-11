import Foundation

public enum InstanceChoice: Equatable, Sendable {
    case run
    case activateExisting(pid: Int32)
}

public enum SingleInstance {
    public static func choose(myPID: Int32, peerPIDs: [Int32], smoke: Bool) -> InstanceChoice {
        if smoke {
            return .run
        }
        let others = peerPIDs.filter { $0 != myPID }.sorted()
        if let existing = others.first {
            return .activateExisting(pid: existing)
        }
        return .run
    }
}
