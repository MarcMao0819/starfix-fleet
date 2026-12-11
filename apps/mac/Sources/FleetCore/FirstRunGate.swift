import Foundation

public enum FirstRunStep: Int, Equatable, Sendable, CaseIterable {
    case intro
    case machine
    case folder
    case choice
}

public enum FirstRunGate {
    public static func canAdvance(from step: FirstRunStep, dependenciesCanContinue: Bool, folderPath: String) -> Bool {
        switch step {
        case .intro:
            return true
        case .machine:
            return dependenciesCanContinue
        case .folder:
            return !folderPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .choice:
            return false
        }
    }
}
