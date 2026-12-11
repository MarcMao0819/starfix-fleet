import Foundation

public struct FleetInitCandidate: Codable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let title: String?
    public let cwd: String?
    public let vendor: String?
    public let displayVendor: String?
    public let modified: Double?
    public let turns: Int?
    public let location: String?
    public let state: String
    public let importable: Bool
    public let suggestedRole: String?

    public init(session: LocalAgentSession) {
        self.id = session.id
        self.name = session.name
        self.title = session.title
        self.cwd = session.cwd
        self.vendor = session.vendor
        self.displayVendor = session.displayVendor
        self.modified = session.modified
        self.turns = session.turns
        self.location = session.location
        self.state = session.stateLabel
        self.importable = !session.availableActions.isEmpty
        self.suggestedRole = session.role?.rawValue
    }
}

public struct FleetInitLeadSummary: Codable, Equatable, Sendable {
    public let key: String
    public let name: String
    public let role: String

    public init(member: Member) {
        self.key = member.key
        self.name = member.name
        self.role = member.role.rawValue
    }
}

public struct FleetInitCandidatesFile: Codable, Equatable, Sendable {
    public let requestId: String
    public let days: Int
    public let existingLeads: [FleetInitLeadSummary]
    public let candidates: [FleetInitCandidate]

    public init(requestId: String, days: Int, existingLeads: [FleetInitLeadSummary], candidates: [FleetInitCandidate]) {
        self.requestId = requestId
        self.days = days
        self.existingLeads = existingLeads
        self.candidates = candidates
    }
}

public enum FleetInitDecision: String, Codable, Equatable, Sendable {
    case captain
    case deputy
    case crew
    case skip
}

public struct FleetInitItem: Codable, Equatable, Sendable {
    public let id: String
    public let decision: FleetInitDecision
    public let name: String?
    public let captain: String?
    public let reason: String?

    public init(id: String, decision: FleetInitDecision, name: String? = nil, captain: String? = nil, reason: String? = nil) {
        self.id = id
        self.decision = decision
        self.name = name
        self.captain = captain
        self.reason = reason
    }
}

public struct FleetInitPlan: Codable, Equatable, Sendable {
    public let requestId: String?
    public let summary: String?
    public let items: [FleetInitItem]

    public init(requestId: String? = nil, summary: String? = nil, items: [FleetInitItem]) {
        self.requestId = requestId
        self.summary = summary
        self.items = items
    }
}

public struct FleetInitApplySummary: Equatable, Sendable {
    public let captains: Int
    public let crew: Int
    public let skipped: Int
    public let reasons: [String: String]
}

public enum FleetInitialization {
    public static let defaultScanDays = 14

    public static func directory(in fleetHome: URL) -> URL {
        fleetHome.appendingPathComponent("fleet-init", isDirectory: true)
    }

    public static func candidatesURL(in fleetHome: URL) -> URL {
        directory(in: fleetHome).appendingPathComponent("candidates.json")
    }

    public static func planURL(in fleetHome: URL) -> URL {
        directory(in: fleetHome).appendingPathComponent("plan.json")
    }

    @discardableResult
    public static func writeCandidates(
        _ sessions: [LocalAgentSession],
        existingLeads: [Member],
        days: Int = defaultScanDays,
        requestID: String,
        in fleetHome: URL
    ) throws -> URL {
        let dir = directory(in: fleetHome)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let stalePlan = planURL(in: fleetHome)
        try? FileManager.default.removeItem(at: stalePlan)

        let payload = FleetInitCandidatesFile(
            requestId: requestID,
            days: days,
            existingLeads: existingLeads.map(FleetInitLeadSummary.init(member:)),
            candidates: sessions.map(FleetInitCandidate.init(session:))
        )
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(payload)
        let target = candidatesURL(in: fleetHome)
        try data.write(to: target, options: .atomic)
        return target
    }

    public static func readPlan(from url: URL, expectedRequestID: String? = nil) -> FleetInitPlan? {
        guard let data = try? Data(contentsOf: url), !data.isEmpty else { return nil }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let plan = try? decoder.decode(FleetInitPlan.self, from: data) else { return nil }
        if let expectedRequestID, let actual = plan.requestId, !actual.isEmpty, actual != expectedRequestID {
            return nil
        }
        if plan.items.isEmpty && (plan.summary?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true) {
            return nil
        }
        return plan
    }

