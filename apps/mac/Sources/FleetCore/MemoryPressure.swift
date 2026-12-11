import Foundation

public struct MemoryMember: Equatable, Sendable {
    public let key: String
    public let name: String
    public let idle: Bool
    public let since: TimeInterval?
}

public enum MemoryLevel: Sendable { case normal, warning, critical }

public enum MemoryAdvice {
    public static var preference: String { fleetFeatures.memoryPressure.key }
    public static func enabled(in defaults: UserDefaults) -> Bool {
        fleetFeatures.memoryPressure.enabled(in: defaults)
    }
    public static let zh = "按 8、16、32 GB 内存，建议同时开的 Claude 成员最多 2、4、8 位，Codex 最多 4、8、10 位。混用时共享这份内存预算。"
    public static let en = "For 8, 16 and 32 GB Macs, start with at most 2, 4 and 8 Claude members or 4, 8 and 10 Codex members. Mixed fleets share the same budget."
}

public struct MemoryPressurePolicy {
    private var idleSince: [String: TimeInterval] = [:]
    private var members: [MemoryMember] = []
    private var unconfirmed = 0
    private var lastNotice: TimeInterval?
    private var announcedLevel: MemoryLevel?

    public init() {}

    public mutating func update(_ roster: [MemoryMember], unconfirmed: Int = 0, at wallTime: TimeInterval) {
        var current: [String: TimeInterval] = [:]
        for member in roster where member.idle {
            if let since = member.since, since > 0, since <= wallTime {
                current[member.key] = since
            } else {
                current[member.key] = idleSince[member.key] ?? wallTime
            }
        }
        idleSince = current
        members = roster
        self.unconfirmed = unconfirmed
    }

    /// System uptime controls throttling independently of adjustments to the wall clock.
    public mutating func notice(_ level: MemoryLevel, at uptime: TimeInterval,
                                enabled: Bool, language: String) -> String? {
        if case let .present(text) = decision(level, at: uptime, enabled: enabled, language: language) { return text }
        return nil
    }

    public enum Decision {
        case disabled, normal, ongoing, cooldown, present(String)
    }

    public mutating func decision(_ level: MemoryLevel, at uptime: TimeInterval,
                                  enabled: Bool, language: String) -> Decision {
        if !enabled || level != announcedLevel { announcedLevel = nil }
        guard enabled else { return .disabled }
        guard level != .normal else { return .normal }
        guard level != announcedLevel else { return .ongoing }
        if level == .warning, let lastNotice, uptime - lastNotice < 1800 { return .cooldown }
        announcedLevel = level
        lastNotice = uptime
        let candidates = members.filter(\.idle).sorted {
            let a = idleSince[$0.key]!, b = idleSince[$1.key]!
            return a == b ? $0.key < $1.key : a < b
        }.prefix(3).map(\.name)
        if language == "en" {
            let title = level == .critical ? "Critical memory pressure" : "Memory pressure"
            var text = "\(title): \(members.count) members open."
            if unconfirmed > 0 { text += " Status unknown for \(unconfirmed) more." }
            return .present(candidates.isEmpty ? text : text + " Close idle members first: " + candidates.joined(separator: ", ") + ".")
        }
        let title = level == .critical ? "内存非常紧张" : "内存紧张"
        var text = "\(title)：现在开着 \(members.count) 位成员"
        if unconfirmed > 0 { text += "，另有 \(unconfirmed) 位状态待确认" }
        return .present(candidates.isEmpty ? text + "。" : text + "，建议先关掉空闲的" + candidates.joined(separator: "、") + "。")
    }
}
