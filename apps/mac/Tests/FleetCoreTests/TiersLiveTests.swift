import Foundation
import Testing
@testable import FleetCore

@Suite("书记、主舰长和正在干活")
struct TiersLiveTests {
    private func person(_ key: String, _ name: String, role: Member.Role, captain: String? = nil,
                        main: Bool = false, cmd: String = "claude", backend: String = "iterm") -> Member {
        Member(key: key, name: name, vendor: FleetTable.detectVendor(from: cmd), role: role,
               captain: captain, main: main, backend: backend)
    }

    private func board(_ object: [String: Any]) -> Data {
        try! JSONSerialization.data(withJSONObject: object)
    }

    @Test("终端题保留原选项并从提问人的头像弹出，答后消失")
    func terminalQuestion() {
        let table = FleetTable(members: [person("lead", "Lead", role: .captain),
                                         person("crew", "Crew", role: .crew, captain: "lead")])
        let raw = board(["questions": [["qid": "sample", "source": "terminal", "asker_key": "crew",
                                        "unanswered": true, "question": "Fruit?", "options": ["Pear", "Apple"]]]])
        let state = FleetSnapshot.build(table: table, board: raw, usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.questions.first?.options.map(\.value) == ["1", "2", "other"])
        #expect(state.questions.first?.askerKey == "crew")
        #expect(state.member("crew")?.status == .asking)
        #expect(FleetSnapshot.events(from: .empty, to: state).contains(.asked(key: "crew", qid: "sample")))
        let next = FleetSnapshot.build(table: table, board: board(["questions": []]), usage: nil, liveTmux: nil, lang: "zh")
        #expect(next.questions.isEmpty)
    }

    @Test("答一位不会清另一位的点，回执在有人等答时也会探出")
    func railEventsByOwner() throws {
        let table = FleetTable(members: [person("a", "甲", role: .captain), person("b", "乙", role: .captain)])
        let raw = board(["questions": [
            ["qid": "one", "question": "先做哪件？", "who": "甲", "source": "activator", "unanswered": true],
            ["qid": "matter:two", "question": "发哪版？", "asker_key": "b", "options": ["草稿", "定稿"], "source": "matter", "unanswered": true]],
            "exchanges": [["kind": "receipt", "id": "receipt:test", "ref": "test", "who": "乙", "at": 42]]])
        let all = FleetSnapshot.build(table: table, board: raw, usage: nil, liveTmux: nil, lang: "zh")
        #expect(FleetSnapshot.events(from: .empty, to: all).contains(.receipt(key: "b", task: "test")))
        let remaining = FleetSnapshot.build(table: table, board: raw, usage: nil, liveTmux: nil, lang: "zh", dismissed: ["one"])
        #expect(remaining.member("a")?.status != .asking)
        #expect(remaining.member("b")?.askCount == 1)
        #expect(remaining.questions.first?.options.map(\.title) == ["草稿", "定稿", "自己写一句"])
        #expect(FleetSnapshot.events(from: all, to: remaining).isEmpty)
    }

    @Test("书记排在主舰长和其他舰长前面，没主的人只在有明确主舰长时挂上去")
    func secretaryThenMainThenCaptains() {
        let clerk = RailMember(key: "clerk", name: "书记", isCaptain: true, isSecretary: true)
        let prod = RailMember(key: "prod", name: "生产", isCaptain: true)
        let main = RailMember(key: "main", name: "主", isCaptain: true, isMain: true)
        let aide = RailMember(key: "aide", name: "甲", isCaptain: false, captainKey: "clerk")
        let loose = RailMember(key: "loose", name: "乙", isCaptain: false)
        let fleet = [prod, clerk, main, aide, loose]
        #expect(RailRoster.visible(fleet).map(\.key) == ["clerk", "main", "prod"])
        #expect(RailRoster.crew(of: clerk, in: fleet).map(\.key) == ["aide"])
        #expect(RailRoster.crew(of: main, in: fleet).map(\.key) == ["loose"])

        let open = [prod, RailMember(key: "qa", name: "测试", isCaptain: true), loose]
        #expect(RailRoster.visible(open).map(\.key) == ["prod", "qa"])
        #expect(RailRoster.crew(of: prod, in: open).isEmpty)
        #expect(RailRoster.captainKey(of: "loose", in: open) == nil)
    }