    public static func prompt(
        secretaryName: String,
        candidatesURL: URL,
        planURL: URL,
        requestID: String,
        candidateCount: Int,
        days: Int = defaultScanDays,
        language: String = "zh"
    ) -> String {
        if language == "en" {
            return """
            [Fleet Initialization] \(secretaryName), please review the last \(days) days of local agent sessions (\(candidateCount) importable candidates) in:
            \(candidatesURL.path)

            Decide for each importable candidate whether it should be:
            - "captain": long-running project/track lead
            - "deputy": team lead reporting to a captain
            - "crew": task/execution worker assigned under a captain, deputy or secretary
            - "skip": temporary, one-off, or unrelated chat

            Do NOT run fleet-member.py add yet — Starfix will show a confirmation dialog for the user to review and confirm before creating members.
            Write your recommendation JSON atomically (write to \(planURL.path).tmp then mv to \(planURL.path)) with this schema:
            {"request_id":"\(requestID)","summary":"brief overview","items":[{"id":"<candidate id>","decision":"captain|deputy|crew|skip","name":"display name","captain":"<parent candidate id or existing lead key for deputy or crew>","reason":"one-line reason"}]}
            """
        }
        return """
        【舰队初始化】\(secretaryName)，请查看最近 \(days) 天的本地助手会话清单（共 \(candidateCount) 段可导入候选）：
        \(candidatesURL.path)

        请逐条判断每个可导入会话应该如何编排：
        - "captain"：长期负责某条业务线/项目的舰长
        - "deputy"：归总舰长带队的副舰长
        - "crew"：归书记、舰长或副舰长带队的舰员
        - "skip"：临时问答、一次性或无关会话，不导入

        注意：不要直接执行 fleet-member.py add，Starfix 读到你的方案后会弹窗让负责人勾选确认再建立。
        请把分类方案原子写入（先写同目录临时文件 \(planURL.path).tmp 再 mv 覆盖为 \(planURL.path)），JSON 格式如下：
        {"request_id":"\(requestID)","summary":"一句话总览","items":[{"id":"<候选里的 id>","decision":"captain|deputy|crew|skip","name":"建议名称","captain":"<副舰长或舰员的上级候选 id 或已有上级 key>","reason":"一句简短归类理由"}]}
        """
    }

    @discardableResult
    public static func applyPlan(
        _ plan: FleetInitPlan,
        to drafts: inout [String: SessionImportDraft],
        existingLeads: [Member],
        secretaryKey: String?
    ) -> FleetInitApplySummary {
        var reasons: [String: String] = [:]
        var matchedByID: [String: FleetInitItem] = [:]
        for item in plan.items where drafts[item.id] != nil {
            matchedByID[item.id] = item
        }

        // First pass: selection, display name, and role.
        var recommendedCaptains: Set<String> = []
        var captainsCount = 0
        var crewCount = 0
        var skippedCount = 0

        for (id, item) in matchedByID {
            guard var draft = drafts[id] else { continue }
            if let reason = item.reason?.trimmingCharacters(in: .whitespacesAndNewlines), !reason.isEmpty {
                reasons[id] = reason
            }
            let importable = !draft.session.availableActions.isEmpty
            switch item.decision {
            case .captain, .deputy:
                guard importable else {
                    draft.selected = false
                    skippedCount += 1
                    drafts[id] = draft
                    continue
                }
                draft.selected = true
                draft.role = item.decision == .deputy ? .deputy : .captain
                draft.captain = nil
                if let suggested = item.name?.trimmingCharacters(in: .whitespacesAndNewlines),
                   NewMemberDraft.oneLine(suggested) {
                    draft.name = suggested
                }
                recommendedCaptains.insert(id)
                captainsCount += 1
            case .crew:
                guard importable else {
                    draft.selected = false
                    skippedCount += 1
                    drafts[id] = draft
                    continue
                }
                draft.selected = true
                draft.role = .crew
                if let suggested = item.name?.trimmingCharacters(in: .whitespacesAndNewlines),
                   NewMemberDraft.oneLine(suggested) {
                    draft.name = suggested
                }
                crewCount += 1
            case .skip:
                draft.selected = false
                skippedCount += 1
            }
            drafts[id] = draft
        }

        // Unmentioned items default to unselected when applying a Secretary plan.
        for id in drafts.keys where matchedByID[id] == nil {
            drafts[id]?.selected = false
        }

        // Resolve parent references after all selected roles are known.
        for (id, item) in matchedByID where item.decision == .crew || item.decision == .deputy {
            guard var draft = drafts[id], draft.selected else { continue }
            let leads = item.decision == .deputy ? existingLeads.filter { $0.role == .captain } : existingLeads
            let eligible = recommendedCaptains.filter { item.decision == .crew || drafts[$0]?.role == .captain }
            let fallbackLeadKey = item.decision == .crew ? secretaryKey ?? leads.first?.key : leads.first?.key
            let fallbackCaptainID = eligible.sorted().first
            let rawCaptain = item.captain?.trimmingCharacters(in: .whitespacesAndNewlines)
            if let rawCaptain, !rawCaptain.isEmpty {
                if eligible.contains(rawCaptain) {
                    draft.captain = .selected(rawCaptain)
                } else if leads.contains(where: { $0.key == rawCaptain }) {
                    draft.captain = .existing(rawCaptain)
                } else if let byName = leads.first(where: { $0.name == rawCaptain })?.key {
                    draft.captain = .existing(byName)
                } else if let matchedRecommended = eligible.first(where: { drafts[$0]?.name == rawCaptain }) {
                    draft.captain = .selected(matchedRecommended)
                } else if let fallbackLeadKey {
                    draft.captain = .existing(fallbackLeadKey)
                } else if let fallbackCaptainID {
                    draft.captain = .selected(fallbackCaptainID)
                }
            } else if let fallbackLeadKey {
                draft.captain = .existing(fallbackLeadKey)
            } else if let fallbackCaptainID {
                draft.captain = .selected(fallbackCaptainID)
            }
            drafts[id] = draft
        }

        return FleetInitApplySummary(
            captains: captainsCount,
            crew: crewCount,
            skipped: skippedCount,
            reasons: reasons
        )
    }
}
