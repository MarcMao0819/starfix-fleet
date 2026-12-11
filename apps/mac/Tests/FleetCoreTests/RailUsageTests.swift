import Foundation
import Testing
@testable import FleetCore

@Suite("成员栏按使用次数排")
struct RailUsageTests {
    private let members = [
        RailMember(key: "cap-a", name: "甲舰长", isCaptain: true),
        RailMember(key: "sec", name: "书记", isCaptain: false, isSecretary: true),
        RailMember(key: "main", name: "主舰长", isCaptain: true, isMain: true),
        RailMember(key: "cap-b", name: "乙舰长", isCaptain: true),
        RailMember(key: "crew-b", name: "乙的舰员", isCaptain: false, captainKey: "cap-b"),
    ]

    @Test func withoutCountsTheOrderStaysAsBefore() {
        #expect(RailRoster.visible(members).map(\.key) == ["sec", "main", "cap-a", "cap-b"])
    }

    @Test func secretaryStaysOnTopAndCaptainsFollowTheirCounts() {
        let usage = ["cap-a": 3, "cap-b": 1, "crew-b": 4, "sec": 0]
        // 乙舰长 1 次加名下舰员 4 次＝5，排过甲舰长的 3；主舰长 0 次排最后。
        #expect(RailRoster.visible(members, usage: usage).map(\.key) == ["sec", "cap-b", "cap-a", "main"])
        // 次数一样：主舰长在前，其余照清单。
        #expect(RailRoster.visible(members, usage: ["cap-a": 2, "cap-b": 2, "main": 2]).map(\.key)
                == ["sec", "main", "cap-a", "cap-b"])
    }

    @Test func theOrderChangesOncePerDay() throws {
        var usage = RailUsage()
        usage.record("cap-a")
        #expect(usage.ranking(today: "day-1") == ["cap-a": 1])
        usage.record("cap-b")
        usage.record("cap-b")
        usage.record("")
        #expect(usage.ranking(today: "day-1") == ["cap-a": 1], "same day: what was fixed in the morning")
        #expect(usage.ranking(today: "day-2") == ["cap-a": 1, "cap-b": 2])
        let saved = try JSONDecoder().decode(RailUsage.self, from: JSONEncoder().encode(usage))
        #expect(saved == usage)
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0) ?? .current
        #expect(RailUsage.dayKey(Date(timeIntervalSince1970: 86_400 * 3), calendar: calendar).count == 10)
    }
}
