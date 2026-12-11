import Foundation

/// 一个成员现在的样子，画在头像上的那几种。
public enum RailStatus: String, Sendable, Equatable {
    /// 闲着，等下一句。
    case idle
    /// 正在干活。
    case working
    /// 等负责人拍板。
    case asking
    /// 卡住了。
    case blocked
    /// 交了回执，等验收。
    case receipt
    /// 没在跑。
    case off
}

/// 成员栏和灵动岛用的成员。
public struct RailMember: Equatable, Sendable, Identifiable {
    public let key: String
    public let name: String
    public let vendor: String
    public var seatLabel: String?
    public let displayVendor: String
    /// 看板从终端进程里认出来的实际厂商；认不出是空串。
    public var vendorLive: String = ""
    /// 实际在跑的模型；读不出是空串。
    public var modelLive: String = ""
    /// `live`＝vendorLive 是从进程里认的；`roster`＝认不出回落名册；空＝看板没给（旧看板）。
    public var vendorBasis: String = ""
    public let isCaptain: Bool
    public internal(set) var canClose = false
    /// 书记。栏里画法和舰长同一套，只是排在所有舰长前面。
    public let isSecretary: Bool
    public let isDeputy: Bool
    public let isMain: Bool
    /// 舰员归哪个舰长。舰长自己是 nil。
    public let captainKey: String?
    public var status: RailStatus
    /// 等负责人定的题有几道。
    public var askCount: Int
    /// A snapshot can already include every question in this branch.
    var includesTeamQuestions = false
    /// 上下文用了百分之几。不知道就是 nil。
    public var watermark: Double?
    /// 一句话：在干什么。
    public var activity: String
    /// 卡在哪，或者交的是哪张回执。
    public var detail: String
    /// 这一轮用了多少 token。不知道就是 nil。
    public var tokens: Int?

    public var id: String { key }
    /// 要负责人过来看一眼的：等拍板、卡住。
    public var needsOwner: Bool { status == .asking || status == .blocked }
    /// 界面上写的厂商：看板认出实际在跑的就写它，否则照名册。
    public var shownVendor: String { vendorBasis == "live" && !vendorLive.isEmpty ? vendorLive : displayVendor }
    /// 界面上写的模型：同上；名册没有模型，看板没给就是空。
    public var shownModel: String { vendorBasis == "live" ? modelLive : "" }
    /// 厂商家族：「MiniMax M2.5」「Codex（custom）」都只看头一个词。
    public static func vendorFamily(_ label: String) -> String {
        String(label.trimmingCharacters(in: .whitespaces).lowercased().prefix { !" （-".contains($0) })
    }
    /// 名册写的和实际在跑的对不上时的 (名册, 实跑)。一致、basis 不是 live、名册没写：nil。
    public var vendorMismatch: (roster: String, live: String)? {
        guard vendorBasis == "live", !vendorLive.isEmpty else { return nil }
        let roster = displayVendor.trimmingCharacters(in: .whitespaces)
        guard !roster.isEmpty, Self.vendorFamily(roster) != Self.vendorFamily(vendorLive) else { return nil }
        return (roster, vendorLive)
    }

    public init(key: String, name: String, vendor: String = "", displayVendor: String? = nil, isCaptain: Bool, isSecretary: Bool = false,
                isDeputy: Bool = false, isMain: Bool = false, captainKey: String? = nil, status: RailStatus = .idle, askCount: Int = 0,
                watermark: Double? = nil, activity: String = "", detail: String = "", tokens: Int? = nil,
                vendorLive: String = "", modelLive: String = "", vendorBasis: String = "") {
        self.key = key
        self.name = name
        self.vendor = vendor
        self.displayVendor = displayVendor ?? vendor
        self.vendorLive = vendorLive
        self.modelLive = modelLive
        self.vendorBasis = vendorBasis
        self.isCaptain = isCaptain
        self.isSecretary = isSecretary
        self.isDeputy = isDeputy
        self.isMain = isMain
        self.captainKey = captainKey
        self.status = status
        self.askCount = askCount
        self.watermark = watermark
        self.activity = activity
        self.detail = detail
        self.tokens = tokens
    }
}

/// 一位舰长这一摊（他自己加名下舰员）有没有事要负责人过来。
public struct RailTeam: Equatable, Sendable {
    /// 有人等负责人定是 `.asking`；没有但有人卡住是 `.blocked`；都没有是 nil。
    public let need: RailStatus?
    /// 这一摊等负责人定的题一共几道。
    public let askCount: Int

    public init(need: RailStatus?, askCount: Int) {
        self.need = need
        self.askCount = askCount
    }
}

/// 成员栏里摆谁、头像上写什么字、用什么颜色。全是纯函数。
public enum RailRoster {
    /// 每个舰员归哪位舰长或书记（键）。
    /// 没写归谁、或者写的人不在清单里：有明确主舰长就归主舰长；没有就不挂给任何人。
    private static func owners(in members: [RailMember]) -> [String: String] {
        let leadKeys = Set(members.filter { $0.isCaptain || $0.isSecretary }.map(\.key))
        let mainKey = members.first(where: { $0.isCaptain && $0.isMain && !$0.isSecretary })?.key
        var out: [String: String] = [:]
        let legacy = !members.contains(where: \.isDeputy)
        let captains = Set(members.filter { $0.isCaptain && !$0.isDeputy && !$0.isSecretary }.map(\.key))
        for member in members where member.isDeputy || (!member.isCaptain && !member.isSecretary) {
            if let named = member.captainKey, (member.isDeputy ? captains : leadKeys).contains(named) {
                out[member.key] = named
            } else if legacy, let mainKey {
                out[member.key] = mainKey
            }
        }
        return out
    }

