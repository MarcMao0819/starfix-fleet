import Foundation

/// 一道等负责人定的题，拆成题干和选项。
public struct PendingQuestion: Equatable, Sendable, Identifiable {
    public struct Option: Equatable, Sendable, Identifiable {
        /// 写回去的答案。
        public let value: String
        /// 选项前的字母。
        public let label: String
        public let title: String
        /// 一句小字说明。
        public let note: String
        public let recommended: Bool
        public var id: String { label }

        public init(value: String, label: String, title: String, note: String, recommended: Bool) {
            self.value = value
            self.label = label
            self.title = title
            self.note = note
            self.recommended = recommended
        }
    }

    public let reportDay: String?
    public let fromTerminal: Bool
    public let qid: String
    public let stem: String
    public let options: [Option]
    /// 谁问的（成员键）。
    public let askerKey: String
    public var id: String { qid }

    public init(qid: String, stem: String, options: [Option], askerKey: String, fromTerminal: Bool = false, reportDay: String? = nil) {
        self.reportDay = reportDay
        self.fromTerminal = fromTerminal
        self.qid = qid
        self.stem = stem
        self.options = options
        self.askerKey = askerKey
    }
}

/// 成员栏和灵动岛看到的整个舰队。
public struct FleetState: Equatable, Sendable {
    public var members: [RailMember]
    public var questions: [PendingQuestion]
    public var matterPostedAt: [String: Date] = [:]
    public var reminders: [IslandEvent] = []
    public var memoryMembers: [MemoryMember] = []
    public var unconfirmedMemoryMembers = 0
    struct Receipt: Equatable, Sendable {
        let key: String
        let task: String
        let at: Double?
    }
    var receipts: [String: Receipt] = [:]
    /// 每分钟多少 token。
    public var perMinute: Double
    /// 最近一段的走势。
    public var spark: [Double]

    public static let empty = FleetState(members: [], questions: [], perMinute: 0, spark: [])

    public init(members: [RailMember], questions: [PendingQuestion], perMinute: Double, spark: [Double]) {
        self.members = members
        self.questions = questions
        self.perMinute = perMinute
        self.spark = spark
    }

    public func member(_ key: String) -> RailMember? {
        members.first { $0.key == key }
    }

    public var working: [RailMember] {
        members.filter { $0.status == .working }
    }
}

/// 灵动岛「弹一下」的事。
public enum IslandEvent: Equatable, Sendable {
    case file(key: String, path: String, vendor: String)
    case asked(key: String, qid: String)
    case reminder(key: String, id: String, text: String)

    public var matterID: String? {
        switch self {
        case let .asked(_, qid) where qid.hasPrefix("matter:"): return qid
        case let .reminder(_, id, _): return "alert:" + id
        default: return nil
        }
    }

    case blocked(key: String, reason: String)
    case receipt(key: String, task: String)
}

/// 看板每行里后端给的「实际在跑」三个字段。后端定了别的名字只改这里。
public enum LiveFields {
    public static let vendor = "vendor_live"
    public static let model = "model_live"
    public static let basis = "vendor_basis"
}

