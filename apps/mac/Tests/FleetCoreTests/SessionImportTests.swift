import Foundation
import Testing
@testable import FleetCore

@Suite("导入已有会话")
struct SessionImportTests {
    private func plans() throws -> [LocalAgentSession] {
        let data = Data("""
        [
          {"name":"测试目录","title":"合成对话","action":"resume","location":"closed","vendor":"claude"},
          {"name":"在用目录","action":"register","location":"iterm","move_reason":"原会话带了额外设置"},
          {"name":"会话目录","action":"register","location":"iterm","iterm":"tab-id"},
          {"name":"另一个目录","action":"wait","location":"desktop","location_name":"Codex 桌面程序","reason":"先到原程序里关闭"}
        ]
        """.utf8)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode([LocalAgentSession].self, from: data)
    }

    @Test("导入从计划选默认做法，额外设置禁止搬入，桌面会话等待关闭")
    func importActions() throws {
        let rows = try plans()
        #expect(rows[0].availableActions == [.resume])
        #expect(SessionImportDraft(rows[0]).action == .resume)
        #expect(rows[1].availableActions == [.register])
        #expect(rows[1].moveReason == "原会话带了额外设置")
        #expect(rows[2].availableActions == [.register, .takeover])
        #expect(SessionImportDraft(rows[2]).action == .register)
        #expect(rows[3].availableActions.isEmpty)
        #expect(rows[3].stateLabel == "开在 Codex 桌面程序")
    }

    @Test("开在 iTerm2、还没进舰队的会话预先勾好，别的不勾")
    func preselection() throws {
        let rows = try plans()
        #expect(SessionImportDraft(rows[2]).selected)
        #expect(!SessionImportDraft(rows[2], joined: ["tab-id"]).selected)
        #expect(!SessionImportDraft(rows[0]).selected)
        #expect(!SessionImportDraft(rows[3]).selected)
    }

    @Test("导入所选行需要名字、有效做法和舰员的舰长")
    func importRules() throws {
        let rows = try plans()
        var draft = SessionImportDraft(rows[1])
        #expect(draft.issue(captains: []) == nil)
        draft.selected = true
        draft.action = .takeover
        #expect(draft.issue(captains: []) != nil)
        draft.action = .register
        draft.name = ""
        #expect(draft.issue(captains: []) != nil)
        draft.name = "工具助手"
        draft.role = .crew
        #expect(draft.issue(captains: [.existing("lead")]) != nil)
        draft.captain = .selected("new-lead")
        #expect(draft.issue(captains: [.selected("new-lead")]) == nil)
    }

    @Test("命令桥不转存标题，逐行接收进度和结果")
    func commandBridge() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: root) }
        let script = """
        import json, sys
        command = sys.argv[1]
        [row] = json.load(sys.stdin)
        assert "title" not in row
        if command == "plan":
            print(json.dumps([dict(row, key="sample")]))
        else:
            assert "--progress" in sys.argv and row["key"] == "sample"
            print("PROGRESS 核对会话", flush=True)
            print("PROGRESS 正在续接", flush=True)
            print(json.dumps([{"status": "OK", "key": "sample", "reason": "续接成功"}]))
        """
        try script.write(to: root.appendingPathComponent("fleet-import.py"), atomically: true, encoding: .utf8)
        let env = FleetEnv(fleetHome: root, scriptsDir: root, askInbox: root.appendingPathComponent("ask"),
                           ownerChat: root.appendingPathComponent("chat"), fleetTable: root.appendingPathComponent("table"),
                           boardPort: 0, tmuxPath: "", tmuxSocket: nil)
        let importer = SessionImport(env)
        let row = try #require(try await importer.plan([plans()[0]]).first)
        #expect(row.title == "合成对话")
        let recorded = ProgressRecorder()
        let result = try await importer.apply(row) { value in await recorded.append(value) }
        #expect(result.status == .ok)
        #expect(await recorded.values == ["核对会话", "正在续接"])
    }
}

private actor ProgressRecorder {
    var values: [String] = []
    func append(_ value: String) { values.append(value) }
}