    public struct Branches {
        let children: [String: [RailMember]]
        let unassigned: [RailMember]

        public init(_ members: [RailMember]) {
            let owners = RailRoster.owners(in: members)
            var children: [String: [RailMember]] = [:]
            var unassigned: [RailMember] = []
            for member in members {
                if let parent = owners[member.key] {
                    children[parent, default: []].append(member)
                } else if member.isDeputy || (!member.isCaptain && !member.isSecretary) {
                    unassigned.append(member)
                }
            }
            self.children = children
            self.unassigned = unassigned
        }

        func descendants(of lead: RailMember) -> [RailMember] {
            let direct = children[lead.key, default: []]
            return direct + direct.filter(\.isDeputy).flatMap { children[$0.key, default: []] }
        }

        public var unassignedTeam: RailTeam {
            let teams = unassigned.map { team(of: $0) }
            return summary(asks: teams.reduce(0) { $0 + $1.askCount }, blocked: teams.contains { $0.need == .blocked })
        }

        private func summary(asks: Int, blocked: Bool) -> RailTeam {
            if asks > 0 { return RailTeam(need: .asking, askCount: asks) }
            return RailTeam(need: blocked ? .blocked : nil, askCount: 0)
        }

        public func team(of member: RailMember) -> RailTeam {
            let direct = children[member.key, default: []]
            let teams = direct.map { team(of: $0) }
            var asks = member.status == .asking ? max(member.askCount, 1) : 0
            if !member.includesTeamQuestions { asks += teams.reduce(0) { $0 + $1.askCount } }
            let blocked = member.status == .blocked || teams.contains { $0.need == .blocked }
            return summary(asks: asks, blocked: blocked)
        }
    }

    /// 某个舰长名下的舰员。
    public static func crew(of captain: RailMember, in members: [RailMember]) -> [RailMember] {
        Branches(members).children[captain.key, default: []]
    }

    public static func unassigned(in members: [RailMember]) -> [RailMember] {
        Branches(members).unassigned
    }

    /// 这个成员归哪位舰长；舰长和书记就是他们自己。
    public static func captainKey(of key: String, in members: [RailMember]) -> String? {
        guard let member = members.first(where: { $0.key == key }) else { return nil }
        return member.isCaptain || member.isSecretary ? member.key : owners(in: members)[key]
    }

    /// 栏里摆谁：书记钉在最上面；舰长按负责人用他这一摊（他自己加名下舰员）的次数从多到少，
    /// 次数一样时主舰长在前、其余保持清单顺序。没有次数就是书记、主舰长、其余舰长。
    /// 一个书记或舰长都没有时原样摆。
    public static func visible(_ members: [RailMember], usage: [String: Int] = [:]) -> [RailMember] {
        let secretaries = members.filter(\.isSecretary)
        let captains = members.filter { $0.isCaptain && !$0.isSecretary && !$0.isDeputy }
        if secretaries.isEmpty && captains.isEmpty { return members }
        var score: [String: Int] = [:]
        let branches = Branches(members)
        for captain in captains {
            score[captain.key] = branches.descendants(of: captain).reduce(usage[captain.key, default: 0]) {
                $0 + usage[$1.key, default: 0]
            }
        }
        let ranked = captains.enumerated().sorted { a, b in
            let (x, y) = (score[a.element.key, default: 0], score[b.element.key, default: 0])
            if x != y { return x > y }
            if a.element.isMain != b.element.isMain { return a.element.isMain }
            return a.offset < b.offset
        }.map(\.element)
        return secretaries + ranked
    }

    /// 舰长这一摊要不要负责人过来：等你定的题数加总；没人等你定但有人卡住，算卡住。
    public static func team(of captain: RailMember, in members: [RailMember]) -> RailTeam {
        Branches(members).team(of: captain)
    }

    /// 头像上的字标：名字去掉「舰长、舰员、群、线」后取第一个没被别人用掉的字；
    /// 英文名取两个词的首字母，只有一个词就取前两个字母。
    public static func marks(_ members: [RailMember]) -> [String: String] {
        var used: Set<String> = []
        var result: [String: String] = [:]
        for member in members {
            let mark = mark(for: member.name, used: used)
            used.insert(mark)
            result[member.key] = mark
        }
        return result
    }

    static func mark(for name: String, used: Set<String>) -> String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        var stem = trimmed
        for word in ["书记", "舰长", "舰员", "群", "线"] {
            stem = stem.replacingOccurrences(of: word, with: "")
        }
        stem = stem.trimmingCharacters(in: .whitespacesAndNewlines)
        if stem.isEmpty { stem = trimmed }
        guard let first = stem.first else { return "?" }
        if first.isASCII {
            let words = stem.split(whereSeparator: { !$0.isLetter && !$0.isNumber })
            if words.count >= 2, let a = words[0].first, let b = words[1].first {
                return (String(a) + String(b)).uppercased()
            }
            let head = String(stem.prefix(2))
            return head.prefix(1).uppercased() + head.dropFirst().lowercased()
        }
        for ch in stem where !used.contains(String(ch)) {
            return String(ch)
        }
        return String(first)
    }

    /// 第 index 个成员头像的色相（0 到 360）。按黄金角走，相邻的人颜色分得开，同一个人每次都一样。
    public static func hue(at index: Int) -> Double {
        (Double(index) * 137.5 + 24).truncatingRemainder(dividingBy: 360)
    }
}