/// 把清单、看板、用量拼成成员栏和灵动岛要的样子。全是纯函数。
public enum FleetSnapshot {
    /// `board`、`usage` 是看板 `/api/board`、`/api/usage` 的原文；拿不到就传 nil，成员照清单摆。
    /// `liveTmux` 是现在活着的 tmux 会话名；不知道就传 nil，不判「没在跑」。
    public static func build(table: FleetTable, board: Data?, usage: Data?,
                             liveTmux: Set<String>?, lang: String, dismissed: Set<String> = []) -> FleetState {
        let en = lang == "en"
        let boardObj = board.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        let usageObj = usage.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        let roster = table.chatMembers
        var firstRosterByKeyOrName: [String: Member] = [:]
        firstRosterByKeyOrName.reserveCapacity(roster.count * 2)
        for member in roster {
            if firstRosterByKeyOrName[member.key] == nil { firstRosterByKeyOrName[member.key] = member }
            if firstRosterByKeyOrName[member.name] == nil { firstRosterByKeyOrName[member.name] = member }
        }
        let explicitMain = table.captains.first(where: \.main)?.key
        let soleCaptain = (table.secretaries.isEmpty && table.captains.count == 1) ? table.captains[0].key : nil
        let hangKey = explicitMain ?? soleCaptain
        let legacyRoster = !roster.contains { $0.role == .deputy }
        let leadKeys = Set(table.leads.map(\.key))

        var crewByRole: [String: [String: Any]] = [:]
        for person in (boardObj?["crew"] as? [[String: Any]]) ?? [] {
            if let role = person["role"] as? String { crewByRole[canonRole(role)] = person }
        }
        var windowState: [String: String] = [:]
        for window in (boardObj?["windows"] as? [[String: Any]]) ?? [] {
            if let name = window["name"] as? String, let state = window["state"] as? String {
                windowState[canonRole(name)] = state
            }
        }
        var boardRoles: [String: String] = [:]
        var memberLive: [String: String] = [:]
        var seatLabels: [String: String] = [:]
        var memberBasis: [String: String] = [:]
        var liveSince: [String: Double] = [:]
        var vendorLive: [String: String] = [:]
        var modelLive: [String: String] = [:]
        var vendorBasis: [String: String] = [:]
        for row in (boardObj?["members"] as? [[String: Any]]) ?? [] {
            if let key = row["key"] as? String, let role = row["role"] as? String {
                boardRoles[key] = role
            }
            // 实际在跑的厂商／模型；旧看板没有这三项，字典里就不记，成员照名册显示。
            if let key = row["key"] as? String {
                if let live = row[LiveFields.vendor] as? String, !live.isEmpty { vendorLive[key] = live }
                if let model = row[LiveFields.model] as? String, !model.isEmpty { modelLive[key] = model }
                if let basis = row[LiveFields.basis] as? String, basis == "live" || basis == "roster" { vendorBasis[key] = basis }
            }
            if let key = row["key"] as? String, let seat = row["seat"] {
                let effectiveVendor = (vendorBasis[key] == "live" ? vendorLive[key] : nil) ?? (row["vendor"] as? String) ?? ""
                if RailMember.vendorFamily(effectiveVendor) == "claude" {
                    switch seat as? String {
                    case "main": seatLabels[key] = en ? "Main" : "主号"
                    case "pro": seatLabels[key] = en ? "Seat 2" : "2 号"
                    default: seatLabels[key] = en ? "Unverified" : "待核实"
                    }
                }
            }
            if let key = row["key"] as? String, let live = row["live"] as? String,
               live == "busy" || live == "idle" || live == "waiting" {
                memberLive[key] = live
                liveSince[key] = row["live_since"] as? Double
            }
            if let key = row["key"] as? String, row["live_basis"] as? String == "screen" {
                memberBasis[key] = "screen"
            }
        }
        var liveByRole: [String: [String: Any]] = [:]
        let tokens = usageObj?["tokens"] as? [String: Any]
        for live in (tokens?["live"] as? [[String: Any]]) ?? [] {
            if let role = live["role"] as? String, !role.isEmpty { liveByRole[canonRole(role)] = live }
        }

        let rawQuestions = ((boardObj?["questions"] as? [[String: Any]]) ?? []).filter { ($0["unanswered"] as? Bool) == true && !dismissed.contains($0["qid"] as? String ?? "") }
        let questions: [PendingQuestion] = rawQuestions.compactMap { q in
            if q["source"] as? String == "terminal" { return .terminal(q, lang: lang) }
            guard let qid = q["qid"] as? String, !qid.isEmpty else { return nil }
            let zh = (q["question"] as? String) ?? (q["body"] as? String) ?? ""
            let text = en ? ((q["question_en"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? zh) : zh
            let who = q["who"] as? String ?? ""
            let asker = firstRosterByKeyOrName[who]?.key
            if q["source"] as? String == "matter" {
                let values = q["options"] as? [String] ?? []
                var options = values.enumerated().map { index, value in
                    PendingQuestion.Option(value: String(index), label: String(index + 1), title: value, note: "", recommended: false)
                }
                options.append(.init(value: "other", label: "…", title: en ? "Other…" : "自己写一句", note: "", recommended: false))
                return PendingQuestion(qid: qid, stem: text, options: options, askerKey: q["asker_key"] as? String ?? asker ?? "", reportDay: q["day"] as? String)
            }
            let parsed = parseOptions(text, lang: lang)
            return PendingQuestion(qid: qid, stem: parsed.stem, options: parsed.options, askerKey: asker ?? hangKey ?? "")
        }

        let captainBoard = boardObj?["captain"] as? [String: Any]
        let awaiting = (captainBoard?["awaiting_ids"] as? [Any])?.count ?? 0
        let boardCrewWorking = crewByRole.values.filter { normalizeStatus($0["status"] as? String) == "施工中" }.count
        let questionsByAsker = Dictionary(grouping: questions, by: \.askerKey)

        var members: [RailMember] = []
        members.reserveCapacity(roster.count)
        for row in roster {
            let isSecretary = row.role == .secretary
            let isLead = row.role.isLead
            let isMain = row.role == .captain && row.key == hangKey
            let canon = canonRole(row.name)
            let named = row.captain.flatMap { leadKeys.contains($0) ? $0 : nil }
            var member = RailMember(key: row.key, name: row.name, vendor: row.vendor, displayVendor: row.displayVendor, isCaptain: isLead,
                                    isSecretary: isSecretary, isDeputy: row.role == .deputy, isMain: isMain,
                                    captainKey: row.role.hasParent ? (legacyRoster ? named ?? hangKey : row.captain) : nil,
                                    vendorLive: vendorLive[row.key] ?? "", modelLive: modelLive[row.key] ?? "", vendorBasis: vendorBasis[row.key] ?? "")
            let role = boardRoles[row.key] ?? row.role.rawValue
            member.canClose = ["captain", "deputy", "crew"].contains(role)
            member.seatLabel = seatLabels[row.key]
            if isMain {
                member.watermark = number(captainBoard?["watermark"])
            }
            let live = memberLive[row.key]
            let basis = memberBasis[row.key]
            let person = crewByRole[canon]
            if let person {
                if !isMain { member.watermark = number(person["watermark"]) }
                let note = text(person, "note", en: en)
                let title = text(person, "task_title", en: en)
                let taskId = (person["task_id"] as? String) ?? ""
                switch normalizeStatus(person["status"] as? String) {
                case "施工中":
                    member.status = .working
                    member.activity = note.isEmpty ? title : note
                case "已交回执待验收":
                    member.status = .receipt
                    member.detail = taskId
                case "卡住":
                    member.status = .blocked
                    let stuck = text(person, "stuck_on", en: en)
                    member.detail = stuck.isEmpty ? (note.isEmpty ? title : note) : stuck
                case "等负责人定":
                    member.status = .asking
                    member.askCount = 1
                    member.detail = title
                default:
                    break
                }
            }
            if member.status == .idle, live == "busy", basis != "screen" {
                member.status = .working
                member.activity = workLabel(en: en)
            }
            if member.status == .idle, live == nil, let state = windowState[canon], isWorkingWord(state) {
                member.status = .working
            }
            if let usage = liveByRole[canon] ?? liveByRole[row.key] {
                if member.status == .idle, live == nil { member.status = .working }
                if member.status == .working {
                    if member.activity.isEmpty, let verb = usage["verb"] as? String { member.activity = verb }
                    member.tokens = number(usage["turn_out"]).map { Int($0) }
                }
            }
            if member.status == .idle {
                member.activity = quietActivity(person.map { [$0] } ?? [], live: live, en: en)
            }
            if basis == "screen", member.status == .idle {
                if live == "busy" {
                    member.activity = en ? "Guessed from the screen, looks busy" : "靠屏幕猜的，像在干活"
                } else if live == "idle" {
                    member.activity = en ? "Guessed from the screen, looks idle" : "靠屏幕猜的，像闲着"
                }
            }
            if let liveTmux, row.backend == "tmux", !liveTmux.contains(row.tmuxSession) {
                member.status = .off
                member.askCount = 0
                member.activity = ""
            }
            if let asked = questionsByAsker[row.key], let first = asked.first {
                member.status = .asking
                member.detail = first.stem
                member.askCount = asked.count
            }
            members.append(member)
        }
        members = rollup(members, pending: questions, questionsByAsker: questionsByAsker, rawQuestions: rawQuestions,
                         crewByRole: crewByRole, memberLive: memberLive,
                         onlyOneCaptain: legacyRoster && soleCaptain != nil, awaiting: awaiting,
                         boardCrewWorking: boardCrewWorking, en: en)
        for index in members.indices where members[index].status == .working && members[index].activity.isEmpty {
            members[index].activity = workLabel(en: en)
        }
        for index in members.indices where memberBasis[members[index].key] == "screen" && members[index].status == .idle {
            let live = memberLive[members[index].key]
            if live == "busy" {
                members[index].activity = en ? "Guessed from the screen, looks busy" : "靠屏幕猜的，像在干活"
            } else if live == "idle" {
                members[index].activity = en ? "Guessed from the screen, looks idle" : "靠屏幕猜的，像闲着"
            }
        }

        var state = FleetState(
            members: members,
            questions: questions,
            perMinute: number(tokens?["per_min"]) ?? 0,
            spark: ((tokens?["spark"] as? [Any]) ?? []).compactMap { number($0) }
        )
        for (row, member) in zip(roster, members) where member.status != .off {
            if row.backend?.hasSuffix("-desktop") == true && row.executionLocation != .local { continue }
            let paneIsOpen = row.backend == "tmux" && liveTmux?.contains(row.tmuxSession) == true
            // An unanswered question can keep a closed session visible in the rail.
            if row.backend == "tmux", liveTmux != nil, !paneIsOpen { continue }
            guard memberLive[row.key] != nil || paneIsOpen else {
                state.unconfirmedMemoryMembers += 1
                continue
            }
            let idle = member.status == .idle && memberLive[row.key] == "idle" && memberBasis[row.key] != "screen"
            state.memoryMembers.append(MemoryMember(key: row.key, name: row.name, idle: idle,
                                                    since: idle ? liveSince[row.key] : nil))
        }
        if let matters = boardObj?["matters"] as? [String: Any] {
            let pending = Set(questions.map(\.qid))
            for (field, prefix) in [("questions", "matter:"), ("alerts", "alert:")] {
                for row in matters[field] as? [[String: Any]] ?? [] {
                    guard let at = row["at"] as? String, let id = row["id"] as? String,
                          field == "alerts" || pending.contains(prefix + id),
                          let posted = (try? Date(at, strategy: fractionalISO8601))
                            ?? (try? Date(at, strategy: .iso8601)) else { continue }
                    state.matterPostedAt[prefix + id] = posted
                    if field == "alerts", let title = row["title"] as? String, let key = row["member"] as? String {
                        state.reminders.append(.reminder(key: key, id: id, text: title))
                    }
                }
            }
        }
        for exchange in boardObj?["exchanges"] as? [[String: Any]] ?? [] {
            guard exchange["kind"] as? String == "receipt", let id = exchange["id"] as? String,
                  let task = exchange["ref"] as? String, let who = exchange["who"] as? String,
                  let member = firstRosterByKeyOrName[who] else { continue }
            state.receipts[id] = .init(key: member.key, task: task, at: number(exchange["at"]))
        }
        return state
    }

    /// 两次之间新出了什么要「弹一下」的事。
    public static func events(from old: FleetState, to new: FleetState) -> [IslandEvent] {
        var events: [IslandEvent] = []
        let oldQ = Set(old.questions.map(\.qid))
        for q in new.questions where !oldQ.contains(q.qid) {
            events.append(.asked(key: q.askerKey, qid: q.qid))
        }
        let previousReminders = Set(old.reminders.compactMap(\.matterID))
        events += new.reminders.filter { !previousReminders.contains($0.matterID ?? "") }
        for id in new.receipts.keys.sorted() {
            if let r = new.receipts[id], old.receipts[id] != r {
                events.append(.receipt(key: r.key, task: r.task))
            }
        }
        let before = Dictionary(old.members.map { ($0.key, $0) }, uniquingKeysWith: { a, _ in a })
        for member in new.members {
            guard let was = before[member.key], was.status != member.status else { continue }
            switch member.status {
            case .blocked: events.append(.blocked(key: member.key, reason: member.detail))
            case .receipt:
                if !new.receipts.values.contains(where: { $0.key == member.key && $0.task == member.detail }) {
                    events.append(.receipt(key: member.key, task: member.detail))
                }
            default: break
            }
        }
        return events
    }

    /// 题目原文里「A=… B=…」拆成题干和选项；带「推荐」的标出来，括号里的话当小字说明。
    /// 拆不出选项时给「按此办／先不管」。
    public static func parseOptions(_ raw: String, lang: String) -> (stem: String, options: [PendingQuestion.Option]) {
        let source = raw as NSString
        let matches = optionPattern.matches(in: raw, range: NSRange(location: 0, length: source.length))
        guard matches.count >= 2 else {
            let en = lang == "en"
            return (raw.trimmingCharacters(in: .whitespacesAndNewlines), [
                .init(value: "按此办", label: "A", title: en ? "Go ahead" : "按此办", note: "", recommended: true),
                .init(value: "先不管", label: "B", title: en ? "Leave it for now" : "先不管", note: "", recommended: false),
            ])
        }
        let firstCode = matches[0].range(at: 1).location
        let stemText = source.substring(to: firstCode).trimmingCharacters(in: .whitespacesAndNewlines)
        var options: [PendingQuestion.Option] = []
        for (i, match) in matches.enumerated() {
            let code = source.substring(with: match.range(at: 1))
            let start = match.range.location + match.range.length
            let end = i + 1 < matches.count ? matches[i + 1].range(at: 1).location : source.length
            var desc = source.substring(with: NSRange(location: start, length: max(0, end - start)))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            desc = trimTail(desc)
            var recommended = desc.range(of: "推荐") != nil || desc.range(of: "recommended", options: .caseInsensitive) != nil
            var note = ""
            let d = desc as NSString
            if let paren = parenPattern.firstMatch(in: desc, range: NSRange(location: 0, length: d.length)) {
                let inside = d.substring(with: paren.range(at: 1))
                if inside.range(of: "推荐") != nil || inside.range(of: "recommended", options: .caseInsensitive) != nil {
                    recommended = true
                    note = recommendPrefix.stringByReplacingMatches(
                        in: inside, range: NSRange(location: 0, length: (inside as NSString).length), withTemplate: ""
                    ).trimmingCharacters(in: .whitespacesAndNewlines)
                    desc = d.replacingCharacters(in: paren.range, with: "").trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }
            options.append(.init(value: code, label: code, title: desc, note: note, recommended: recommended))
        }
        return (stemText.isEmpty ? raw : stemText, options)
    }

    /// 每位舰长、书记只看自己这一摊。只有一位舰长且没有书记时，看整队。
    private static func rollup(_ source: [RailMember], pending: [PendingQuestion],
                               questionsByAsker: [String: [PendingQuestion]],
                               rawQuestions: [[String: Any]], crewByRole: [String: [String: Any]],
                               memberLive: [String: String], onlyOneCaptain: Bool,
                               awaiting: Int, boardCrewWorking: Int, en: Bool) -> [RailMember] {
        var members = source
        let branches = RailRoster.Branches(source)
        let nested = source.contains(where: \.isDeputy)
        let pendingStemByQid = Dictionary(pending.map { ($0.qid, $0.stem) }, uniquingKeysWith: { first, _ in first })
        for index in members.indices {
            let lead = members[index]
            guard lead.isCaptain || lead.isSecretary, lead.status != .off else { continue }
            if onlyOneCaptain {
                if let first = pending.first {
                    members[index].status = .asking
                    members[index].askCount = pending.count
                    if !first.stem.isEmpty { members[index].detail = first.stem }
                } else if awaiting > 0 {
                    members[index].status = .working
                    members[index].activity = en ? "\(awaiting) receipts to review" : "有 \(awaiting) 张回执等验收"
                } else if boardCrewWorking > 0 || lead.status == .working {
                    members[index].status = .working
                    if boardCrewWorking > 0, !isLiveWork(members[index].activity) {
                        members[index].activity = en ? "\(boardCrewWorking) crew working" : "\(boardCrewWorking) 个舰员在干活"
                    }
                } else if members.contains(where: { $0.status == .working }) {
                    members[index].status = .working
                    members[index].activity = workLabel(en: en)
                } else if lead.status == .idle {
                    members[index].activity = quietActivity(Array(crewByRole.values), live: memberLive[lead.key], en: en)
                }
                continue
            }
            let team = [lead] + branches.descendants(of: lead)
            let ids = taskIDs(of: team, crewByRole: crewByRole)
            let owned = rawQuestions.filter { question in
                let tasks = (question["tasks"] as? [Any])?.compactMap { $0 as? String } ?? []
                return tasks.contains { ids.contains($0) }
            }
            if !owned.isEmpty || team.contains(where: { $0.status == .asking }) {
                members[index].status = .asking
                let fromTeam = team.filter { $0.status == .asking }.reduce(0) { $0 + max($1.askCount, 1) }
                if nested {
                    let keys = Set(team.map(\.key))
                    var questionIDs = Set(owned.compactMap { $0["qid"] as? String })
                    var askers = Set<String>()
                    for key in keys {
                        if let asked = questionsByAsker[key], !asked.isEmpty {
                            askers.insert(key)
                            for q in asked { questionIDs.insert(q.qid) }
                        }
                    }
                    let statusOnly = team.filter { $0.status == .asking && !askers.contains($0.key) }
                    members[index].askCount = questionIDs.count + statusOnly.reduce(0) { $0 + max($1.askCount, 1) }
                    members[index].includesTeamQuestions = true
                } else {
                    members[index].askCount = owned.isEmpty ? fromTeam : owned.count
                }
                if members[index].detail.isEmpty,
                   let qid = owned.first?["qid"] as? String,
                   let stem = pendingStemByQid[qid], !stem.isEmpty {
                    members[index].detail = stem
                }
                continue
            }
            if nested, let blocked = team.first(where: { $0.status == .blocked }) {
                members[index].status = .blocked
                members[index].detail = blocked.detail
                continue
            }
            let receipts = team.filter { $0.status == .receipt }
            if !receipts.isEmpty {
                members[index].status = .working
                members[index].activity = en
                    ? "\(receipts.count) receipts to review"
                    : "有 \(receipts.count) 张回执等验收"
                continue
            }
            let crewWorking = team.filter { $0.status == .working && $0.key != lead.key }
            if lead.status == .working || !crewWorking.isEmpty {
                members[index].status = .working
                if !crewWorking.isEmpty, !isLiveWork(members[index].activity) {
                    members[index].activity = en
                        ? "\(crewWorking.count) crew working"
                        : "\(crewWorking.count) 个舰员在干活"
                }
            } else if lead.status == .idle {
                let people = team.compactMap { crewByRole[canonRole($0.name)] }
                members[index].activity = quietActivity(people, live: memberLive[lead.key], en: en)
            }
        }
        return members
    }

    private static func isLiveWork(_ activity: String) -> Bool {
        activity == workLabel(en: false) || activity == workLabel(en: true)
    }

    private static func workLabel(en: Bool) -> String {
        en ? "In progress" : "施工中"
    }

    private static func quietActivity(_ people: [[String: Any]], live: String?, en: Bool) -> String {
        if live == "waiting" { return en ? "Needs confirm" : "等你确认" }
        if !people.isEmpty, people.allSatisfy({ normalizeStatus($0["status"] as? String) == "已完成" }) {
            return en ? "Done" : "已完成"
        }
        if people.contains(where: {
            !(($0["task_id"] as? String) ?? "").isEmpty && normalizeStatus($0["status"] as? String) == "待开工"
        }) {
            return en ? "Pending" : "待开工"
        }
        if live == "idle" { return en ? "Idle" : "闲着" }
        return en ? "Can’t tell if busy" : "看不出忙闲"
    }

    private static func taskIDs(of team: [RailMember],
                                crewByRole: [String: [String: Any]]) -> Set<String> {
        let names = team.map { canonRole($0.name) }
        var ids = Set<String>()
        for name in names {
            guard let person = crewByRole[name] else { continue }
            if let id = person["task_id"] as? String, !id.isEmpty { ids.insert(id) }
            for other in (person["others"] as? [[String: Any]]) ?? [] {
                if let id = other["id"] as? String, !id.isEmpty { ids.insert(id) }
            }
        }
        return ids
    }

    // MARK: - 小工具

    private static let fractionalISO8601 = Date.ISO8601FormatStyle().year().month().day()
        .time(includingFractionalSeconds: true).timeZone(separator: .colon)

    private static let optionPattern = try! NSRegularExpression(pattern: #"(?:^|[\s，。、；;）)?？.])([ABCD])\s*=\s*"#)
    private static let parenPattern = try! NSRegularExpression(pattern: #"[（(]([^）)]+)[）)]"#)
    private static let recommendPrefix = try! NSRegularExpression(pattern: #"^(推荐|recommended)[，,:：\s]*"#, options: .caseInsensitive)

    private static func trimTail(_ text: String) -> String {
        var s = text
        while let last = s.last, "。.；;".contains(last) { s.removeLast() }
        return s
    }

    static func canonRole(_ raw: String) -> String {
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if s == "Owner" || s == "指挥官" { return "负责人" }
        if s.lowercased() == "captain" || s == "主窗" || s == "主窗口" || s == "主舰长" { return "舰长" }
        return s
    }

    static func normalizeStatus(_ raw: String?) -> String {
        let s = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if ["施工中", "已交回执待验收", "卡住", "已完成", "等负责人定", "待开工"].contains(s) { return s }
        switch s.lowercased() {
        case "working": return "施工中"
        case "done": return "已完成"
        case "blocked": return "卡住"
        default: return "待开工"
        }
    }

    private static func isWorkingWord(_ state: String) -> Bool {
        let s = state.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return s == "working" || s == "施工中"
    }

    private static func number(_ value: Any?) -> Double? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        let d = n.doubleValue
        return d.isFinite ? d : nil
    }

    private static func text(_ row: [String: Any], _ field: String, en: Bool) -> String {
        if en, let s = row[field + "_en"] as? String, !s.isEmpty { return s }
        return (row[field] as? String) ?? ""
    }
}
