import Foundation
import Testing
@testable import FleetCore

struct DeputyRosterTests {
    private func member(_ key: String, _ role: Member.Role, _ parent: String? = nil) -> Member {
        Member(key: key, name: key, vendor: "", role: role, captain: parent, main: key == "lead", backend: "tmux")
    }

    @Test func bothRosterDecodersReadDeputiesAndTolerateUnknownRoles() throws {
        let decoder = JSONDecoder()
        let row = member("second", .deputy, "lead")
        let encoded = try JSONEncoder().encode(row)
        #expect(try decoder.decode(Member.self, from: encoded) == row)
        #expect(try decoder.decode(Member.Role.self, from: Data(#""future""#.utf8)) == .crew)
        #expect(try JSONEncoder().encode(Member.Role.deputy) == Data(#""deputy""#.utf8))
        let file = Data(#"{"second":{"role":"deputy","captain":"lead"},"future":{"role":"other"}}"#.utf8)
        let table = try FleetTable.decode(file)
        #expect(table.members.first { $0.key == "second" }?.role == .deputy)
        #expect(table.members.first { $0.key == "future" }?.role == .crew)
        #expect(Member.Role.deputy.isLead)
    }

    @Test func deputyParentPickerAndRegistration() {
        let roster = FleetTable(members: [member("sec", .secretary), member("lead", .captain), member("second", .deputy)])
        #expect(roster.parentChoices(for: .deputy).map(\.key) == ["lead"])
        #expect(roster.parentChoices(for: .crew).map(\.key) == ["sec", "lead", "second"])
        var draft = NewMemberDraft()
        draft.role = .deputy
        draft.name = "Optics"
        draft.brief = "Coordinate calibration"
        draft.program = .codex
        draft.command = "codex"
        #expect(draft.issue(captains: []) == "请先创建一位总舰长，再为其添加副舰长。")
        #expect(draft.issue(captains: ["lead"]) == "请选择副舰长的上级总舰长。")
        draft.captain = "lead"
        #expect(draft.issue(captains: ["lead"]) == nil)
        #expect(draft.registrationRoleArguments == ["--role=deputy", "--captain=lead"])
        #expect(draft.role.workspaceDirectory == "captains")
    }

    @Test func snapshotPreservesLegacyFallbackAndNestsDeputiesAndOrphans() throws {
        let old = [member("lead", .captain), member("direct", .crew, "lead"), member("lost", .crew, "gone")]
        func rail(_ members: [Member]) -> [RailMember] {
            FleetSnapshot.build(table: FleetTable(members: members), board: nil, usage: nil, liveTmux: nil, lang: "en").members
        }
        let legacy = rail(old)
        #expect(RailRoster.visible(legacy).map(\.key) == ["lead"])
        #expect(RailRoster.crew(of: legacy[0], in: legacy).map(\.key) == ["direct","lost"])
        let current = rail(old + [member("second", .deputy, "lead"), member("worker", .crew, "second"),
                                  member("loose", .deputy, "gone"), member("leaf", .crew, "loose")])
        let deputy = try #require(current.first { $0.key == "second" })
        #expect(deputy.isCaptain && deputy.isDeputy)
        #expect(RailRoster.visible(current).map(\.key) == ["lead"])
        #expect(RailRoster.crew(of: current[0], in: current).map(\.key) == ["direct","second"])
        #expect(RailRoster.crew(of: deputy, in: current).map(\.key) == ["worker"])
        #expect(RailRoster.unassigned(in: current).map(\.key) == ["lost","loose"])
        #expect(RailRoster.captainKey(of: "leaf", in: current) == "loose")
    }
    @Test func draftRejectsStaleAndEmptyDeputyParents() {
        var draft = NewMemberDraft()
        draft.role = .deputy
        draft.name = "Optics"
        draft.brief = "Coordinate"
        draft.program = .codex
        draft.command = "codex"
        for parent in [nil, "", "sec", "deleted"] as [String?] {
            draft.captain = parent
            #expect(draft.issue(captains: ["lead"]) == "请选择副舰长的上级总舰长。")
        }
    }

    @Test func deputiesOnlyBelongToCaptains() {
        let table = FleetTable(members: [member("lead", .captain), member("sec", .secretary),
            member("dep", .deputy, "lead"), member("wrong", .deputy, "dep"), member("self", .deputy, "self"),
            member("clerk", .deputy, "sec"), member("worker", .crew, "dep")])
        #expect(table.crew(of: "lead").map(\.key) == ["dep"])
        #expect(table.crew(of: "dep").map(\.key) == ["worker"])
        #expect(table.crew(of: "sec").isEmpty)
        #expect(table.crew(of: "self").isEmpty)
    }

    @Test func descendantActivityQuestionsAndUsageReachTheRootInEitherOrder() throws {
        let roster = [member("lead", .captain), member("dep", .deputy, "lead"), member("worker", .crew, "dep"),
                      member("other", .captain), member("b", .crew, "other")]
        for order in [roster, Array(roster.reversed())] {
            func snapshot(_ board: [String:Any]) throws -> FleetState {
                FleetSnapshot.build(table: FleetTable(members: order), board: try JSONSerialization.data(withJSONObject: board),
                                   usage: nil, liveTmux: nil, lang: "en")
            }
            let working = try snapshot(["members":[["key":"worker","live":"busy"]]])
            #expect(working.member("lead")?.status == .working)
            #expect(working.member("lead")?.activity == "1 crew working")
            #expect(RailRoster.visible(working.members, usage:["worker":100,"b":5]).map(\.key) == ["lead","other"])
            let blocked = try snapshot(["crew":[["role":"worker","status":"卡住"]]])
            let lead = try #require(blocked.member("lead"))
            #expect(RailRoster.team(of: lead, in: blocked.members).need == .blocked)

            let questions: [[String:Any]] = [
                ["qid":"task", "tasks":["extra"], "who":"worker", "unanswered":true, "question":"Review?"],
                ["qid":"chat", "source":"terminal", "asker_key":"worker", "unanswered":true, "question":"Continue?", "options":["Yes"]]]
            let asking = try snapshot(["questions":questions, "crew":[["role":"worker", "task_id":"current", "others":[["id":"extra"]]]]])
            for key in ["lead","dep"] {
                let leader = try #require(asking.member(key))
                #expect(leader.status == .asking)
                #expect(leader.askCount == 2)
                #expect(RailRoster.team(of: leader, in: asking.members) == RailTeam(need:.asking, askCount:2))
            }
            #expect(asking.member("other")?.status != .asking)
            let taskOnly = try snapshot(["questions":[["qid":"task", "tasks":["extra"], "who":"desk", "unanswered":true]],
                                         "crew":[["role":"worker","others":[["id":"extra"]]]]])
            #expect(taskOnly.member("dep")?.status == .asking)
            #expect(taskOnly.member("lead")?.status == .asking)
        }
    }

}
