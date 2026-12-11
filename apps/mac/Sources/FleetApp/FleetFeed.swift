import AppKit
import Combine
import Foundation
import FleetCore

/// 成员栏和灵动岛共用的一份数据：清单、看板、用量拼成的整个舰队，隔两秒取一次。
@MainActor
final class FleetFeed: ObservableObject {
    @Published private(set) var state = FleetState.empty
    @Published var sidebarOrder: [String]?
    var orderedMembers: [RailMember] {
        guard let sidebarOrder else { return state.members }
        let byKey = Dictionary(state.members.map { ($0.key,$0) }, uniquingKeysWith: { first,_ in first })
        return sidebarOrder.compactMap { byKey[$0] }
    }
    @Published var language = "zh" {
        didSet { if oldValue != language { rebuild(announce: false) } }
    }

    /// 这块屏画不画灵动岛（岛的窗口定了告诉这里）。不画的时候，成员栏的卡片不能叫人「到灵动岛答」。
    @Published private(set) var showTokens = fleetFeatures.tokens.enabled
    @Published var islandDraws = true

    /// 两次之间新出的事（有人问、有人卡住、有人交回执）。
    var onEvents: (([IslandEvent]) -> Void)?
    var onDockQuestionsChanged: (() -> Void)?
    var onRailSnapshot: ((FleetState) -> Void)?
    var onRailEvents: (([IslandEvent]) -> Void)?
    var onIslandSnapshot: ((FleetState) -> Void)?
    var openMatter: ((String) -> Void)?

    private func announce(_ events: [IslandEvent]) {
        guard fleetFeatures.notifications.enabled else { return }
        if islandDraws { onEvents?(events) } else { onRailEvents?(events) }
    }
    /// 第一次取到看板：成员几个、待定题几道。
    var onFirstLoad: ((Int, Int) -> Void)?

    var openQuestionTerminal: ((String) -> Void)?

    let env: FleetEnv
    private let session: URLSession
    private var base: URL?
    private var timer: Timer?
    private var boardData: Data?
    private var usageData: Data?
    private var liveTmux: Set<String>?
    private var answered: [String: Date] = [:]
    private var seenMatters: Set<String> = []
    private var loadedBoard = false
    private var polling = false
    private var rosterPollPending = false
    private let openedAt = Date().timeIntervalSince1970
    private lazy var deliveryCursor = Int64(openedAt * 1e9)
    private struct DeliveryPage: Decodable {
        struct Entry: Decodable {
            let member: String
            let vendor: String
            let path: String
            let at: Double
            let tick: Int64
        }
        let deliveries: [Entry]
    }
    private var nextTmuxProbe = ContinuousClock.now
    private var ticks = 0

