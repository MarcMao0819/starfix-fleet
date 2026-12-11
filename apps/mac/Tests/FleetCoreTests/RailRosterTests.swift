import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("成员栏摆谁、舰员的事算在谁头上")
struct RailRosterTests {
    static func captain(_ key: String, main: Bool = false, status: RailStatus = .idle, asks: Int = 0) -> RailMember {
        RailMember(key: key, name: key, isCaptain: true, isMain: main, status: status, askCount: asks)
    }

    static func crew(_ key: String, of captain: String?, status: RailStatus = .idle, asks: Int = 0) -> RailMember {
        RailMember(key: key, name: key, isCaptain: false, captainKey: captain, status: status, askCount: asks)
    }

    static let fleet: [RailMember] = [
        captain("main", main: true), captain("prod"), captain("qa"),
        crew("a", of: "main", status: .working), crew("b", of: "main", status: .asking, asks: 1),
        crew("c", of: "prod", status: .blocked), crew("d", of: "prod", status: .receipt),
        crew("e", of: nil, status: .asking, asks: 2), crew("f", of: "gone", status: .blocked),
    ]

    @Test("栏里只摆舰长，顺序照清单；舰员再多、再要你也不进栏")
    func railShowsCaptainsOnly() {
        #expect(RailRoster.visible(Self.fleet).map(\.key) == ["main", "prod", "qa"])
        let single = [Self.captain("main", main: true), Self.crew("a", of: "main", status: .asking, asks: 1)]
        #expect(RailRoster.visible(single).map(\.key) == ["main"])
    }

    @Test("清单里一个舰长都没有：原样摆")
    func noCaptainsShowsEveryone() {
        let loose = [Self.crew("a", of: nil), Self.crew("b", of: nil)]
        #expect(RailRoster.visible(loose).map(\.key) == ["a", "b"])
    }

    @Test("舰员归谁：没写归谁、写的舰长不在清单里，都算主舰长的")
    func crewBelongsToItsCaptain() {
        let main = Self.fleet[0], prod = Self.fleet[1], qa = Self.fleet[2]
        #expect(RailRoster.crew(of: main, in: Self.fleet).map(\.key) == ["a", "b", "e", "f"])
        #expect(RailRoster.crew(of: prod, in: Self.fleet).map(\.key) == ["c", "d"])
        #expect(RailRoster.crew(of: qa, in: Self.fleet).isEmpty)
        #expect(RailRoster.captainKey(of: "c", in: Self.fleet) == "prod")
        #expect(RailRoster.captainKey(of: "e", in: Self.fleet) == "main")
        #expect(RailRoster.captainKey(of: "prod", in: Self.fleet) == "prod")
        #expect(RailRoster.captainKey(of: "nobody", in: Self.fleet) == nil)
    }

    @Test("舰员等你定的题数加到舰长头上；没人等你定但有人卡住，算卡住；都没有就没事")
    func crewNeedsRollUpToCaptain() {
        let main = Self.fleet[0], prod = Self.fleet[1], qa = Self.fleet[2]
        #expect(RailRoster.team(of: main, in: Self.fleet) == RailTeam(need: .asking, askCount: 3))
        #expect(RailRoster.team(of: prod, in: Self.fleet) == RailTeam(need: .blocked, askCount: 0))
        #expect(RailRoster.team(of: qa, in: Self.fleet) == RailTeam(need: nil, askCount: 0))
    }

    @Test("舰长自己等你定的题，和舰员的加在一起")
    func captainsOwnQuestionsCount() {
        let fleet = [Self.captain("main", main: true, status: .asking, asks: 2),
                     Self.crew("a", of: "main", status: .asking, asks: 1),
                     Self.crew("b", of: "main", status: .blocked)]
        #expect(RailRoster.team(of: fleet[0], in: fleet) == RailTeam(need: .asking, askCount: 3))
    }
}

@Suite("灵动岛这块屏画不画")
struct IslandDrawsTests {
    static func notch(_ width: CGFloat) -> IslandPlacement {
        IslandPlacement(hasNotch: true, notchWidth: width, notchHeight: 40, notchMidX: 756, minWidth: width + 20)
    }

    static let none = IslandPlacement(hasNotch: false, notchWidth: 0, notchHeight: 0, notchMidX: 720, minWidth: 0)

    @Test("自动：只有大刘海才画；本机量出来 59 宽的摄像头挖孔不画，没刘海的屏也不画")
    func autoDrawsOnlyOnAWideNotch() {
        #expect(IslandLayout.draws(setting: .auto, placement: Self.notch(200)))
        #expect(IslandLayout.draws(setting: .auto, placement: Self.notch(120)))
        #expect(!IslandLayout.draws(setting: .auto, placement: Self.notch(59)))
        #expect(!IslandLayout.draws(setting: .auto, placement: Self.none))
    }

    @Test("开和关不看屏幕")
    func onAndOffIgnoreTheScreen() {
        for placement in [Self.notch(200), Self.notch(59), Self.none] {
            #expect(IslandLayout.draws(setting: .on, placement: placement))
            #expect(!IslandLayout.draws(setting: .off, placement: placement))
        }
    }

    @Test("设置里存的字认得出来，认不出来的当自动")
    func settingParsesFromDefaults() {
        #expect(IslandSetting(rawValue: "on") == .on)
        #expect(IslandSetting(rawValue: "off") == .off)
        #expect(IslandSetting(rawValue: "auto") == .auto)
        #expect(IslandSetting(rawValue: "") == nil)
    }
}
