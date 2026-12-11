import Foundation

/// 负责人点开谁、给谁发话的次数，只记在本机。成员栏照它排舰长。
/// 顺序一天只换一次：每天头一回排的时候，把到那时为止的次数定下来，当天用着用着不会跳。
public struct RailUsage: Codable, Equatable, Sendable {
    public var counts: [String: Int]
    /// 今天排顺序用的次数。
    public var frozen: [String: Int]
    /// frozen 是哪一天定下的（本机日历的年-月-日）。
    public var day: String

    public init(counts: [String: Int] = [:], frozen: [String: Int] = [:], day: String = "") {
        self.counts = counts
        self.frozen = frozen
        self.day = day
    }

    public mutating func record(_ key: String) {
        guard !key.isEmpty else { return }
        counts[key, default: 0] += 1
    }

    /// 今天排顺序用的次数。换了一天就重新定一次。
    public mutating func ranking(today: String) -> [String: Int] {
        if day != today {
            frozen = counts
            day = today
        }
        return frozen
    }

    public static func dayKey(_ date: Date, calendar: Calendar = .current) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}
