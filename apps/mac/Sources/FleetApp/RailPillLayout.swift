import AppKit
import FleetCore

/// Pill measurements used by both the rail engine and its SwiftUI content.
struct RailPillLayout: Equatable {
    static let levelStep: CGFloat = 32
    let height, avatar, fontSize, spacing, endPadding: CGFloat
    let semibold: Bool

    static func depth(of member: RailMember, hasDeputies: Bool, parent: RailMember?) -> Int {
        guard hasDeputies else { return 0 }
        if member.isDeputy { return 1 }
        if member.isCaptain || member.isSecretary { return 0 }
        return parent?.isDeputy == true ? 2 : 1
    }

    init(_ member: RailMember) {
        if member.isDeputy {
            (height, avatar, fontSize, spacing, endPadding, semibold) = (36, 28, 12.5, 9, 14, false)
        } else if member.isCaptain {
            (height, avatar, fontSize, spacing, endPadding, semibold) = (40, 32, 13, 10, 15, true)
        } else {
            (height, avatar, fontSize, spacing, endPadding, semibold) = (32, 24, 12, 8, 12, false)
        }
    }
}
