import Foundation
import Testing
@testable import FleetCore

struct MemoryPressureTests {
    @Test func warningCooldownAndCriticalEscalation() {
        var policy = MemoryPressurePolicy()
        func event(_ level: MemoryLevel, _ second: Double) -> String? {
            policy.notice(level, at: second, enabled: true, language: "zh")
        }
        #expect(event(.normal, 0) == nil)
        #expect(event(.warning, 1) != nil)
        #expect(event(.normal, 2) == nil)
        #expect(event(.warning, 1800) == nil)
        #expect(event(.warning, 1801) != nil)
        #expect(event(.critical, 1802)?.contains("非常紧张") == true)
        #expect(event(.critical, 1803) == nil)
        #expect(event(.warning, 1804) == nil)
        #expect(event(.critical, 1805) != nil)
    }

    @Test func sortsIdleMembersAndRemovesClosedOrBusyCandidates() {
        var policy = MemoryPressurePolicy()
        func idle(_ name: String, since: Double? = nil) -> MemoryMember {
            MemoryMember(key: name, name: name, idle: true, since: since)
        }
        let busy = MemoryMember(key: "busy", name: "Busy", idle: false, since: nil)
        policy.update([idle("A"), idle("gone"), busy], at: 100)
        policy.update([idle("B"), idle("A"), idle("C", since: 20), busy, idle("D", since: 30)], at: 120)
        let text = policy.notice(.warning, at: 1, enabled: true, language: "zh")
        #expect(text == "内存紧张：现在开着 5 位成员，建议先关掉空闲的C、D、A。")
        policy.update([busy], at: 150)
        #expect(policy.notice(.critical, at: 2, enabled: true, language: "zh") == "内存非常紧张：现在开着 1 位成员。")
    }

    @Test func defaultsAndDisabledEvents() throws {
        let name = "lowspec.tests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        #expect(MemoryAdvice.enabled(in: defaults))
        defaults.set(false, forKey: MemoryAdvice.preference)
        var policy = MemoryPressurePolicy()
        #expect(policy.notice(.warning, at: 1, enabled: MemoryAdvice.enabled(in: defaults), language: "en") == nil)
        #expect(policy.notice(.critical, at: 2, enabled: false, language: "en") == nil)
        #expect(policy.notice(.critical, at: 3, enabled: true, language: "en") != nil)
    }

    @Test func rosterRequiresLiveEvidenceBeforeRecommendingClosure() throws {
        let rows = ["captain", "idle", "guessed", "unknown", "closed"].map { key in
            Member(key: key, name: key, vendor: "Claude", role: key == "captain" ? .captain : .crew,
                   backend: key == "closed" ? "tmux" : "iterm", session: key)
        }
        let table = FleetTable(members: rows)
        let board = try JSONSerialization.data(withJSONObject: ["members": [
            ["key":"captain", "live":"busy", "live_since": 42], ["key":"idle", "live":"idle", "live_since":40],
            ["key":"guessed", "live":"idle", "live_basis":"screen"], ["key":"closed","live":"idle"]],
            "questions": [["qid": "earlier", "who": "closed", "unanswered": true, "question": "Continue?"]]])
        let state = FleetSnapshot.build(table: table, board: board, usage: nil, liveTmux: [], lang: "zh")
        #expect(state.member("closed")?.status == .asking)
        #expect(Set(state.memoryMembers.map(\.key)) == ["captain", "idle", "guessed"])
        #expect(state.unconfirmedMemoryMembers == 1)
        #expect(state.memoryMembers.first(where: { $0.key == "captain" })?.since == nil)
        #expect(state.memoryMembers.filter(\.idle).map(\.key) == ["idle"])
        #expect(state.memoryMembers.first(where: { $0.key == "idle" })?.since == 40)
    }
}