    @Test("清单认书记，老清单没有角色时键为 captain 的仍是舰长")
    func tableReadsSecretaryAndLegacyCaptain() throws {
        let table = try FleetTable.decode(Data(#"""
        {"clerk": {"name": "书记", "role": "secretary", "backend": "iterm", "cmd": "claude"},
         "aide": {"name": "舰员甲", "role": "crew", "captain": "clerk", "backend": "tmux", "cmd": "codex"},
         "captain": {"name": "舰长", "backend": "tmux", "cmd": "claude"}}
        """#.utf8))
        #expect(table.secretaries.map(\.key) == ["clerk"])
        #expect(table.crew(of: "clerk").map(\.key) == ["aide"])
        #expect(table.members.first { $0.key == "captain" }?.role == .captain)
    }

    @Test("进程正在干活显示施工中，卡住优先；tmux 和 iTerm2 一样")
    func liveBusyShowsWorkingUnlessPriorityStatus() throws {
        let table = FleetTable(members: [
            person("lead", "舰长", role: .captain, main: true, backend: "tmux"),
            person("aide", "舰员甲", role: .crew, captain: "lead"),
            person("stuck", "舰员乙", role: .crew, captain: "lead", cmd: "codex", backend: "tmux"),
            person("quiet", "舰员丙", role: .crew, captain: "lead", cmd: "codex"),
        ])
        let data = board([
            "members": [
                ["key": "lead", "live": "busy"],
                ["key": "aide", "live": "idle"],
                ["key": "stuck", "live": "busy"],
            ],
            "crew": [
                ["role": "舰员甲", "status": "待开工"],
                ["role": "舰员乙", "status": "卡住", "stuck_on": "例子"],
            ],
            "captain": ["watermark": 1],
        ])
        let state = FleetSnapshot.build(table: table, board: data, usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("lead")?.status == .working)
        #expect(state.member("lead")?.activity == "施工中")
        #expect(state.member("aide")?.status == .idle)
        #expect(state.member("aide")?.activity == "闲着")
        #expect(state.member("stuck")?.status == .blocked)
        #expect(state.member("quiet")?.status == .idle)
        #expect(state.member("quiet")?.activity == "看不出忙闲")
    }

    @Test("等你确认写在本人这一格，不当成施工中，也不去叫负责人")
    func waitingForConfirmStaysOnThatMember() throws {
        let table = FleetTable(members: [
            person("lead", "舰长", role: .captain, main: true),
            person("hold", "舰员甲", role: .crew, captain: "lead", cmd: "agy"),
        ])
        let data = board([
            "members": [
                ["key": "lead", "live": "idle"],
                ["key": "hold", "live": "waiting"],
            ],
        ])
        let state = FleetSnapshot.build(table: table, board: data, usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("hold")?.activity == "等你确认")
        #expect(state.member("hold")?.status == .idle)
        #expect(state.member("lead")?.status != .asking)
        let english = FleetSnapshot.build(table: table, board: data, usage: nil, liveTmux: nil, lang: "en")
        #expect(english.member("hold")?.activity == "Needs confirm")
    }

    @Test("成员栏各语言区分施工、闲着、忙闲未知和确有任务的待开工")
    func statusLabelsFollowTaskAndSession() {
        let table = FleetTable(members: [
            person("secretary", "书记", role: .secretary),
            person("pending", "未开工舰员", role: .crew, captain: "secretary"),
            person("idle", "空闲舰员", role: .crew),
            person("unknown", "忙闲未知舰员", role: .crew),
            person("busy", "施工舰员", role: .crew),
            person("done", "完成舰员", role: .crew),
        ])
        let data = board([
            "members": [
                ["key": "pending", "live": "idle"],
                ["key": "idle", "live": "idle"],
                ["key": "busy", "live": "busy"],
            ],
            "windows": [["name": "空闲舰员", "state": "working"]],
            "crew": [
                ["role": "未开工舰员", "status": "待开工", "task_id": "demo-pending"],
                ["role": "忙闲未知舰员", "status": "待开工", "task_id": ""],
                ["role": "施工舰员", "status": "待开工", "task_id": "demo-busy"],
                ["role": "完成舰员", "status": "已完成", "task_id": "demo-done"],
            ],
        ])
        let cases = [
            ("zh", ["待开工", "待开工", "闲着", "看不出忙闲", "施工中", "已完成"]),
            ("en", ["Pending", "Pending", "Idle", "Can’t tell if busy", "In progress", "Done"]),
        ]
        for (lang, labels) in cases {
            let state = FleetSnapshot.build(table: table, board: data, usage: nil, liveTmux: nil, lang: lang)
            #expect(["secretary", "pending", "idle", "unknown", "busy", "done"].map {
                state.member($0)?.activity
            } == labels.map(Optional.some))
        }
    }

    @Test("单舰长也只在有任务书时显示待开工")
    func legacyCaptainPendingRequiresTask() {
        let table = FleetTable(members: [person("lead", "舰长", role: .captain)])
        let unknown = FleetSnapshot.build(table: table, board: board([
            "crew": [["role": "舰员甲", "status": "待开工"]],
        ]), usage: nil, liveTmux: nil, lang: "zh")
        #expect(unknown.member("lead")?.activity == "看不出忙闲")

        let pending = FleetSnapshot.build(table: table, board: board([
            "crew": [["role": "舰员甲", "status": "待开工", "task_id": "demo-pending"]],
        ]), usage: nil, liveTmux: nil, lang: "zh")
        #expect(pending.member("lead")?.activity == "待开工")
    }

    @Test("没有明确主舰长时，没写归谁的舰员不挂到任意舰长")
    func unmatchedCrewStayLooseWithoutMain() {
        let open = FleetTable(members: [
            person("prod", "生产舰长", role: .captain),
            person("qa", "测试舰长", role: .captain),
            person("loose", "舰员甲", role: .crew),
        ])
        let loose = FleetSnapshot.build(table: open, board: nil, usage: nil, liveTmux: nil, lang: "zh")
        #expect(loose.member("loose")?.captainKey == nil)
        #expect(loose.member("prod")?.isMain == false)

        let marked = FleetTable(members: [
            person("helm", "主舰长", role: .captain, main: true),
            person("prod", "生产舰长", role: .captain),
            person("loose", "舰员甲", role: .crew),
        ])
        let hung = FleetSnapshot.build(table: marked, board: nil, usage: nil, liveTmux: nil, lang: "zh")
        #expect(hung.member("loose")?.captainKey == "helm")
        #expect(hung.member("helm")?.isMain == true)
    }

    @Test("书记不用指定舰长就能建")
    func secretaryNeedsNoCaptain() throws {
        var draft = NewMemberDraft()
        draft.program = .claude
        draft.command = "claude"
        draft.name = "书记"
        draft.brief = "排班"
        draft.role = .secretary
        #expect(draft.issue(captains: []) == nil)

        let data = Data(#"""
        [{"name":"书记","action":"register","location":"iterm","vendor":"claude"}]
        """#.utf8)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let session = try decoder.decode([LocalAgentSession].self, from: data)[0]
        var row = SessionImportDraft(session)
        row.selected = true
        row.role = .secretary
        #expect(row.issue(captains: []) == nil)
    }
}