    init(env: FleetEnv) {
        self.env = env
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        cfg.timeoutIntervalForRequest = 3.0
        cfg.timeoutIntervalForResource = 4.0
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: cfg)
        rebuild(announce: false)
    }

    /// 看板服务起来以后叫一次；重复叫只换地址。
    func start(boardURL url: URL) {
        base = url
        if timer == nil {
            timer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
                Task { @MainActor in self?.poll() }
            }
        }
        poll()
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        session.invalidateAndCancel()
    }

    /// 清单改了（新建、导入）以后叫。
    func refreshUsagePolicy() {
        showTokens = fleetFeatures.tokens.enabled
        usageData = nil
        rebuild(announce: false)
    }

    func refreshMembers(reloadBoard: Bool = false) {
        rebuild(announce: false)
        guard reloadBoard else { return }
        if polling { rosterPollPending = true } else { poll() }
    }

    /// The rail can display an unattributed question under a lead. Only an explicit
    /// roster match is a valid destination for a personal supplement.
    func dockQuestionRows() -> [[String: Any]] {
        let roster = FleetTable.read(env).chatMembers
        let board = boardData.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        let sources = board?["questions"] as? [[String: Any]] ?? []
        var sourceByQid: [String: [String: Any]] = [:]
        sourceByQid.reserveCapacity(sources.count)
        for item in sources {
            if let qid = item["qid"] as? String, sourceByQid[qid] == nil {
                sourceByQid[qid] = item
            }
        }
        var rosterByKey: [String: [Member]] = [:]
        rosterByKey.reserveCapacity(roster.count)
        for item in roster {
            rosterByKey[item.key, default: []].append(item)
        }
        var itermRunning: Bool?
        return state.questions.map { question in
            let source = sourceByQid[question.qid]
            let key = source?["asker_key"] as? String ?? ""
            let who = source?["who"] as? String ?? ""
            let candidates = key.isEmpty
                ? roster.filter { $0.key == who || $0.name == who }
                : (rosterByKey[key] ?? [])
            let member = candidates.count == 1 ? candidates.first : nil
            var unavailable = ""
            if let member {
                let missingITerm: Bool
                if member.backend == "iterm" {
                    if member.iterm.map(ITermSession.isValid) != true {
                        missingITerm = true
                    } else {
                        let running = itermRunning ?? !NSRunningApplication.runningApplications(withBundleIdentifier: "com.googlecode.iterm2").isEmpty
                        itermRunning = running
                        missingITerm = !running
                    }
                } else {
                    missingITerm = false
                }
                let missingDesktopID = member.backend?.hasSuffix("-desktop") == true && member.agentSession?.isEmpty != false
                if member.backend == "cursor-desktop" {
                    unavailable = L("Cursor 桌面版只读，不能发话", "Cursor Desktop is read-only and cannot receive messages", language)
                } else if missingITerm || missingDesktopID || (member.backend == "tmux" && liveTmux?.contains(member.tmuxSession) == false)
                    || state.member(member.key)?.status == .off {
                    unavailable = L("提题人的会话已关闭", "The asker's session is closed", language)
                }
            } else {
                unavailable = L("无法在可发话的成员清单中确认提题人", "Could not verify the asker on the roster", language)
            }
            let displayTime = Self.formatAskedAt(source?["asked_at"])
            return [
                "askedAt": displayTime,
                "id": question.qid, "title": question.stem, "member": member?.key ?? "",
                "who": member?.name ?? who, "unavailable": unavailable,
                "choices": question.options.map { ["value": $0.value, "title": $0.title] },
            ]
        }
    }

    private static let isoWithFractionalSeconds: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }()

    private static let isoPlain: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter
    }()

    private static var askedAtCalendar = Calendar(identifier: .gregorian)

    static func formatAskedAt(_ raw: Any?, now: Date = Date(), timeZone: TimeZone = .current) -> String {
        let text = (raw as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let epoch = (raw as? NSNumber)?.doubleValue ?? Double(text)
        let date: Date?
        if let epoch, epoch.isFinite {
            date = Date(timeIntervalSince1970: epoch > 1e11 ? epoch / 1000 : epoch)
        } else if !text.isEmpty {
            date = isoWithFractionalSeconds.date(from: text) ?? isoPlain.date(from: text)
        } else {
            date = nil
        }
        guard let date else { return text }
        if askedAtCalendar.timeZone != timeZone {
            askedAtCalendar.timeZone = timeZone
        }
        let parts = askedAtCalendar.dateComponents([.month, .day, .hour, .minute], from: date)
        let hour = parts.hour ?? 0
        let minute = parts.minute ?? 0
        if askedAtCalendar.isDate(date, inSameDayAs: now) {
            return String(format: "%02d:%02d", hour, minute)
        }
        return String(format: "%02d-%02d %02d:%02d", parts.month ?? 0, parts.day ?? 0, hour, minute)
    }

    /// 答完的题从岛里拿掉，等看板跟上。
    func dismiss(qid: String) {
        answered[qid] = Date()
        rebuild(announce: false)
    }

    private func poll() {
        guard !polling, let base, BoardFetch.isAllowed(base) else { return }
        polling = true
        ticks += 1
        let wantUsage = showTokens && ticks % 2 == 1
        let session = session
        let env = env
        let tmuxMembers = FleetTable.read(env).members.contains { $0.backend == "tmux" }
        let wantTmux = tmuxMembers && ContinuousClock.now >= nextTmuxProbe
        if wantTmux { nextTmuxProbe = .now.advanced(by: .seconds(65)) }
        let boardURL = base.appendingPathComponent("api/board")
            .appending(queryItems: [URLQueryItem(name: "deliveries_after", value: String(deliveryCursor))])
        Task {
            async let board = Self.fetch(boardURL, session)
            async let usage: Data? = wantUsage ? Self.fetch(base.appendingPathComponent("api/usage"), session) : nil
            async let tmux: Set<String>? = wantTmux ? Self.liveSessions(env) : nil
            let (b, u, t) = await (board, usage, tmux)
            await MainActor.run { [weak self] in
                guard let self else { return }
                defer {
                    if self.rosterPollPending {
                        self.rosterPollPending = false
                        self.poll()
                    }
                }
                self.polling = false
                if self.showTokens, let u { self.usageData = u }
                if let t { self.liveTmux = t }
                if let b { self.receiveBoard(b) } else { self.rebuild(announce: false) }
                if let b, let page = try? JSONDecoder().decode(DeliveryPage.self, from: b) {
                    let events = page.deliveries.filter { $0.tick > self.deliveryCursor && $0.at >= self.openedAt }
                    if let last = page.deliveries.last { self.deliveryCursor = last.tick }
                    if !events.isEmpty {
                        self.announce(events.map { .file(key: $0.member, path: $0.path, vendor: $0.vendor) })
                    }
                }
            }
        }
    }

    func receiveBoard(_ data: Data) {
        boardData = data
        rebuild(announce: true)
        if !loadedBoard {
            loadedBoard = true
            onFirstLoad?(state.members.count, state.questions.count)
        }
    }

    private func rebuild(announce: Bool) {
        let now = Date()
        answered = answered.filter { now.timeIntervalSince($0.value) < 120 }
        let next = FleetSnapshot.build(table: FleetTable.read(env), board: boardData, usage: usageData,
                                       liveTmux: liveTmux, lang: language, dismissed: Set(answered.keys))
        guard next != state else { return }
        let events = announce ? FleetSnapshot.events(from: state, to: next).filter { event in
            guard let id = event.matterID else { return loadedBoard }
            guard seenMatters.insert(id).inserted else { return false }
            return loadedBoard || (next.matterPostedAt[id]?.timeIntervalSince1970 ?? 0) >= openedAt
        } : []
        let dockChanged = next.questions != state.questions || next.members != state.members
        state = next
        if dockChanged { onDockQuestionsChanged?() }
        onRailSnapshot?(next)
        onIslandSnapshot?(next)
        if !events.isEmpty { self.announce(events) }
    }

    private nonisolated static func fetch(_ url: URL, _ session: URLSession) async -> Data? {
        guard let (data, resp) = try? await session.data(from: url),
              let http = resp as? HTTPURLResponse, http.statusCode == 200 else { return nil }
        return data
    }

    /// 现在活着的 tmux 会话名。问不到就是 nil（不判「没在跑」）。
    private nonisolated static func liveSessions(_ env: FleetEnv) async -> Set<String>? {
        await Task.detached { () -> Set<String>? in
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: env.tmuxPath)
            if let socket = env.tmuxSocket {
                proc.arguments = ["-S", socket, "list-sessions", "-F", "#{session_name}"]
            } else {
                proc.arguments = ["-L", "fleet", "list-sessions", "-F", "#{session_name}"]
            }
            let pipe = Pipe()
            proc.standardOutput = pipe
            proc.standardError = Pipe()
            guard (try? proc.run()) != nil else { return nil }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            return SessionLiveness.parseSessionNames(String(data: data, encoding: .utf8) ?? "")
        }.value
    }
}

/// 两种语言里挑一句。
func L(_ zh: String, _ en: String, _ lang: String) -> String {
    lang == "en" ? en : zh
}
