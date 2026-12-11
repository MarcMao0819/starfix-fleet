import Foundation
import Testing
@testable import FleetCore

@Suite("Fleet Initialization")
struct FleetInitializationTests {
    private func makeSession(
        vendor: String,
        session: String,
        name: String,
        title: String,
        cwd: String,
        action: SessionImportAction? = .resume
    ) throws -> LocalAgentSession {
        var dict: [String: Any] = [
            "name": name,
            "vendor": vendor,
            "session": session,
            "title": title,
            "cwd": cwd,
            "location": "closed",
        ]
        if let action {
            dict["action"] = action.rawValue
        }
        let data = try JSONSerialization.data(withJSONObject: dict)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(LocalAgentSession.self, from: data)
    }

    @Test("writeCandidates writes snapshot and removes stale plan")
    func writeCandidatesAndClearStalePlan() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("fleet-init-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }

        let stalePlan = FleetInitialization.planURL(in: root)
        try FileManager.default.createDirectory(at: stalePlan.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("{\"items\":[]}".utf8).write(to: stalePlan)
        #expect(FileManager.default.fileExists(atPath: stalePlan.path))

        let s1 = try makeSession(vendor: "claude", session: "sess-1", name: "alpha", title: "Core project", cwd: "/tmp/alpha")
        let s2 = try makeSession(vendor: "codex", session: "sess-2", name: "beta", title: "Blocked", cwd: "/tmp/beta", action: .wait)
        let secretary = Member(key: "sec", name: "书记", vendor: "Claude", role: .secretary, backend: "tmux")

        let url = try FleetInitialization.writeCandidates(
            [s1, s2],
            existingLeads: [secretary],
            days: 14,
            requestID: "req-123",
            in: root
        )

        #expect(!FileManager.default.fileExists(atPath: stalePlan.path))
        let data = try Data(contentsOf: url)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let decoded = try decoder.decode(FleetInitCandidatesFile.self, from: data)
        #expect(decoded.requestId == "req-123")
        #expect(decoded.days == 14)
        #expect(decoded.existingLeads.count == 1)
        #expect(decoded.existingLeads[0].key == "sec")
        #expect(decoded.candidates.count == 2)
        #expect(decoded.candidates[0].importable == true)
        #expect(decoded.candidates[1].importable == false)
    }

    @Test("readPlan validates request_id and tolerates partial JSON")
    func readPlanValidation() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("fleet-init-plan-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let planURL = root.appendingPathComponent("plan.json")
        try Data("{partial".utf8).write(to: planURL)
        #expect(FleetInitialization.readPlan(from: planURL, expectedRequestID: "req-1") == nil)

        let wrongID = """
        {"request_id":"req-old","summary":"old","items":[{"id":"claude|s1","decision":"captain","name":"A","reason":"r"}]}
        """
        try Data(wrongID.utf8).write(to: planURL)
        #expect(FleetInitialization.readPlan(from: planURL, expectedRequestID: "req-1") == nil)

        let valid = """
        {"request_id":"req-1","summary":"已分类","items":[{"id":"claude|s1","decision":"captain","name":"主线舰长","reason":"长期项目"}]}
        """
        try Data(valid.utf8).write(to: planURL)
        let parsed = try #require(FleetInitialization.readPlan(from: planURL, expectedRequestID: "req-1"))
        #expect(parsed.summary == "已分类")
        #expect(parsed.items.count == 1)
        #expect(parsed.items[0].decision == .captain)
    }

    @Test("applyPlan assigns captains, binds crew to recommended captain or secretary, and ignores non-importable sessions")
    func applyPlanMapping() throws {
        let capSession = try makeSession(vendor: "claude", session: "s-cap", name: "proj", title: "Backend", cwd: "/tmp/proj", action: .resume)
        let crewSession = try makeSession(vendor: "codex", session: "s-crew", name: "fix", title: "Fix bug", cwd: "/tmp/proj", action: .resume)
        let directCrew = try makeSession(vendor: "codex", session: "s-sec-crew", name: "audit", title: "Audit", cwd: "/tmp/audit", action: .resume)
        let skipSession = try makeSession(vendor: "claude", session: "s-skip", name: "tmp", title: "Quick Q", cwd: "/tmp/q", action: .resume)
        let blockedSession = try makeSession(vendor: "claude", session: "s-wait", name: "busy", title: "Open elsewhere", cwd: "/tmp/b", action: .wait)

        var drafts: [String: SessionImportDraft] = [:]
        for session in [capSession, crewSession, directCrew, skipSession, blockedSession] {
            drafts[session.id] = SessionImportDraft(session)
        }
        // Simulate skipSession starting selected before plan application.
        drafts[skipSession.id]?.selected = true

        let secretary = Member(key: "sec-1", name: "书记", vendor: "Claude", role: .secretary, backend: "tmux")
        let plan = FleetInitPlan(
            requestId: "req-42",
            summary: "建议 1 舰长 2 舰员",
            items: [
                FleetInitItem(id: capSession.id, decision: .captain, name: "后端舰长", reason: "持续负责主仓库"),
                FleetInitItem(id: crewSession.id, decision: .crew, name: "修复舰员", captain: capSession.id, reason: "同目录施工任务"),
                FleetInitItem(id: directCrew.id, decision: .crew, name: "巡检舰员", captain: nil, reason: "直属书记巡检"),
                FleetInitItem(id: skipSession.id, decision: .skip, name: nil, reason: "一次性问答"),
                FleetInitItem(id: blockedSession.id, decision: .captain, name: "不可导入", reason: "测试不可导入守卫"),
            ]
        )

        let summary = FleetInitialization.applyPlan(
            plan,
            to: &drafts,
            existingLeads: [secretary],
            secretaryKey: secretary.key
        )

        #expect(summary.captains == 1)
        #expect(summary.crew == 2)
        #expect(summary.skipped == 2)
        #expect(summary.reasons[capSession.id] == "持续负责主仓库")
        #expect(summary.reasons[skipSession.id] == "一次性问答")

        #expect(drafts[capSession.id]?.selected == true)
        #expect(drafts[capSession.id]?.role == .captain)
        #expect(drafts[capSession.id]?.name == "后端舰长")

        #expect(drafts[crewSession.id]?.selected == true)
        #expect(drafts[crewSession.id]?.role == .crew)
        #expect(drafts[crewSession.id]?.captain == .selected(capSession.id))

        #expect(drafts[directCrew.id]?.selected == true)
        #expect(drafts[directCrew.id]?.role == .crew)
        #expect(drafts[directCrew.id]?.captain == .existing("sec-1"))

        #expect(drafts[skipSession.id]?.selected == false)
        #expect(drafts[blockedSession.id]?.selected == false)
    }

    @Test("prompt instructs Secretary to write plan JSON without calling fleet-member add directly")
    func promptContent() {
        let candidates = URL(fileURLWithPath: "/tmp/fleet/fleet-init/candidates.json")
        let plan = URL(fileURLWithPath: "/tmp/fleet/fleet-init/plan.json")
        let zh = FleetInitialization.prompt(
            secretaryName: "书记",
            candidatesURL: candidates,
            planURL: plan,
            requestID: "req-9",
            candidateCount: 5,
            days: 14,
            language: "zh"
        )
        #expect(zh.contains(candidates.path))
        #expect(zh.contains(plan.path))
        #expect(zh.contains("req-9"))
        #expect(zh.contains("不要直接执行 fleet-member.py add"))

        let en = FleetInitialization.prompt(
            secretaryName: "Secretary",
            candidatesURL: candidates,
            planURL: plan,
            requestID: "req-9",
            candidateCount: 5,
            days: 14,
            language: "en"
        )
        #expect(en.contains("Do NOT run fleet-member.py add"))
        #expect(en.contains("14 days"))
    }
}
