import AppKit
import WebKit
import Combine
import SwiftUI
import FleetCore

/// 成员栏的状态和每一帧的排布。鼠标位置直接问系统（不靠窗口事件），所以不用点、划过去就有放大。
/// 每一帧只叫 `onFrame`（画布直接改图层）；行的内容、悬停、停留卡换了才叫 `onContent`；
/// 屏幕边的小光点和上下两个提示牌是 SwiftUI 画的，只在它们要变的时候才通知。
@MainActor
final class RailEngine: NSObject, ObservableObject {
    struct Row: Identifiable {
        var depth = 0
        var indent: CGFloat { CGFloat(depth) * RailPillLayout.levelStep }
        func originX(in width: CGFloat, side: DrawerSide, itemWidth: CGFloat) -> CGFloat {
            let inset = RailEngine.edgeMargin + indent
            return side == .left ? inset : width - inset - itemWidth
        }
        var disclosure: Bool?
        var member: RailMember
        var look: MemberLook
        /// A secretary in another fleet (`RailPeers`); `member` is then only its stand-in for layout.
        var peer: PeerChatPeer?
        var peerPill: PeerPillContent?
        /// 这位舰长这一摊（连名下舰员）要负责人过来的事，和等你定的题数。
        var need: RailStatus?
        var askCount = 0
        /// 客户端里正开着的是不是他这一摊。
        var current = false
        var top: CGFloat = 0
        var height: CGFloat = 40
        var width: CGFloat = 100
        /// 滑出来了多少，0 到 1。
        var reveal: Double = 0
        var reveal0: Double = 0
        var delay: Double = 0
        var scale: CGFloat = 1
        var dy: CGFloat = 0
        var tx: CGFloat = 0
        var opacity: Double = 0
        var id: String { member.key }
    }

    static let gap: CGFloat = 6
    /// 栏上下留给放大的余量。
    static let padV: CGFloat = 36
    /// 胶囊离屏幕边。
    nonisolated static let edgeMargin: CGFloat = 8
    static let cardWidth: CGFloat = 256
    static let cardGap: CGFloat = 12
    /// 碰到屏幕边多少点以内算碰边。
    static let edgeHit: CGFloat = 3
    /// 双屏接缝边常驻的细把手尺寸。
    static let handleWidth: CGFloat = 14
    static let handleHeight: CGFloat = 76

    private(set) var rows: [Row] = []
    private(set) var isOpen = false
    private(set) var showsVisibleHandle = false
    private(set) var moveMode = false
    private(set) var hoverKey: String?
    private(set) var cardKey: String?
    private(set) var cardOn = false
    /// 停留卡的中心（窗口里从上往下量）和它靠栏那一边离屏幕边多远。
    private(set) var cardY: CGFloat = 0
    private(set) var cardInset: CGFloat = 0
    private(set) var scroll: CGFloat = 0
    /// 被滚出去的「要你」的人：上面几个、下面几个，点一下滚到谁。
    private(set) var above = 0
    private(set) var below = 0
    private var aboveKey: String?
    private var belowKey: String?

    private(set) var side: DrawerSide
    private(set) var total: CGFloat = 0
    private(set) var pitch: CGFloat = 46
    private(set) var bandHeight: CGFloat = 0
    private(set) var contentHeight: CGFloat = 2 * RailEngine.padV
    private(set) var railWidth: CGFloat = 180
    var windowWidth: CGFloat { railWidth + Self.cardGap + Self.cardWidth + 16 }

    /// 面板摆好以后告诉这里（屏幕坐标）。
    var windowFrame: CGRect = .zero
    var availableHeight: CGFloat = 800 { didSet { if oldValue != availableHeight { measure() } } }
    var onOpenMember: ((RailMember) -> Void)?
    /// A peer row was clicked: the peer id.
    var onOpenPeer: ((String) -> Void)?
    var onLayout: (() -> Void)?
    var onFrame: (() -> Void)?
    var onContent: (() -> Void)?
    var setTicking: ((Bool) -> Void)?
    /// 自测用的假鼠标（屏幕坐标）。有它就不问真鼠标。
    var fakeMouse: CGPoint?

    private(set) var members: [RailMember] = []
    /// Shown after the members and kept out of `members`.
    private(set) var peers: [PeerChatPeer] = []
    private var peerConnections = RailPeerConnections()
    private var peerLanguage = "zh"

    func remoteBoardEvent(_ method: String, _ argument: Any?) {
        if peerConnections.receive(method, argument) { rebuild() }
    }
    private var currentKey: String?
    /// 小光点和提示牌上一次是什么样；变了才通知 SwiftUI。
    private var chrome: [CGFloat] = []

    private var amp: CGFloat = 0
    private var ampTarget: CGFloat = 0
    private var pointerY: CGFloat?
    private var inZone = false
    private var suppress = false
    private(set) var ticking = false
    private var last: Double = 0
    private var openAt: Double = 0
    private var closeAt: Double = 0
    private var scrollTarget: CGFloat?
    private var dwell: DispatchWorkItem?
    private let retraction = DrawerRetraction()
    var protectsRetraction: () -> Bool = { false }
    var overExpandedContent: () -> Bool = { false }
    private var cardWork: DispatchWorkItem?
    private var cardOffAt: Double = 0
    private var cardFresh = true
    private var maxScroll: CGFloat { max(0, total - bandHeight) }
    private var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    init(side: DrawerSide) {
        self.side = side
        super.init()
    }

    // MARK: - 摆谁、多大

    func setSide(_ value: DrawerSide, keepOpenInMoveMode: Bool = false, relayout: Bool = true) {
        guard value != side else { return }
        if !(keepOpenInMoveMode && moveMode) {
            close()
            for i in rows.indices { rows[i].reveal = 0; rows[i].opacity = 0 }
        }
        side = value
        if relayout {
            measure()
        } else {
            settle()
        }
        if keepOpenInMoveMode && moveMode {
            openImmediately()
        } else if relayout {
            onContent?()
        }
    }

    func setShowsVisibleHandle(_ value: Bool) {
        showsVisibleHandle = value
    }

    func setMoveMode(_ value: Bool) {
        guard value != moveMode else { return }
        moveMode = value
        dwell?.cancel()
        dwell = nil
        retraction.stop()
        if value {
            openImmediately()
        } else {
            close()
        }
        objectWillChange.send()
        onContent?()
    }

    func handleRect(in size: CGSize) -> CGRect {
        let h = min(Self.handleHeight, max(44, contentHeight - 16))
        let y = ((contentHeight - h) / 2).rounded()
        let x = side == .right ? max(0, size.width - Self.handleWidth - 2) : 2
        return CGRect(x: x, y: y, width: Self.handleWidth, height: h)
    }

    private(set) var expandedGroups: [String: Bool] = [:]
    private var landingGroups: [String: [String]] = [:]
    private var unassignedName: String?
    var onToggleGroup: ((String) -> Void)?

    func syncSidebar(_ rows: [[String: Any]]) {
        landingGroups = Dictionary(rows.compactMap { row -> (String, [String])? in
            guard row["visible"] as? Bool == false, let key = row["key"] as? String else { return nil }
            return (key, [row["group"], row["parent"]].compactMap { $0 as? String }.filter { $0 != key })
        }, uniquingKeysWith: { first, _ in first })
        let groups = rows.filter { $0["lead"] as? Bool == true }
        let states = Dictionary(groups.compactMap { row -> (String, Bool)? in
            guard row["expandable"] as? Bool != false, let key = row["key"] as? String, let open = row["open"] as? Bool else { return nil }
            return (key, open)
        }, uniquingKeysWith: { first, _ in first })
        let name = groups.first { $0["groupOnly"] as? Bool == true }?["name"] as? String
        let changed = states != expandedGroups || name != unassignedName
        expandedGroups = states
        unassignedName = name
        let keys = rows.filter { $0["visible"] as? Bool == true }.compactMap { $0["key"] as? String }
        if keys != sidebarKeys { sidebarKeys = keys } else if changed { rebuild() }
    }

    var sidebarKeys: [String]? { didSet { if oldValue != sidebarKeys { rebuild() } } }

    func setMembers(_ all: [RailMember]) {
        members = all
        if cardOn, !all.contains(where: { $0.key == cardKey }) { hideCard() }
        rebuild()
    }

    func setPeers(_ list: [PeerChatPeer], language: String) {
        guard list != peers || language != peerLanguage else { return }
        peers = list
        peerLanguage = language
        rebuild()
    }

    /// 客户端里现在开着谁（成员键）。他是舰员的话，小白点落在他舰长那一行。
    func setCurrent(_ key: String?) {
        guard key != currentKey else { return }
        currentKey = key
        rebuild()
    }

    private func rebuild() {
        let all = members
        var looks = MemberLook.table(for: all)
        var byKey = Dictionary(all.map { ($0.key,$0) }, uniquingKeysWith: { first,_ in first })
        if let name = unassignedName {
            looks["@unassigned"] = MemberLook(mark: "·", hue: 0, neutral: true)
            byKey["@unassigned"] = RailMember(key: "@unassigned", name: name, isCaptain: true)
        }
        let visible = sidebarKeys?.compactMap { byKey[$0] } ?? all

        let nested = all.contains(where: \.isDeputy)
        let branches = RailRoster.Branches(all)
        let old = Dictionary(rows.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        var needsMeasure = visible.map(\.key) + peers.map { RailPeers.key($0.id) } != rows.map(\.id)
        let memberRows = visible.map { member in
            var row = old[member.key] ?? Row(member: member, look: looks[member.key] ?? MemberLook(mark: "?", hue: 0))
            if old[member.key] == nil { row.reveal = isOpen ? 1 : 0; row.reveal0 = row.reveal }
            let team = member.key == "@unassigned" ? branches.unassignedTeam : branches.team(of: member)
            let depth = RailPillLayout.depth(of: member, hasDeputies: nested, parent: member.captainKey.flatMap { byKey[$0] })
            let disclosure = nested && member.isCaptain ? expandedGroups[member.key] : nil
            if row.depth != depth || row.member.name != member.name || RailPillLayout(row.member) != RailPillLayout(member)
                || (row.disclosure == nil) != (disclosure == nil) {
                needsMeasure = true
            }
            row.depth = depth
            row.disclosure = disclosure
            row.member = member
            row.look = looks[member.key] ?? row.look
            row.need = team.need
            row.askCount = team.askCount
            row.current = member.key == currentKey
            return row
        }
        let peerRows = peers.map { peer in
            let presence = peerConnections.presence(of: peer)
            let member = RailPeers.member(peer, peerLanguage, presence: presence)
            let pill = PeerPillContent(peer, presence: presence, language: peerLanguage,
                                       first: !memberRows.isEmpty && peer.id == peers.first?.id)
            var row = old[member.key] ?? Row(member: member, look: MemberLook(mark: "·", hue: 0, neutral: true))
            if old[member.key] == nil { row.reveal = isOpen ? 1 : 0; row.reveal0 = row.reveal }
            if row.member.name != member.name || row.peerPill?.detail != pill.detail ||
                row.peerPill?.queuedLabel != pill.queuedLabel { needsMeasure = true }
            row.peerPill = pill
            row.member = member
            row.peer = peer
            return row
        }
        rows = memberRows + peerRows
        if needsMeasure { measure() } else { objectWillChange.send() }
        onContent?()
        if !ticking { settle() }
    }

    private static func textWidth(_ text: String, size: CGFloat, weight: NSFont.Weight) -> CGFloat {
        ceil((text as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: size, weight: weight)]).width)
    }

    private func measure() {
        var acc: CGFloat = 0
        var widest: CGFloat = 120 * DockLayout.magnification
        for i in rows.indices {
            let layout = RailPillLayout(rows[i].member)
            if i > 0, rows[i].peer != nil, rows[i - 1].peer == nil { acc += RailPeers.separatorGap }
            rows[i].height = layout.height
            rows[i].top = acc
            acc += layout.height + Self.gap
            var name = Self.textWidth(rows[i].member.name, size: layout.fontSize, weight: layout.semibold ? .semibold : .medium)
            if let detail = rows[i].peerPill?.detail {
                name = max(name, Self.textWidth(detail, size: RailPeers.badgeFontSize, weight: .regular))
            }
            rows[i].width = layout.endPadding + name + layout.spacing + layout.avatar + 4
            if rows[i].disclosure != nil { rows[i].width += 22 }
            if let peer = rows[i].peer {
                rows[i].width += RailPeers.badgeWidth(peerLanguage, queued: peer.queued, spacing: layout.spacing)
            }
            widest = max(widest, rows[i].width * DockLayout.magnification + rows[i].indent)
        }
        total = max(0, acc - Self.gap)
        pitch = rows.isEmpty ? 46 : acc / CGFloat(rows.count)
        bandHeight = min(total, (availableHeight * 0.72).rounded())      // 栏最高占屏高约 72%，放不下就滚
        contentHeight = bandHeight + 2 * Self.padV
        railWidth = ceil(widest) + Self.edgeMargin + 18
        scroll = min(scroll, maxScroll)
        objectWillChange.send()
        onLayout?()
    }

    // MARK: - 鼠标

    /// 鼠标离屏幕那一边多远、在窗口里从上往下多高。
    private func pointer() -> (edge: CGFloat, y: CGFloat) {
        let m = fakeMouse ?? NSEvent.mouseLocation
        let edge = side == .right ? windowFrame.maxX - m.x : m.x - windowFrame.minX
        return (edge, windowFrame.maxY - m.y)
    }

    var autoHover = true
    private var hoverCards = true
    func setHoverCards(_ enabled: Bool) {
        hoverCards = enabled
        if !enabled {
            cardWork?.cancel()
            hideCard()
        }
    }

    func cancelHover() {
        dwell?.cancel()
        dwell = nil
        retraction.stop()
    }

    func mouseMoved() {
        if moveMode { return }
        guard !rows.isEmpty, windowFrame.width > 0 else { return }
        let ptr = pointer()
        let inBand = ptr.y >= Self.padV - 14 && ptr.y <= contentHeight - Self.padV + 14
        let atTrigger: Bool
        if showsVisibleHandle && !RailSelfTest.requested {
            let h = min(Self.handleHeight, max(44, contentHeight - 16))
            let top = ((contentHeight - h) / 2).rounded() - 6
            let bottom = top + h + 12
            atTrigger = ptr.edge >= -2 && ptr.edge <= Self.handleWidth + 8 && ptr.y >= top && ptr.y <= bottom
        } else {
            atTrigger = ptr.edge >= -4 && ptr.edge <= Self.edgeHit && inBand
        }
        // 已经在栏里了，要多走出去一点才算离开：鼠标停在栏的边界上时不来回翻。
        let slackX: CGFloat = isOpen && inZone ? 12 : 0
        let slackY: CGFloat = isOpen && inZone ? 8 : 0
        inZone = ptr.edge >= -4 && ptr.edge <= railWidth + slackX && ptr.y >= -slackY && ptr.y <= contentHeight + slackY
        if !isOpen {
            if suppress {
                if !inZone { suppress = false }
                return
            }
            if atTrigger {
                let delay = (showsVisibleHandle && !RailSelfTest.requested) ? 0.08 : 0.065
                if dwell == nil { dwell = after(delay) { [weak self] in self?.open() } }
            } else {
                dwell?.cancel()
                dwell = nil
            }
        } else {
            let inside = inZone || overExpandedContent() || protectsRetraction()
            ampTarget = inside ? 1 : 0
            retraction.observe(inside:inside,delay:DrawerRetraction.exitDelay,sample:{ [weak self] in self?.mouseMoved() },
                               hide:{ [weak self] in self?.close() })
        }
    }

    func openImmediately() {
        dwell?.cancel()
        dwell = nil
        retraction.stop()
        suppress = false
        if moveMode {
            isOpen = true
            for i in rows.indices {
                rows[i].reveal = 1
                rows[i].reveal0 = 1
                rows[i].delay = 0
                rows[i].opacity = rows[i].member.status == .off ? 0.5 : 1
            }
            openAt = CACurrentMediaTime() - 2
            settle()
            objectWillChange.send()
            onContent?()
            return
        }
        open()
    }

    private func open() {
        dwell = nil
        guard !isOpen, !rows.isEmpty else { return }
        isOpen = true
        objectWillChange.send()
        onContent?()
        if autoHover { mouseMoved() }
        openAt = CACurrentMediaTime()
        ampTarget = inZone ? 1 : 0
        let y = pointer().y + scroll - Self.padV
        let near = rows.indices.min { abs(y - (rows[$0].top + rows[$0].height / 2)) < abs(y - (rows[$1].top + rows[$1].height / 2)) } ?? 0
        for i in rows.indices {
            rows[i].reveal0 = rows[i].reveal
            rows[i].delay = reduceMotion ? 0 : Double(abs(i - near)) * 0.016     // 离鼠标最近的先到
        }
        start()
    }

    func close() {
        retraction.stop()
        guard isOpen else { return }
        isOpen = false
        objectWillChange.send()
        onContent?()
        closeAt = CACurrentMediaTime()
        ampTarget = 0
        for i in rows.indices { rows[i].reveal0 = rows[i].reveal }
        setHover(nil)
        hideCard()
        start()
    }

    /// 纸飞机的入口：滑出来等一架送达的飞机落到这位成员头上，放大的焦点先放在他身上，人被滚出去了就滚回来。
    /// Predict the settled pose using the same dock layout as the display link.
    func openForLanding(on key: String) -> (row: Row, top: CGFloat, scale: CGFloat)? {
        guard !moveMode, let index = ([key] + (landingGroups[key] ?? [])).lazy.compactMap({ id in
            self.rows.firstIndex { $0.id == id && $0.peer == nil }
        }).first else { return nil }
        let row = rows[index]
        if maxScroll > 0 { scrollTarget = min(max(row.top + row.height / 2 - bandHeight / 2, 0), maxScroll) }
        pointerY = row.top + row.height / 2
        openImmediately()
        start()
        let endScroll = scrollTarget ?? scroll
        let focus = inZone ? pointer().y + endScroll - Self.padV : pointerY
        let layout = DockLayout.compute(tops: rows.map(\.top), heights: rows.map(\.height), gap: Self.gap,
                                        pitch: pitch, pointer: focus, amp: reduceMotion ? 0 : ampTarget)
        return (row, Self.padV + row.top + layout.offsets[index] - endScroll, layout.scales[index])
    }

    /// 点一下：进这个人的聊天，栏收回。
    func activate(_ key: String) {
        guard let row = rows.first(where: { $0.id == key }) else { return }
        suppress = true
        if let peer = row.peer { onOpenPeer?(peer.id) } else { onOpenMember?(row.member) }
        close()
    }

    func scrollBy(_ deltaY: CGFloat) {
        guard isOpen, maxScroll > 0 else { return }
        scrollTarget = nil
        scroll = min(max(scroll - deltaY, 0), maxScroll)
        start()
    }

    /// 鼠标不在胶囊上（在两粒之间的缝里）时，滚轮事件到不了窗口，由外面转过来。
    func scrollFromOutside(_ deltaY: CGFloat) {
        if isOpen && inZone { scrollBy(deltaY) }
    }

    func scrollToHidden(up: Bool) {
        guard let key = up ? aboveKey : belowKey, let row = rows.first(where: { $0.id == key }) else { return }
        scrollTarget = min(max(row.top - bandHeight / 2, 0), maxScroll)
        start()
    }

    // MARK: - 每一帧

    private func start() {
        guard !ticking else { return }
        ticking = true
        last = CACurrentMediaTime()
        setTicking?(true)
    }

    /// 没在动的时候把行摆成收起的样子。
    private func settle() {
        frame(now: CACurrentMediaTime(), dt: 0)
    }

    @objc func step(_ link: CADisplayLink) {
        let now = CACurrentMediaTime()
        let dt = min(0.05, now - last)
        last = now
        let alive = frame(now: now, dt: dt)
        if !alive {
            ticking = false
            setTicking?(false)
        }
    }

    @discardableResult
    private func frame(now: Double, dt: Double) -> Bool {
        amp += (ampTarget - amp) * CGFloat(1 - exp(-dt / 0.038))          // 约 120 毫秒渐入
        if abs(ampTarget - amp) < 0.003 { amp = ampTarget }
        if let target = scrollTarget {
            scroll += (target - scroll) * CGFloat(1 - exp(-dt / 0.07))
            if abs(target - scroll) < 0.5 { scroll = target; scrollTarget = nil }
        }
        let ptr = pointer()
        if isOpen && !autoHover {
            inZone = ptr.edge >= 0 && ptr.edge <= railWidth && ptr.y >= 0 && ptr.y <= contentHeight
        }
        if inZone { pointerY = ptr.y + scroll - Self.padV }
        let layout = DockLayout.compute(tops: rows.map(\.top), heights: rows.map(\.height), gap: Self.gap,
                                        pitch: pitch, pointer: pointerY, amp: reduceMotion ? 0 : amp)
        let topFade = min(max(scroll / 24, 0), 1)
        let bottomFade = min(max((maxScroll - scroll) / 24, 0), 1)
        var alive = isOpen || amp > 0.003 || scrollTarget != nil
        var hover: String?
        above = 0; below = 0; aboveKey = nil; belowKey = nil
        for i in rows.indices {
            if isOpen {
                let t = now - openAt - rows[i].delay
                rows[i].reveal = rows[i].reveal0 + (1 - rows[i].reveal0) * DockLayout.spring(t, damping: 0.86, frequency: 24)
            } else {
                let t = min(max((now - closeAt) / 0.18, 0), 1)
                rows[i].reveal = rows[i].reveal0 * (1 - t * t * t)
            }
            if rows[i].reveal > 0.002 { alive = true }
            let s = layout.scales[i]
            let dy = layout.offsets[i]
            rows[i].scale = s
            rows[i].dy = dy
            rows[i].tx = reduceMotion ? 0 : CGFloat(1 - rows[i].reveal) * 28 * (side == .right ? 1 : -1)
            let center = Self.padV + rows[i].top + dy + rows[i].height * s / 2 - scroll
            let fTop = 1 - topFade * (1 - min(max((center - 6) / (Self.padV - 4), 0), 1))
            let fBottom = 1 - bottomFade * (1 - min(max((contentHeight - center - 6) / (Self.padV - 4), 0), 1))
            let dim: Double = rows[i].member.status == .off ? 0.5 : 1
            rows[i].opacity = min(max(rows[i].reveal, 0), 1) * Double(fTop * fBottom) * dim
            if rows[i].need != nil {
                if center < Self.padV * 0.4 {
                    above += 1; aboveKey = rows[i].id
                } else if center > contentHeight - Self.padV * 0.4 {
                    below += 1; if belowKey == nil { belowKey = rows[i].id }
                }
            }
            if isOpen, inZone, let p = pointerY, p >= rows[i].top - Self.gap / 2, p < rows[i].top + rows[i].height + Self.gap / 2,
               ptr.edge >= rows[i].indent - 14, ptr.edge <= rows[i].indent + rows[i].width * s + Self.edgeMargin + 14 {
                hover = rows[i].id
            }
        }
        setHover(hover ?? (cardOn && overExpandedContent() ? cardKey : nil))
        if cardOn, let key = cardKey, let i = rows.firstIndex(where: { $0.id == key }) {     // 停留卡跟着那一行走
            let s = rows[i].scale
            let targetY = Self.padV + rows[i].top + rows[i].dy + rows[i].height * s / 2 - scroll
            let targetInset = Self.edgeMargin + rows[i].indent + rows[i].width * s + Self.cardGap
            if cardFresh {
                cardY = targetY; cardInset = targetInset - 8; cardFresh = false
            }
            let k = CGFloat(1 - exp(-dt / 0.045))
            cardY += (targetY - cardY) * k
            cardInset += (targetInset - cardInset) * k
        }
        let now = [CGFloat(above), CGFloat(below), scroll]
        if now != chrome {
            chrome = now
            objectWillChange.send()
        }
        onFrame?()
        return alive
    }

    // MARK: - 停留卡

    private func setHover(_ key: String?) {
        guard key != hoverKey else { return }
        hoverKey = key
        onContent?()
        cardWork?.cancel()
        guard hoverCards else { return }
        guard let key else {
            cardWork = after(0.09) { [weak self] in self?.hideCard() }
            return
        }
        let warm = cardOn || CACurrentMediaTime() - cardOffAt < 0.32               // 出过一次之后换行即换
        if warm {
            showCard(key)
        } else {
            cardWork = after(0.28) { [weak self] in self?.showCard(key) }
        }
    }

    private func showCard(_ key: String) {
        guard isOpen else { return }
        guard members.contains(where: { $0.key == key }) else {
            hideCard()
            return
        }
        if !cardOn { cardFresh = true }
        cardKey = key
        cardOn = true
        onContent?()
    }

    private func hideCard() {
        cardWork?.cancel()
        guard cardOn else { return }
        cardOn = false
        cardKey = nil
        cardOffAt = CACurrentMediaTime()
        onContent?()
    }
}

// MARK: - 画

/// 一粒胶囊里要画的东西。内容没变就不重画。
struct PillContent: Equatable {
    var name: String
    var disclosure: Bool?
    var look: MemberLook
    var isCaptain: Bool
    var layout: RailPillLayout
    var status: RailStatus
    var need: RailStatus?
    var askCount: Int
    var watermark: Double?
    /// 客户端里正开着的是不是他这一摊。
    var current: Bool
    var width: CGFloat
    var height: CGFloat
    var right: Bool
    /// 栏开着才让转圈、呼吸动；收着的时候看不见，不白转。
    var live: Bool
    var hot: Bool
    var peer: PeerPillContent? = nil
}

/// 一行：一粒深色玻璃胶囊，里面只有图标和名字。图标靠屏幕边，名字在内侧。
struct RailPill: View {
    let c: PillContent
    var measureAvatar: (CGRect) -> Void
    /// 阴影、角标、光晕、小白点会画到胶囊外面，四周留这么多。
    static let bleed: CGFloat = 28

    var body: some View {
        if let peer = c.peer { PeerRailPill(c: c, peer: peer, measureAvatar: measureAvatar) } else { memberBody }
    }

    @ViewBuilder private var memberBody: some View {
        let lead = c.layout.endPadding
        let label = Text(c.name)
            .font(.system(size: c.layout.fontSize, weight: c.layout.semibold ? .semibold : .medium))
            .foregroundStyle(.white.opacity(c.status == .off ? 0.75 : 1))
            .lineLimit(1)
            .fixedSize()
        let avatar = AvatarView(mark: c.look.mark, hue: c.look.hue, icon: c.look.icon, neutral: c.look.neutral, isCaptain: c.isCaptain, size: c.layout.avatar,
                                status: c.status, need: c.need, askCount: c.askCount, watermark: c.watermark,
                                showsState: true, badgeLeading: !c.right, animates: c.live)
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("planePill")) } action: { measureAvatar($0) }
            .overlay(alignment: c.right ? .trailing : .leading) {
                if c.current {       // 客户端里正开着他这一摊：头像外侧一粒小白点
                    Circle().fill(.white).frame(width: 4, height: 4)
                        .shadow(color: .white.opacity(0.8), radius: 3)
                        .offset(x: c.right ? 8.5 : -8.5)
                }
            }
        HStack(spacing: c.layout.spacing) {
            if !c.right, let open = c.disclosure { Image(systemName: open ? "chevron.down" : "chevron.right") }
            if c.right { label; avatar } else { avatar; label }
            if c.right, let open = c.disclosure { Image(systemName: open ? "chevron.down" : "chevron.right") }
        }
        .padding(.leading, c.right ? lead : 4)
        .padding(.trailing, c.right ? 4 : lead)
        .frame(width: c.width, height: c.height)
        .background(
            ZStack {
                GlassBackground(shape: Capsule())
                    .shadow(color: .black.opacity(0.26), radius: 10, y: 6)
                // 鼠标停在上面：叠一层淡白。不换玻璃的深浅，那样系统玻璃会整层重建、闪一下。
                Capsule().fill(.white.opacity(c.hot ? 0.08 : 0))
                    .animation(.easeOut(duration: 0.12), value: c.hot)
            }
        )
        .coordinateSpace(name: "planePill")
        .padding(Self.bleed)
        .environment(\.colorScheme, .dark)
    }
}

/// 屏幕边的小光点：只有「要你」的人才露，位置就是他在栏里的位置。
/// 挂题时不做无限帧刷新，避免无人操作时 FleetApp 持续占用 CPU。
private struct PeekDot: View {
    let color: Color
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private let pulse = State(initialValue: false)

    var body: some View {
        Circle().fill(color)
            .frame(width: 7, height: 7)
            .shadow(color: color, radius: 4)
            .scaleEffect(pulse.wrappedValue ? 1.12 : 1.0)
            .opacity(pulse.wrappedValue ? 1.0 : 0.85)
            .onAppear {
                guard !reduceMotion else { return }
                withAnimation(.easeInOut(duration: 0.9).repeatCount(3, autoreverses: true)) {
                    pulse.wrappedValue = true
                }
            }
    }
}

/// 一行排不下就折到下一行。
private struct FlowRow: Layout {
    var spacing: CGFloat = 5

    private func place(_ subviews: Subviews, width: CGFloat) -> (size: CGSize, origins: [CGPoint]) {
        var origins: [CGPoint] = []
        var x: CGFloat = 0, y: CGFloat = 0, lineHeight: CGFloat = 0, widest: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width {
                x = 0
                y += lineHeight + spacing
                lineHeight = 0
            }
            origins.append(CGPoint(x: x, y: y))
            x += size.width + spacing
            lineHeight = max(lineHeight, size.height)
            widest = max(widest, x - spacing)
        }
        return (CGSize(width: widest, height: y + lineHeight), origins)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        place(subviews, width: proposal.width ?? .infinity).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let origins = place(subviews, width: bounds.width).origins
        for (view, origin) in zip(subviews, origins) {
            view.place(at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y), proposal: .unspecified)
        }
    }
}

/// 停留卡里要写的东西。
struct CardModel: Equatable {
    var member: RailMember
    var crew: [RailMember]
    var lang: String
    /// 这块屏画不画灵动岛（不画的话题到客户端里答）。
    var island: Bool
}

/// The hover card opens the same review flow as the main roster.
private struct HoverCard: View {
    let model: CardModel
    let memberOperation: (String, String) -> Void
    /// 阴影画到卡片外面，四周留这么多。
    static let bleed: CGFloat = 30

    private var member: RailMember { model.member }
    private var crew: [RailMember] { model.crew }
    private var lang: String { model.lang }
    private var island: Bool { model.island }

    private func chip(_ text: String, color: Color = .white.opacity(0.8)) -> some View {
        Text(text).font(.system(size: 11)).foregroundStyle(color).lineLimit(1).fixedSize()
            .padding(.horizontal, 7).padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(.white.opacity(0.1)))
    }

    var body: some View {
        let line = StatusLine.of(member, lang: lang, island: island)
        let count: (RailStatus) -> Int = { status in crew.filter { $0.status == status }.count }
        let busy = crew.filter { $0.status != .idle && $0.status != .off }.prefix(5)
        let role = member.isSecretary ? L("书记", "Secretary", lang)
            : member.isDeputy ? L("副舰长", "Deputy", lang)
            : member.isCaptain ? L("舰长", "Captain", lang) : L("舰员", "Crew", lang)
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(member.name).font(.system(size: 14, weight: .semibold)).foregroundStyle(.white)
                Text([role, member.shownVendor, member.seatLabel, member.vendorHint(lang: lang)].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.55))
            }
            HStack(alignment: .top, spacing: 8) {
                Circle().fill(Tone.of(line.tone)).frame(width: 7, height: 7).padding(.top, 5)
                Text(line.main).font(.system(size: 12.5)).foregroundStyle(.white)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.top, 8)
            if let sub = line.sub {
                Text(sub).font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.55))
                    .padding(.leading, 15).padding(.top, 2)
            }
            if member.status != .off, let wm = member.watermark, wm >= 60 {
                Text(L("上下文用了 \(Int(wm))%\(wm >= 85 ? "，快满了" : "")", "Context \(Int(wm))% used\(wm >= 85 ? ", almost full" : "")", lang))
                    .font(.system(size: 11.5)).foregroundStyle(wm >= 85 ? Tone.hot : Tone.block)
                    .padding(.leading, 15).padding(.top, 6)
            }
            if !crew.isEmpty {
                FlowRow(spacing: 5) {
                    chip(L("舰员 \(crew.count)", "\(crew.count) crew", lang))
                    if count(.working) > 0 { chip(L("\(count(.working)) 在干活", "\(count(.working)) working", lang)) }
                    if count(.asking) > 0 { chip(L("\(count(.asking)) 等你定", "\(count(.asking)) need you", lang), color: Tone.ask) }
                    if count(.blocked) > 0 { chip(L("\(count(.blocked)) 卡住", "\(count(.blocked)) blocked", lang), color: Tone.block) }
                    if count(.receipt) > 0 { chip(L("\(count(.receipt)) 交了回执", "\(count(.receipt)) handed in", lang)) }
                }
                .padding(.top, 9)
            }
            HStack {
                Button(L("新增成员", "Add member", lang)) { memberOperation("create", member.key) }
                if member.canClose {
                    Button(L("关闭成员", "Close member", lang)) { memberOperation("close", member.key) }
                }
            }
            .controlSize(.small).padding(.top, 8)
            if !busy.isEmpty {
                Rectangle().fill(.white.opacity(0.16)).frame(height: 0.5).padding(.top, 10)
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(busy) { one in
                        HStack(alignment: .top, spacing: 7) {
                            Circle().fill(Tone.of(one.status)).frame(width: 6, height: 6).padding(.top, 4.5)
                            Text(one.name).foregroundStyle(.white.opacity(0.85)).fixedSize()
                            Text(StatusLine.of(one, lang: lang, island: island).main).foregroundStyle(.white.opacity(0.5)).lineLimit(1)
                        }
                        .font(.system(size: 11.5))
                    }
                }
                .padding(.top, 9)
            }
        }
        .padding(EdgeInsets(top: 12, leading: 14, bottom: 13, trailing: 14))
        .frame(width: RailEngine.cardWidth, alignment: .leading)
        .background(
            GlassBackground(shape: RoundedRectangle(cornerRadius: 18, style: .continuous), strong: true)
                .shadow(color: .black.opacity(0.32), radius: 18, y: 10)
        )
        .padding(Self.bleed)
        .environment(\.colorScheme, .dark)
    }
}

/// 屏幕边的小光点和「上面／下面还有几个要你」的提示牌。只看不点（点击由画布接）。
private struct RailChrome: View {
    @ObservedObject var engine: RailEngine

    var body: some View {
        let right = engine.side == .right
        let sign: CGFloat = right ? -1 : 1
        ZStack(alignment: right ? .topTrailing : .topLeading) {
            Color.clear
            if !engine.isOpen {
                ForEach(engine.rows.filter { $0.need != nil }) { row in
                    let y = min(max(RailEngine.padV + row.top + row.height / 2 - engine.scroll, RailEngine.padV + 4),
                                engine.contentHeight - RailEngine.padV - 4)
                    PeekDot(color: Tone.of(row.need ?? .asking))
                        .offset(x: sign * 3, y: y - 3.5)
                        .transition(.opacity)
                }
            }
            chip(count: engine.above, arrow: "▲")
                .offset(x: sign * RailCanvas.chipInset, y: RailEngine.padV - 26)
            chip(count: engine.below, arrow: "▼")
                .offset(x: sign * RailCanvas.chipInset, y: engine.contentHeight - RailEngine.padV + 4)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .environment(\.colorScheme, .dark)
        .allowsHitTesting(false)
    }

    @ViewBuilder
    private func chip(count: Int, arrow: String) -> some View {
        if engine.isOpen, count > 0 {
            Text("\(arrow) \(count)")
                .font(.system(size: 11, weight: .bold)).foregroundStyle(Tone.ask)
                .padding(.horizontal, 9).frame(height: RailCanvas.chipHeight)
                .background(GlassBackground(shape: Capsule(), strong: true))
        }
    }
}

/// 成员栏的画布。每一粒胶囊是一个单独的视图，内容只在数据变的时候重画；
/// 每一帧的放大、挪位置、淡入淡出直接改它图层的变换，不经过 SwiftUI。
/// （第一版每帧让 SwiftUI 把所有行重算一遍，主线程顶到一帧的上限，8% 的帧晚到，看着就是抖。）
@MainActor
final class RailCanvas: NSView {
    static let chipInset: CGFloat = 12
    static let chipHeight: CGFloat = 22

    private let engine: RailEngine
    private let feed: FleetFeed
    private var pills: [String: NSHostingView<RailPill>] = [:]
    private var avatarRects: [String: CGRect] = [:]
    private var shown: [String: PillContent] = [:]
    private let chrome: NSHostingView<RailChrome>
    private var card: NSHostingView<HoverCard>?
    private var cardModel: CardModel?
    private var cardSize: CGSize = .zero
    private var cardVisible = false
    var showEventForHover: ((String?) -> Bool)?
    private var pressed: String?

    private let seamHandle = SeamHandleView()
    private let moveDecoration = MoveModeWindowDecoration(frame: .zero)
    private var dragOffset: CGPoint?
    private var movedGrip = false
    var dragging: Bool { dragOffset != nil }
    var memberOperation: ((String, String) -> Void)?
    var contextMenu: (() -> NSMenu?)?
    var didDrop: ((CGPoint, CGFloat) -> Void)?

    init(engine: RailEngine, feed: FleetFeed) {
        self.engine = engine
        self.feed = feed
        chrome = NSHostingView(rootView: RailChrome(engine: engine))
        super.init(frame: .zero)
        wantsLayer = true
        chrome.sizingOptions = []
        chrome.autoresizingMask = [.width, .height]
        addSubview(chrome)
        addSubview(seamHandle)
        moveDecoration.isHidden = true
        addSubview(moveDecoration)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not supported")
    }

    override var isFlipped: Bool { true }

    // 浮在别的程序上面、不当前台的窗口，第一下点击也要算数。
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    /// 实际可交互的区域（成员条、移动模式框或接缝把手）；内侧透明带不接事件。
    var interactiveBounds: CGRect {
        if dragging { return bounds }
        if engine.moveMode {
            return moveZoneRect.insetBy(dx: -8, dy: -8).intersection(bounds)
        }
        if engine.isOpen {
            return moveZoneRect
        }
        if !seamHandle.isHidden {
            return seamHandle.frame.insetBy(dx: -4, dy: -6).intersection(bounds)
        }
        return .zero
    }

    func containsInteractivePoint(_ localPoint: CGPoint) -> Bool {
        interactiveBounds.contains(localPoint) || cardArea.contains(localPoint)
    }

    var cardArea: CGRect {
        guard engine.isOpen, !engine.moveMode, cardVisible, let card else { return .null }
        return card.frame.insetBy(dx: HoverCard.bleed - RailEngine.cardGap, dy: HoverCard.bleed)
    }

    // 点击、滚轮都由画布自己接：仅在实际可见的交互区命中，透明带穿透到底层应用。
    override func hitTest(_ point: NSPoint) -> NSView? {
        let local = superview != nil ? convert(point, from: superview) : point
        if cardArea.contains(local), let card, let hit = card.hitTest(local) { return hit }
        return containsInteractivePoint(local) ? self : nil
    }

    override func layout() {
        super.layout()
        sync()
    }

    private var moveZoneRect: CGRect {
        let w = min(bounds.width, engine.railWidth)
        let x = engine.side == .right ? max(0, bounds.width - w) : 0
        return CGRect(x: x, y: 0, width: w, height: bounds.height)
    }

    func refreshGrip() {
        moveDecoration.isHidden = !engine.moveMode
        moveDecoration.frame = moveZoneRect.insetBy(dx: -8, dy: -8).intersection(bounds)
        moveDecoration.update(title: L("成员栏", "Member bar", feed.language))

        let showHandle = engine.showsVisibleHandle && !engine.isOpen && !engine.moveMode && !engine.rows.isEmpty
        seamHandle.isHidden = !showHandle
        seamHandle.frame = engine.handleRect(in: bounds.size)
        let firstNeed = engine.rows.compactMap(\.need).first
        seamHandle.configure(side: engine.side, need: firstNeed, language: feed.language)

        window?.invalidateCursorRects(for: self)
    }

    override func resetCursorRects() {
        super.resetCursorRects()
        if engine.moveMode {
            addCursorRect(moveZoneRect, cursor: .openHand)
        } else if !seamHandle.isHidden {
            addCursorRect(seamHandle.frame, cursor: .pointingHand)
        }
    }

    override func rightMouseDown(with event: NSEvent) {
        guard let menu = contextMenu?() else { return }
        NSMenu.popUpContextMenu(menu, with: event, for: self)
    }

    // MARK: 内容变了

    /// 行、悬停、停留卡的内容变了：该重画的重画，位置摆回不放大时的样子，再套一遍这一帧的变换。
    func sync() {
        refreshGrip()
        let right = engine.side == .right
        let bleed = RailPill.bleed
        var alive: Set<String> = []
        for row in engine.rows {
            alive.insert(row.id)
            let m = row.member
            let content = PillContent(name: m.name, disclosure: row.disclosure, look: row.look, isCaptain: m.isCaptain, layout: RailPillLayout(m), status: m.status, need: row.need,
                                      askCount: row.askCount, watermark: m.watermark, current: row.current,
                                      width: row.width, height: row.height, right: right,
                                      live: engine.isOpen, hot: engine.hoverKey == row.id, peer: row.peerPill)
            let pill = RailPill(c: content) { [weak self, id = row.id] rect in self?.avatarRects[id] = rect }
            let host: NSHostingView<RailPill>
            if let old = pills[row.id] {
                host = old
                if shown[row.id] != content { host.rootView = pill }
            } else {
                host = NSHostingView(rootView: pill)
                host.sizingOptions = []
                host.wantsLayer = true
                host.alphaValue = 0
                addSubview(host, positioned: .below, relativeTo: chrome)
                pills[row.id] = host
            }
            host.toolTip = row.peer.map { RailPeers.tooltip($0, feed.language) }
                ?? [m.name, m.shownVendor, m.vendorHint(lang: feed.language)].filter { !$0.isEmpty }.joined(separator: " · ")
            shown[row.id] = content
            let x = row.originX(in: bounds.width, side: engine.side, itemWidth: row.width)
            let target = CGRect(x: x - bleed, y: RailEngine.padV + row.top - bleed,
                                width: row.width + 2 * bleed, height: row.height + 2 * bleed)
            if host.frame != target { host.frame = target }
        }
        for (key, host) in pills where !alive.contains(key) {
            host.removeFromSuperview()
            pills[key] = nil
            shown[key] = nil
            avatarRects[key] = nil
        }
        syncCard()
        apply()
    }

    private func syncCard() {
        let interactive = showEventForHover?(engine.cardOn ? engine.cardKey : nil) ?? false
        if engine.cardOn, !interactive, let key = engine.cardKey, let member = engine.members.first(where: { $0.key == key }) {
            let model = CardModel(member: member,
                                  crew: member.isCaptain ? RailRoster.crew(of: member, in: engine.members) : [],
                                  lang: feed.language, island: feed.islandDraws)
            if model != cardModel {
                cardModel = model
                let host: NSHostingView<HoverCard>
                let view = HoverCard(model: model) { [weak self] action, key in self?.memberOperation?(action, key) }
                if let old = card {
                    host = old
                    host.rootView = view
                } else {
                    host = FirstMouseHostingView(rootView: view)
                    host.wantsLayer = true
                    host.alphaValue = 0
                    addSubview(host)
                    card = host
                }
                cardSize = host.fittingSize
                host.setFrameSize(cardSize)
            }
        } else {
            cardModel = nil
        }
        let visible = cardModel != nil
        if visible != cardVisible, let card {
            cardVisible = visible
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.14
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                card.animator().alphaValue = visible ? 1 : 0
            }
        }
    }

    // MARK: 每一帧

    /// 把这一帧的放大、位移、透明度套到每粒胶囊的图层上。
    /// 纸飞机的落点：把栏滑出来，返回这位成员的头像（靠屏幕边那一头）在屏幕上的位置。
    func openForLanding(on key: String) -> CGRect? {
        guard let window, let pose = engine.openForLanding(on: key) else { return nil }
        let row = pose.row
        pills[row.id]?.layoutSubtreeIfNeeded()
        guard let avatar = avatarRects[row.id] else { return nil }
        let scale = pose.scale
        let origin = row.originX(in: bounds.width, side: engine.side, itemWidth: row.width * scale)
        let rect = CGRect(x: origin + avatar.minX * scale, y: pose.top + avatar.minY * scale,
                          width: avatar.width * scale, height: avatar.height * scale)
        return window.convertToScreen(convert(rect, to: nil))
    }

    func apply() {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let right = engine.side == .right
        let bleed = RailPill.bleed
        for row in engine.rows {
            guard let host = pills[row.id], let layer = host.layer else { continue }
            let s = row.scale * (pressed == row.id ? 0.96 : 1)
            // 绕着靠屏幕边那一侧的上角放大（图层的原点在视图左上角）。
            let cx = right ? bleed + row.width : bleed
            layer.setAffineTransform(CGAffineTransform(a: s, b: 0, c: 0, d: s,
                                                       tx: cx * (1 - s) + row.tx,
                                                       ty: bleed * (1 - s) + row.dy - engine.scroll))
            let alpha = CGFloat(row.opacity)
            if host.alphaValue != alpha { host.alphaValue = alpha }
        }
        if engine.cardOn, let card {         // 停留卡跟着那一行走，在栏的内侧，且不出窗口边界（不跨双屏接缝）
            let b = HoverCard.bleed
            let h = cardSize.height - 2 * b
            let y = min(max(engine.cardY - h / 2, 4), max(4, engine.contentHeight - h - 4))
            let rawX = right ? bounds.width - engine.cardInset - RailEngine.cardWidth : engine.cardInset
            let maxX = max(4, bounds.width - RailEngine.cardWidth - 4)
            let x = min(max(rawX, 4), maxX)
            let origin = CGPoint(x: x - b, y: y - b)
            if card.frame.origin != origin { card.setFrameOrigin(origin) }
        }
        CATransaction.commit()
    }

    // MARK: 鼠标

    /// 点在哪个提示牌上（true 是上面那个）。
    private func chipHit(_ p: CGPoint) -> Bool? {
        guard engine.isOpen else { return nil }
        let right = engine.side == .right
        let inX = right ? (p.x >= bounds.width - Self.chipInset - 64 && p.x <= bounds.width - 4)
                        : (p.x >= 4 && p.x <= Self.chipInset + 64)
        guard inX else { return nil }
        let upY = RailEngine.padV - 26
        let downY = engine.contentHeight - RailEngine.padV + 4
        if engine.above > 0, p.y >= upY - 3, p.y <= upY + Self.chipHeight + 3 { return true }
        if engine.below > 0, p.y >= downY - 3, p.y <= downY + Self.chipHeight + 3 { return false }
        return nil
    }

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        if engine.moveMode && moveZoneRect.contains(p) {
            dragOffset = event.locationInWindow
            movedGrip = false
            NSCursor.closedHand.push()
            return
        }
        if !seamHandle.isHidden && seamHandle.frame.insetBy(dx: -4, dy: -6).contains(p) {
            engine.openImmediately()
            return
        }
        if let up = chipHit(p) {
            engine.scrollToHidden(up: up)
            return
        }
        pressed = engine.hoverKey
        apply()
    }

    override func mouseDragged(with event: NSEvent) {
        guard let offset = dragOffset, let window else { return }
        let point = window.convertPoint(toScreen: event.locationInWindow)
        movedGrip = true
        window.setFrameOrigin(CGPoint(x: point.x - offset.x, y: point.y - offset.y))
        engine.windowFrame = window.frame
    }

    override func mouseUp(with event: NSEvent) {
        if dragOffset != nil, let window {
            let dropPoint = window.convertPoint(toScreen: event.locationInWindow)
            dragOffset = nil
            NSCursor.pop()
            if movedGrip { didDrop?(dropPoint, window.frame.maxY) }
            return
        }
        let key = pressed
        pressed = nil
        apply()
        guard let key, engine.hoverKey == key else { return }
        if shown[key]?.disclosure != nil, let pill = pills[key] {
            let x = pill.convert(event.locationInWindow, from: nil).x
            let threshold = RailPill.bleed + 32
            if key == "@unassigned" || (engine.side == .left ? x < threshold : x > pill.bounds.width - threshold) {
                engine.onToggleGroup?(key)
                return
            }
        }
        engine.activate(key)
    }

    override func scrollWheel(with event: NSEvent) {
        engine.scrollBy(event.scrollingDeltaY)
    }
}

/// 双屏接缝边（如 LG 副屏左边 x=1512）常驻的磨砂细把手：点一下或悬停即弹出。
@MainActor
private final class SeamHandleView: NSView {
    private var side: DrawerSide = .left
    private var need: RailStatus?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override var isFlipped: Bool { true }

    func configure(side: DrawerSide, need: RailStatus?, language: String) {
        let changed = self.side != side || self.need != need
        self.side = side
        self.need = need
        toolTip = L("点击或悬停展开成员栏", "Click or hover to open member bar", language)
        if changed { needsDisplay = true }
    }

    override func draw(_ dirtyRect: NSRect) {
        let rect = bounds.insetBy(dx: 0.75, dy: 0.75)
        guard rect.width > 2, rect.height > 8 else { return }
        let radius = rect.width / 2
        let pill = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
        NSColor(white: 0.10, alpha: 0.90).setFill()
        pill.fill()

        let accent: NSColor
        switch need {
        case .asking:
            accent = NSColor(srgbRed: 0.77, green: 0.64, blue: 1.0, alpha: 0.95)
        case .blocked:
            accent = NSColor(srgbRed: 0.97, green: 0.73, blue: 0.24, alpha: 0.95)
        case .receipt:
            accent = NSColor(srgbRed: 0.25, green: 0.86, blue: 0.53, alpha: 0.95)
        default:
            accent = NSColor.white.withAlphaComponent(0.65)
        }

        let borderColor = need != nil ? accent.withAlphaComponent(0.75) : NSColor.white.withAlphaComponent(0.34)
        borderColor.setStroke()
        pill.lineWidth = 1.1
        pill.stroke()

        let barH = min(28, rect.height * 0.38)
        let barRect = NSRect(x: rect.midX - 1.5, y: rect.midY - barH / 2 - 5, width: 3, height: barH)
        let barPath = NSBezierPath(roundedRect: barRect, xRadius: 1.5, yRadius: 1.5)
        accent.setFill()
        barPath.fill()

        let arrow = NSBezierPath()
        let cy = rect.midY + barH / 2 + 4
        let cx = rect.midX
        if side == .left {
            arrow.move(to: NSPoint(x: cx - 2, y: cy - 3.5))
            arrow.line(to: NSPoint(x: cx + 2, y: cy))
            arrow.line(to: NSPoint(x: cx - 2, y: cy + 3.5))
        } else {
            arrow.move(to: NSPoint(x: cx + 2, y: cy - 3.5))
            arrow.line(to: NSPoint(x: cx - 2, y: cy))
            arrow.line(to: NSPoint(x: cx + 2, y: cy + 3.5))
        }
        arrow.lineWidth = 1.5
        arrow.lineCapStyle = .round
        arrow.lineJoinStyle = .round
        NSColor.white.withAlphaComponent(0.85).setStroke()
        arrow.stroke()
    }
}

// MARK: - 窗口

/// 成员栏：独立贴在屏幕左边或右边，在接缝边露出细把手，点一下或悬停即滑出。
@MainActor
final class MemberDrawer: NSPanel {
    private let preferences: DisplayPreferences
    private var wanted = false
    private var isPlacing = false
    var memberOperation: ((String, String) -> Void)?
    var contextMenu: (() -> NSMenu?)?

    private var edgeCanvas: NSView?
    let dockBar = DockedMemberBar()
    private(set) weak var composer: ModulePanel?
    private(set) var bubblePanel: NSPanel?
    private var bubbleSize=CGSize.zero
    private var bubbleFade: Task<Void,Never>?
    private var detailView: WKWebView?
    private(set) var dockDetailPanel: NSPanel?
    var dockContentWindow: NSWindow? { usesDetail ? dockDetailPanel : self }
    static let positionsKey="fleet.composer.accessoryPositions"
    private var freePositions: [String:String] {
        get { preferences.defaults.dictionary(forKey:Self.positionsKey) as? [String:String] ?? [:] }
        set { preferences.defaults.set(newValue,forKey:Self.positionsKey) }
    }
    var freeEdge: ((String) -> ComposerScreenEdge?)?
    var isComposerTucked: (() -> Bool)?
    var isComposerAssemblyWindow: ((NSWindow) -> Bool)?
    var composerOrbFrame: (() -> CGRect?)?
    var shiftComposerGroup: ((CGPoint) -> Void)?
    var isFreeFloatingMembers: Bool { freePositions["members"] != nil }
    func freeWindow(_ anchor: String) -> NSWindow? {
        guard composer != nil else { return nil }
        if anchor == "rail.members", freePositions["members"] != nil { return self }
        if anchor == "rail.questions", freePositions["questions"] != nil { return dockDetailPanel }
        return nil
    }
    private var detailGrip=ModuleGrip()
    private func fittedAccessory(_ key:String, attached:CGRect) -> CGRect {
        let origin=freePositions[key].map(NSPointFromString) ?? attached.origin
        let desired=CGRect(origin:origin,size:attached.size)
        return ModuleLayout.visibleFrame(desired,anchoredAt:desired,screens:DisplayEnvironment.screens.map(\.display))
    }
    private func moveAccessory(_ key:String,to point:CGPoint,final:Bool,window:NSWindow) {
        guard let composer else {return}
        freeEdge?("rail." + key)?.reset()
        var frame=window.frame
        frame.origin=CGPoint(x:point.x-frame.width/2,y:point.y-frame.height/2)
        frame=ModuleLayout.visibleFrame(frame,anchoredAt:frame,screens:DisplayEnvironment.screens.map(\.display))
        window.setFrame(frame,display:true)
        guard final else {return}
        let targetSide = DockedMemberBar.side(at: point, around: composer.frame)
        let anchor = (key == "members" ? attachedColumn?(targetSide) : nil) ?? composer.frame
        if frame.intersects(anchor.insetBy(dx:-55,dy:-55)) {
            freePositions.removeValue(forKey:key)
            if key=="members" {setDockSide(DockedMemberBar.side(at:point,around:anchor))}
        } else {freePositions[key]=NSStringFromPoint(frame.origin)}
        renderDock()
        if freePositions[key] != nil {
            freeEdge?("rail." + key)?.landed()
            freePositions[key] = NSStringFromPoint(window.frame.origin)
        }
    }
    var dockSide: SeamDetector.Edge {
        SeamDetector.Edge(rawValue:preferences.defaults.string(forKey:"fleet.composer.railSide") ?? "") ?? .top
    }
    func setDockSide(_ side: SeamDetector.Edge) {
        preferences.defaults.set(side.rawValue,forKey:"fleet.composer.railSide")
        dockBar.side = side
        dockAction?("side",["side":side.rawValue])
        renderDock()
    }
    func attachMembersToSide(_ side: SeamDetector.Edge) {
        freeEdge?("rail.members")?.reset()
        freePositions.removeValue(forKey: "members")
        setDockSide(side)
    }
    private var dockGroups = [String:String]()
    private var membersWanted = false
    private var dockMode = "hidden"
    private var attachedMembersVisible: Bool {
        preferences.visible && ComposerAccessory.members.visible(in: preferences.defaults)
            && membersWanted && freePositions["members"] == nil
    }
    var dockExpanded: Bool {
        composer != nil && (dockEditing || bubbleSize.width > 0
            || (usesDetail && freePositions["questions"] == nil))
    }
    var dockActivity: (() -> Void)?
    var seamsChanged: (() -> Void)?
    var attachedColumn: ((SeamDetector.Edge) -> CGRect?)?
    var attachedFrames:[CGRect] {
        guard !dockEditing, composer != nil, isComposerTucked?() != true else {return []}
        var frames:[CGRect]=[]
        if attachedMembersVisible {frames.append(frame)}
        if usesDetail && freePositions["questions"]==nil,let detail=dockDetailPanel {frames.append(detail.frame)}
        return frames
    }
    private var dockEditing = false
    private var detailHeight: CGFloat = 120
    private var dockMonitors: [Any] = []
    /// Bumped when a fade is superseded. A redundant hide must not bump it, or the order-out is dropped.
    private var fadeGeneration = 0
    private var hideAnimating = false
    private var dockWantsVisible = false
    var dockAction: ((String, [String: String]) -> Void)?

    private var dockOutsideClick: Any?
    var dockOutsideClickInstalled: Bool { dockOutsideClick != nil }

    func dismissDockIfPossible() {
        guard (composer?.firstResponder as? NSTextInputClient)?.hasMarkedText() != true else { return }
        dockAction?("dismiss", [:])
    }

    private func syncDockOutsideClick() {
        let needsMonitor = composer != nil && fleetFeatures.dockDismiss.enabled
        if needsMonitor && dockOutsideClick == nil {
            dockOutsideClick = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]) { [weak self] _ in
                MainActor.assumeIsolated { self?.dismissDockIfPossible() }
            }
        } else if !needsMonitor, let dockOutsideClick {
            NSEvent.removeMonitor(dockOutsideClick)
            self.dockOutsideClick = nil
        }
    }

    func dock(to panel: ModulePanel?) {
        guard composer !== panel || (panel == nil && edgeCanvas != nil) else { return }
        dockMonitors.forEach(NSEvent.removeMonitor)
        dockMonitors.removeAll()
        for key in ["rail.members","rail.questions"] { freeEdge?(key)?.reset() }
        fadeGeneration += 1
        hideAnimating = false
        orderOut(nil)
        alphaValue = 1
        dockMode = "hidden"
        composer = panel
        syncDockOutsideClick()
        syncMonitors()
        syncAnimationTimer()
        membersWanted = false
        dockDetailPanel?.orderOut(nil)
        guard let panel else {
            level = .floating
            appearance = NSAppearance(named: .darkAqua)
            bubbleFade?.cancel(); bubblePanel?.orderOut(nil); bubblePanel=nil; bubbleSize = .zero
            detailView = nil
            planeOverlay?.close(); planeOverlay = nil
            lastPlaneSurfaceMode = ""
            dockAction?("planeSurface", ["mode": "none"])
            if let edgeCanvas { contentView = edgeCanvas }
            edgeCanvas = nil
            dockBar.install(nil)
            refreshPreferences()
            return
        }
        syncDockedLevel(panel.level)
        appearance = panel.appearance
        if let raw = freePositions["members"] {
            let origin = NSPointFromString(raw)
            let sample = DockedMemberBar.frame(above: panel.frame, side: dockSide)
            let savedRect = CGRect(origin: origin, size: sample.size)
            if savedRect.intersects(panel.frame.insetBy(dx: -55, dy: -55)) {
                freePositions.removeValue(forKey: "members")
                let healedSide = DockedMemberBar.side(at: CGPoint(x: savedRect.midX, y: savedRect.midY), around: panel.frame)
                preferences.defaults.set(healedSide.rawValue, forKey: "fleet.composer.railSide")
            }
        }
        if edgeCanvas == nil { edgeCanvas = contentView }
        eventCard?.reset()
        engine.close()
        contentView = dockBar
        ignoresMouseEvents = PreviewCapture.floatingPlaneDemo
        dockEditing = panel.editing
        dockBar.language = feed.language
        dockBar.side = dockSide
        dockAction?("side",["side":dockSide.rawValue])
        dockBar.dragToSide = { [weak self] point, final in
            guard let self else {return};moveAccessory("members",to:point,final:final,window:self)
        }
        dockBar.edit(panel, active: dockEditing)
        let mask: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let monitor = NSEvent.addLocalMonitorForEvents(matching: mask.union(.keyDown), handler: { [weak self] event in
            guard let self, (isVisible || dockDetailPanel?.isVisible == true), !dockEditing else { return event }
            if event.type == .keyDown {
                if event.keyCode == 53 { dismissDockIfPossible() }
            } else if event.window !== self && event.window !== composer && event.window !== dockDetailPanel && event.window !== bubblePanel
                && event.window.map({ isComposerAssemblyWindow?($0) == true }) != true {
                dismissDockIfPossible()
            }
            return event
        }) { dockMonitors.append(monitor) }
        renderDock()
    }

    func syncDockedLevel(_ panelLevel: NSWindow.Level) {
        guard composer != nil else { return }
        level = panelLevel
        dockDetailPanel?.level = panelLevel
        bubblePanel?.level = panelLevel
        planeOverlay?.syncLevel(above: panelLevel)
    }

    func setBubbleView(_ view:WKWebView) {
        let panel=DockContentPanel(contentRect:.zero,styleMask:[.borderless,.nonactivatingPanel],backing:.buffered,defer:false)
        panel.collectionBehavior=collectionBehavior;panel.hidesOnDeactivate=false;panel.level=level
        panel.isOpaque=false;panel.backgroundColor = .clear;panel.hasShadow=false
        bubblePanel?.orderOut(nil);bubblePanel=panel;panel.contentView=view
        placeDock()
        if bubbleSize.width > 0 {panel.orderFrontRegardless()}
    }

    /// 纸飞机绕着浮动输入框飞的那一层（见 `PlaneOverlay`）：这里只管把它跟着输入框摆好。
    private(set) var planeOverlay: PlaneOverlay?
    private var planesActive = true
    private var lastPlaneSurfaceMode = ""
    func setPlaneView(_ view: WKWebView) {
        planeOverlay?.close()
        planeOverlay = PlaneOverlay(view: view, above: level, behavior: collectionBehavior)
        planeOverlay?.active = planesActive
        lastPlaneSurfaceMode = ""
        lastPlaneLayout = nil
        placeDock()
    }

    private func notifyPlaneSurface(_ mode: String) {
        guard lastPlaneSurfaceMode != mode else { return }
        lastPlaneSurfaceMode = mode
        dockAction?("planeSurface", ["mode": mode])
    }

    private var lastPlaneLayout: PlaneOverlay.Layout?

    private func updatePlaneOverlay() {
        guard let composer else {
            notifyPlaneSurface("none")
            return
        }
        let orb = composerOrbFrame?()
        let anchor = orb ?? composer.frame
        let visible = orb != nil || (composer.isVisible && composer.alphaValue > 0.01 && isComposerTucked?() != true)
        let mode = orb != nil ? "orb" : (visible ? "composer" : "tucked")
        if let overlay = planeOverlay {
            var members: CGRect?
            if mode == "composer", dockWantsVisible, engine.sidebarKeys?.isEmpty == false,
               freeEdge?("rail.members")?.tucked != true, let view = dockBar.memberView, view.window === self {
                members = convertToScreen(view.convert(view.bounds, to: nil))
            }
            let chat = mode == "composer" ? composer.parent?.childWindows?.compactMap { $0 as? ModulePanel }
                .first { $0.moduleID == "member" && $0.isVisible && $0.alphaValue > 0.01 }?.frame : nil
            overlay.place(around: anchor, including: members, chat: chat, visible: visible)
            let layout = PlaneOverlay.Layout(frame: overlay.frame, composer: anchor, members: members, chat: chat)
            if layout != lastPlaneLayout, let data = try? JSONEncoder().encode(layout) {
                lastPlaneLayout = layout
                dockAction?("planeLayout", ["geometry": String(decoding: data, as: UTF8.self)])
            }
        }
        notifyPlaneSurface(mode)
    }

    func setDockDetail(_ view: WKWebView) {
        detailView = view
        if dockDetailPanel == nil {
            let panel = DockContentPanel(contentRect:.zero,styleMask:[.borderless,.nonactivatingPanel],backing:.buffered,defer:false)
            panel.isOpaque = false; panel.backgroundColor = .clear; panel.hasShadow = false
            panel.collectionBehavior = collectionBehavior; panel.level = level; panel.hidesOnDeactivate = false
            dockDetailPanel = panel
        }
        renderDock()
    }

    func releaseWebView(_ view: WKWebView) {
        if dockBar.memberView === view {
            dockBar.install(nil)
        }
        if bubblePanel?.contentView === view {
            bubbleFade?.cancel()
            bubblePanel?.orderOut(nil)
            bubblePanel?.contentView = nil
            bubblePanel = nil
            bubbleSize = .zero
        }
        if planeOverlay?.view === view {
            planeOverlay?.close()
            planeOverlay = nil
        }
        if detailView === view {
            if dockDetailPanel?.contentView === view {
                dockDetailPanel?.orderOut(nil)
                dockDetailPanel?.contentView = nil
            }
            detailView = nil
        }
    }

    func editDock(_ active: Bool) {
        guard let composer, dockEditing != active else { return }
        dockEditing = active
        dockBar.edit(composer, active: active)
        renderDock()
    }

    func receiveDock(_ body: [String: Any]) {
        if let id = body["planeMeasure"] as? String {
            placeDock()
            dockAction?("planeMeasure", ["key": id])
            return
        }
        if let on = body["planes"] as? Bool {       // 浮动输入框周围这会儿有没有纸飞机
            planesActive = on
            planeOverlay?.active = on
            if composer != nil { placeDock() }
        }
        if let rows = body["sidebarRows"] as? [[String:Any]] {
            engine.syncSidebar(rows)
            feed.sidebarOrder = rows.compactMap { $0["key"] as? String }
            dockBar.setRows(rows)
            dockGroups.removeAll()
            for row in rows where row["lead"] as? Bool == true {
                if let key = row["key"] as? String { dockGroups[key] = row["open"] as? Bool == true ? "open" : "closed" }
            }
            if composer != nil { placeDock() }
        }
        if let action = body["memberOperation"] as? String {
            memberOperation?(action, body["key"] as? String ?? "")
            return
        }
        if let key = body["memberMenu"] as? String { dockBar.showMenu(for:key); return }
        if let keys = body["memberOverflow"] as? [String] { dockBar.showOverflow(keys,groups:dockGroups); return }
        if ComposerAccessory.bubbles.visible(in: preferences.defaults), let size=body["bubbleSize"] as? [String:CGFloat] {
            let next=CGSize(width:size["width"] ?? 0,height:size["height"] ?? 0)
            if next != bubbleSize {
                bubbleSize=next; bubbleFade?.cancel()
                if next.width>0 { bubblePanel?.alphaValue=1;placeDock();bubblePanel?.orderFrontRegardless() }
                else if let panel=bubblePanel {
                    NSAnimationContext.runAnimationGroup { context in context.duration=0.18; panel.animator().alphaValue=0 }
                    bubbleFade=Task { try? await Task.sleep(for:.milliseconds(180));if !Task.isCancelled {panel.orderOut(nil)} }
                }
                dockActivity?()
            }
        }
        guard composer != nil, let mode = body["mode"] as? String else { return }
        let nextMembers = body["membersVisible"] as? Bool ?? (mode == "members")
        if isComposerTucked?() == true && (mode == "members" || mode == "hidden") {
            dockMode = "hidden"
            membersWanted = nextMembers
            if isVisible { orderOut(nil) }
            if dockDetailPanel?.isVisible == true { dockDetailPanel?.orderOut(nil) }
            return
        }
        dockMode = mode
        membersWanted = nextMembers
        dockActivity?()
        detailHeight = max(40, body["height"] as? CGFloat ?? 120)
        renderDock()
    }

    private var usesDetail: Bool { ["questions", "bubbles", "conversation", "quota"].contains(dockMode) }

    private var columnAnchor: CGRect? {
        let side = dockSide
        guard !dockEditing, freePositions["members"] == nil else { return nil }
        return attachedColumn?(side == .right ? .right : .left)
    }

    func syncMemberColumn() {
        guard membersWanted, let anchor = columnAnchor else { return }
        if anchor.minY != frame.minY || anchor.height != frame.height { placeDock() }
    }

    func placeDock() {
        guard let composer else { return }
        let tucked = isComposerTucked?() == true
        if tucked {
            if isVisible { orderOut(nil) }
            if dockDetailPanel?.isVisible == true { dockDetailPanel?.orderOut(nil) }
            if bubbleSize.width == 0 {
                updatePlaneOverlay()
                return
            }
        }
        var rect = DockedMemberBar.frame(above: columnAnchor ?? composer.frame, side: dockSide)
        if dockSide == .left || dockSide == .right {
            rect.size.width = min(dockBar.preferredWidth, (composer.screen?.visibleFrame.width ?? 1000) / 3)
            if dockSide == .left { rect.origin.x = composer.frame.minX - rect.width }
        }
        if dockEditing {
            switch dockSide {
            case .top: rect.origin.y+=8
            case .bottom: rect.origin.y-=8
            case .left: rect.origin.x-=8
            case .right: rect.origin.x+=8
            }
        } else if attachedMembersVisible && !tucked && !composer.edgeTransition,
                  let visible = DisplayGeometry.hostScreen(
                      for: composer.frame,
                      among: composer.constraintDisplays.isEmpty ? DisplayEnvironment.screens.map(\.display) : composer.constraintDisplays
                  )?.visible
        {
            // Keep docked member bar and composer flush side-by-side instead of clamping them onto each other.
            var shift = CGPoint.zero
            if dockSide == .left, rect.minX < visible.minX { shift.x = visible.minX - rect.minX }
            else if dockSide == .right, rect.maxX > visible.maxX { shift.x = visible.maxX - rect.maxX }
            else if dockSide == .top, rect.maxY > visible.maxY { shift.y = visible.maxY - rect.maxY }
            else if dockSide == .bottom, rect.minY < visible.minY { shift.y = visible.minY - rect.minY }
            if shift != .zero {
                shiftComposerGroup?(shift)
                rect = rect.offsetBy(dx: shift.x, dy: shift.y)
            }
        }
        // 在 shiftComposerGroup 挪完输入框后再摆飞机层，避免靠边防重叠位移后飞机小窗滞后错位。
        rect=fittedAccessory("members",attached:rect)
        if usesDetail && !tucked {
            let detailAnchor = attachedColumn?(dockSide == .right ? .right : .left) ?? composer.frame
            let topEdge = (attachedMembersVisible && dockSide == .top) ? max(detailAnchor.maxY, rect.maxY) : detailAnchor.maxY
            let bottomEdge = (attachedMembersVisible && dockSide == .bottom) ? min(detailAnchor.minY, rect.minY) : detailAnchor.minY
            var top = DockedMemberBar.frame(above: detailAnchor)
            top.origin.y = topEdge
            top.size.height = min(detailHeight,floor((composer.screen?.visibleFrame.height ?? 800) / 2))
            if let bounds=composer.screen?.visibleFrame,top.maxY>bounds.maxY {
                let above=bounds.maxY-top.minY
                if dockMode != "quota" && above >= min(top.height,96) {
                    top.size.height=above
                } else {top.origin.y=bottomEdge-top.height}
            }
            top=fittedAccessory("questions",attached:top)
            if freeEdge?("rail.questions")?.inTransition != true, dockDetailPanel?.frame != top { dockDetailPanel?.setFrame(top,display:true) }
        }
        if !tucked, freeEdge?("rail.members")?.inTransition != true, frame != rect { setFrame(rect, display: true) }
        updatePlaneOverlay()
        if let bubblePanel, bubbleSize.width>0 {
            let c=composer.frame, v=composer.screen?.visibleFrame ?? c
            let w=min(bubbleSize.width,c.width*0.7),h=min(bubbleSize.height,v.height)
            var top=c.maxY
            if attachedMembersVisible && dockSide == .top {top=max(top,rect.maxY)}
            if usesDetail,let detail=dockDetailPanel,detail.isVisible,detail.frame.minY >= c.maxY - 1 {top=max(top,detail.frame.maxY)}
            var result=CGRect(x:c.minX,y:top+8,width:w,height:h)
            if result.maxY>v.maxY {
                var bottom=c.minY
                if attachedMembersVisible && dockSide == .bottom {bottom=min(bottom,rect.minY)}
                if usesDetail,let detail=dockDetailPanel,detail.isVisible,detail.frame.maxY <= c.minY + 1 {bottom=min(bottom,detail.frame.minY)}
                result.origin.y=bottom-h-8
            }
            if result.minY<v.minY { result.origin=CGPoint(x:c.maxX+8<=v.maxX-w ? c.maxX+8 : c.minX-w-8,y:c.midY-h/2) }
            result.origin.x=min(max(v.minX,result.minX),v.maxX-w);result.origin.y=min(max(v.minY,result.minY),v.maxY-h)
            if bubblePanel.frame != result {bubblePanel.setFrame(result,display:true)}
        }
    }

    func renderDock() {
        guard let composer else { return }
        let tucked = isComposerTucked?() == true
        let composerShown = composer.isVisible && composer.alphaValue > 0 && !tucked
        let visible = preferences.visible && ComposerAccessory.members.visible(in: preferences.defaults) && composerShown && (dockEditing || membersWanted || freePositions["members"] != nil)
        dockWantsVisible = visible
        let showDetail = usesDetail && composerShown
        if !visible { freeEdge?("rail.members")?.restoreForLayout() }
        if !showDetail { freeEdge?("rail.questions")?.restoreForLayout() }
        let view: NSView = dockBar
        if contentView !== view { contentView = view }
        placeDock()
        if showDetail, let detailView, let dockDetailPanel {
            if dockDetailPanel.contentView !== detailView { dockDetailPanel.contentView = detailView }
            if dockEditing && dockMode=="questions" {
                detailGrip.targetPanel=composer;detailGrip.displayTitle=L("题目列表","Questions",feed.language)
                detailGrip.positionDock={ [weak self,weak dockDetailPanel] point,final in
                    guard let self,let dockDetailPanel else {return};moveAccessory("questions",to:point,final:final,window:dockDetailPanel)
                }
                if detailGrip.superview !== detailView {detailView.addSubview(detailGrip)}
                detailGrip.autoresizingMask=[.width,.height];detailGrip.frame=detailView.bounds;detailGrip.isHidden=false
            } else {detailGrip.isHidden=true}
            if !dockDetailPanel.isVisible { dockDetailPanel.orderFrontRegardless();placeDock() }
        } else { dockDetailPanel?.orderOut(nil) }
        seamsChanged?()
        if visible && hideAnimating { cancelDockFade() }
        if visible, freeEdge?("rail.members")?.inTransition == true { return }
        if visible && !isVisible {
            alphaValue = 1; orderFrontRegardless()
            if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
                let fade = CABasicAnimation(keyPath:"opacity")
                fade.fromValue = 0; fade.toValue = 1; fade.duration = 0.14
                contentView?.layer?.add(fade, forKey:"reveal")
            }
        }
        for key in ["rail.members","rail.questions"] {
            if let window = freeWindow(key), window.isVisible, let controller = freeEdge?(key), controller.edge == nil {
                controller.landed()
            }
        }
        if !visible && !isVisible {
            if hideAnimating { cancelDockFade() }
            return
        }
        fadeDock(to: visible)
    }

    /// Drop a fade so its completion cannot order the bar out after a newer decision.
    private func cancelDockFade() {
        fadeGeneration += 1
        hideAnimating = false
    }

    /// Fade, then order out only if this hide is still the latest decision.
    /// A second hide while one is running must not restart the clock: unrelated preference
    /// writes call `renderDock` again, and restarting forever never reaches order-out.
    private func fadeDock(to visible: Bool) {
        if !visible && hideAnimating {
            if alphaValue <= 0.01 && isVisible {
                cancelDockFade()
                orderOut(nil)
            }
            return
        }
        fadeGeneration += 1
        let generation = fadeGeneration
        if !visible { hideAnimating = true }
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        NSAnimationContext.runAnimationGroup { context in
            context.duration = reduce ? 0 : 0.14
            animator().alphaValue = visible ? 1 : 0
        } completionHandler: { [weak self] in
            Task { @MainActor in
                guard let self, self.fadeGeneration == generation, !visible, !self.dockWantsVisible else { return }
                self.hideAnimating = false
                self.orderOut(nil)
            }
        }
        guard !visible else { return }
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .milliseconds(180))
            guard let self, self.fadeGeneration == generation, !self.dockWantsVisible, self.isVisible else { return }
            self.hideAnimating = false
            self.orderOut(nil)
        }
    }
    let engine: RailEngine
    private let feed: FleetFeed
    private var link: CADisplayLink?
    private var watchID: UUID?
    private var scrollMonitor: Any?
    private var bag: Set<AnyCancellable> = []
    private var selfTest: RailSelfTest?
    private var railMenuTracking = false
    private var railEscape: Any?
    private var eventCard: RailEventCard?

    /// 点了某个成员（键、名字）。
    var onOpenMember: ((String, String) -> Void)?
    /// 点了外舰书记那一行（对方 id）。
    var onOpenPeer: ((String) -> Void)?

    /// 外舰书记，排在本舰队成员后面。
    func setPeers(_ peers: [PeerChatPeer]) {
        engine.setPeers(peers, language: feed.language)
    }

    init(env: FleetEnv, feed: FleetFeed, preferences: DisplayPreferences = DisplayEnvironment.preferences) {
        self.feed = feed
        self.preferences = preferences
        let screens = DisplayEnvironment.screens.map(\.display)
        engine = RailEngine(side: DisplayEnvironment.layoutStore.drawerSide(among: screens))
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 200),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )

        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        level = .floating
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isFloatingPanel = true
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        isReleasedWhenClosed = false
        appearance = NSAppearance(named: .darkAqua)

        let host = RailCanvas(engine: engine, feed: feed)
        contentView = host
        feed.onRailEvents = { [weak self] events in self?.eventsForVisibleBar()?.receive(events) }
        let receiveVisible = feed.onRailEvents
        feed.onRailEvents = { [weak self] events in
            guard let self, wanted else { return }
            if isVisible {
                receiveVisible?(events)
            } else {
                let matters = events.filter { $0.matterID != nil }
                guard !matters.isEmpty else { return }
                if eventCard == nil { eventCard = RailEventCard(drawer: self, feed: self.feed) }
                eventCard?.receive(matters)
            }
        }
        host.showEventForHover = { [weak self] key in
            guard let self else { return false }
            if let eventCard { return eventCard.hover(key) }
            guard key != nil, !feed.state.questions.isEmpty else { return false }
            return eventsForVisibleBar()?.hover(key) ?? false
        }
        feed.$islandDraws.filter { $0 }.sink { [weak self] _ in self?.eventCard?.reset() }.store(in: &bag)
        host.memberOperation = { [weak self] action, key in self?.memberOperation?(action, key) }
        host.contextMenu = { [weak self] in self?.contextMenu?() }
        host.didDrop = { [weak self] dropPoint, dropMaxY in
            guard let self else { return }
            let screens = DisplayEnvironment.screens.map(\.display)
            _ = DisplayEnvironment.layoutStore.recordDrawerDrop(
                dropPoint: dropPoint,
                dropMaxY: dropMaxY,
                among: screens
            )
            self.refreshPreferences()
        }

        engine.overExpandedContent = { [weak self] in
            guard let self else { return false }
            if let canvas = contentView as? RailCanvas,
               canvas.cardArea.contains(canvas.convert(convertPoint(fromScreen: NSEvent.mouseLocation), from: nil)) { return true }
            return eventCard?.isVisible == true && eventCard?.frame.contains(NSEvent.mouseLocation) == true
        }
        engine.protectsRetraction = { [weak self] in
            self?.railMenuTracking == true || (self?.contentView as? RailCanvas)?.dragging == true || (self?.planeLandings ?? 0) > 0
        }
        for name in [NSMenu.didBeginTrackingNotification, NSMenu.didEndTrackingNotification] {
            NotificationCenter.default.publisher(for:name).sink { [weak self] note in
                self?.railMenuTracking = note.name == NSMenu.didBeginTrackingNotification
            }.store(in:&bag)
        }
        NotificationCenter.default.publisher(for:NSApplication.didResignActiveNotification).sink { [weak self] _ in
            guard let self, composer == nil, !engine.moveMode, !engine.protectsRetraction() else { return }
            engine.close()
        }.store(in:&bag)
        engine.setTicking = { [weak self] _ in self?.syncAnimationTimer() }
        engine.onLayout = { [weak self] in self?.place() }
        engine.onFrame = { [weak host] in host?.apply() }
        engine.onContent = { [weak host] in host?.sync() }
        engine.onToggleGroup = { [weak self] key in self?.dockAction?("toggleGroup", ["key": key]) }
        engine.onOpenMember = { [weak self] member in self?.onOpenMember?(member.key, member.name) }
        engine.onOpenPeer = { [weak self] id in self?.onOpenPeer?(id) }
        feed.$language.receive(on: RunLoop.main).sink { [weak engine] lang in
            guard let engine else { return }
            engine.setPeers(engine.peers, language: lang)
        }.store(in: &bag)
        var rankedAt = Date()
        feed.onRailSnapshot = { [weak self, weak host] state in
            guard let self else { return }
            eventCard?.stateChanged(state)
            if engine.members != state.members || !Calendar.current.isDateInToday(rankedAt) {
                rankedAt = Date()
                engine.setMembers(state.members)
            } else if engine.cardOn {
                host?.sync()
            }
        }
        engine.setMembers(feed.state.members)
        // 语言、画不画岛变了，停留卡里的话要跟着变。
        feed.$language.map { _ in () }.merge(with: feed.$islandDraws.map { _ in () })
            .receive(on: RunLoop.main)
            .sink { [weak host] in host?.sync() }
            .store(in: &bag)

        NotificationCenter.default.addObserver(
            self, selector: #selector(screensChanged),
            name: NSApplication.didChangeScreenParametersNotification, object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(refreshPreferences),
            name: UserDefaults.didChangeNotification, object: preferences.defaults
        )
        place()
        if let path = RailSelfTest.outputPath {
            selfTest = RailSelfTest(engine: engine, host: host, output: URL(fileURLWithPath: path))
        }
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func makeKey() {}
    override func makeKeyAndOrderFront(_ sender: Any?) { orderFrontRegardless() }

    private func eventsForVisibleBar() -> RailEventCard? {
        guard !feed.islandDraws, isVisible else { return nil }
        if let eventCard { return eventCard }
        let card = RailEventCard(drawer: self, feed: feed)
        eventCard = card
        return card
    }

    func refreshMembers() {
        feed.refreshMembers()
    }

    /// 客户端里现在开着谁。
    func setCurrent(_ key: String?) {
        engine.setCurrent(key)
    }

    private func syncAnimationTimer() {
        guard composer == nil && wanted && preferences.visible else {
            link?.invalidate()
            link = nil
            return
        }
        if engine.ticking && link == nil, let host = contentView {
            let timer = host.displayLink(target: engine, selector: #selector(RailEngine.step(_:)))
            timer.add(to: .main, forMode: .common)
            link = timer
        }
        link?.isPaused = !engine.ticking
    }

    var hoverInstalled: Bool { watchID != nil }
    var scrollInstalled: Bool { scrollMonitor != nil }
    func clearNotifications() { eventCard?.reset() }

    func updateRailMousePassthrough(at screenPoint: CGPoint = NSEvent.mouseLocation) {
        guard composer == nil, let canvas = contentView as? RailCanvas else { return }
        if PreviewCapture.floatingPlaneDemo {
            ignoresMouseEvents = true
            return
        }
        let local = canvas.convert(convertPoint(fromScreen: screenPoint), from: nil)
        ignoresMouseEvents = !(canvas.dragging || canvas.containsInteractivePoint(local))
    }

    private func syncMonitors() {
        let visible = composer == nil && wanted && preferences.visible
        engine.autoHover = fleetFeatures.railHover.enabled
        let hover = visible && engine.autoHover
        if hover && watchID == nil {
            railEscape = NSEvent.addLocalMonitorForEvents(matching:.keyDown) { [weak self] event in
                if event.keyCode == 53, let self, !engine.moveMode, !engine.protectsRetraction() { engine.close() }
                return event
            }
            watchID = MouseWatch.shared.add { [weak self] in
                guard let self else { return }
                if (contentView as? RailCanvas)?.dragging == false {
                    engine.mouseMoved()
                }
                updateRailMousePassthrough()
            }
            updateRailMousePassthrough()
        } else if !hover, let watchID {
            if let railEscape { NSEvent.removeMonitor(railEscape); self.railEscape = nil }
            MouseWatch.shared.remove(watchID)
            self.watchID = nil
            engine.cancelHover()
            if composer == nil { ignoresMouseEvents = PreviewCapture.floatingPlaneDemo }
        }
        let scroll = visible && fleetFeatures.railScroll.enabled
        if scroll && scrollMonitor == nil {
            scrollMonitor = NSEvent.addGlobalMonitorForEvents(matching: .scrollWheel) { [weak self] event in
                let delta = event.scrollingDeltaY
                MainActor.assumeIsolated { self?.engine.scrollFromOutside(delta) }
            }
        } else if !scroll, let scrollMonitor {
            NSEvent.removeMonitor(scrollMonitor)
            self.scrollMonitor = nil
        }
    }

    func teardown() {
        dock(to: nil)
        NotificationCenter.default.removeObserver(self)
        eventCard?.reset()
        feed.onRailEvents = nil
        feed.onRailSnapshot = nil
        selfTest?.stop()
        selfTest = nil
        link?.invalidate()
        link = nil
        engine.cancelHover()
        if let railEscape { NSEvent.removeMonitor(railEscape); self.railEscape = nil }
        if let watchID { MouseWatch.shared.remove(watchID) }
        watchID = nil
        if let scrollMonitor { NSEvent.removeMonitor(scrollMonitor) }
        scrollMonitor = nil
        wanted = false
        bag.removeAll()
        orderOut(nil)
    }

    func show() {
        wanted = true
        refreshPreferences()
    }

    // MARK: 纸飞机落点（对外入口：弹出、给落点、落完交回；收放还是原来的判定）

    private var planeLandings = 0

    /// 一架送达的纸飞机要落到这位成员头上：把他亮出来，返回头像在屏幕上的位置。
    /// 贴屏幕边时把栏滑出来，落完之前不收。吸在输入框上时网页已经把成员条弹出来了，`chip` 是他在成员条网页里的位置。
    /// 成员栏没开、设置里关了、栏里没有这个人：返回 nil，飞机走就近回落（输入框或收起）。
    func beginPlaneLanding(_ key: String, chip: CGRect? = nil, chipViewportWidth: CGFloat? = nil, desk: Bool = false) -> CGRect? {
        if desk {
            guard composer != nil else { return nil }
            if let orb = composerOrbFrame?() { return orb }
            guard isVisible, dockWantsVisible, alphaValue > 0.01, membersWanted,
                  freeEdge?("rail.members")?.tucked != true,
                  let chip, let view = dockBar.memberView, view.window === self,
                  view.bounds.width > 0, view.bounds.height > 0 else { return nil }
            let zoom: CGFloat = if let vw = chipViewportWidth, vw > 0 { view.bounds.width / vw } else { 1 }
            let scaled = CGRect(x: chip.minX * zoom, y: chip.minY * zoom, width: chip.width * zoom, height: chip.height * zoom)
            let local = CGRect(x: scaled.minX, y: view.isFlipped ? scaled.minY : view.bounds.height - scaled.maxY, width: scaled.width, height: scaled.height)
            return convertToScreen(view.convert(local, to: nil))
        }
        guard composer == nil, wanted, preferences.visible, isVisible, alphaValue > 0.01,
              let canvas = contentView as? RailCanvas else { return nil }
        planeLandings += 1
        guard let spot = canvas.openForLanding(on: key) else { planeLandings -= 1; return nil }
        return spot
    }

    /// 落完了：交回原来的收放判定（鼠标不在栏里就照老规矩收回）。
    func endPlaneLanding() {
        guard planeLandings > 0 else { return }
        planeLandings -= 1
        if planeLandings == 0, composer == nil { engine.mouseMoved() }
    }

    func syncMoveMode(_ active: Bool) {
        if composer != nil { editDock(active); return }
        engine.setMoveMode(active)
        place()
        (contentView as? RailCanvas)?.refreshGrip()
        if active && wanted && preferences.visible && !isVisible {
            orderFrontRegardless()
        }
    }

    private func place() {
        guard composer == nil, !isPlacing, (contentView as? RailCanvas)?.dragging != true else { return }
        let screens = DisplayEnvironment.screens.map(\.display)
        let store = DisplayEnvironment.layoutStore
        let side = store.drawerSide(among: screens)
        guard let host = RailPlacement.host(among: screens, side: side, preferred: preferences.screen) else { return }
        let target = RailPlacement.windowFrame(width: min(engine.windowWidth, host.visible.width),
                                               height: engine.contentHeight, visible: host.visible,
                                               side: side, topOffset: store.drawerTopOffset(among: screens))
        let visibleHeight = host.visible.height
        if visibleHeight > 0, engine.availableHeight != visibleHeight {
            engine.availableHeight = visibleHeight     // 会重新量一遍，再回到这里
            return
        }

        isPlacing = true
        defer { isPlacing = false }

        let sideChanged = engine.side != side
        if sideChanged {
            engine.setSide(side, keepOpenInMoveMode: engine.moveMode, relayout: false)
        }
        engine.setShowsVisibleHandle(!fleetFeatures.railHover.enabled || SeamDetector.needsVisibleHandle(anchorX: side == .left ? target.minX : target.maxX, anchorSide: side, hostScreen: host, among: screens))
        if !target.equalTo(frame) {
            setFrame(target, display: false)
        }
        engine.windowFrame = target
        if let canvas = contentView as? RailCanvas {
            if sideChanged {
                canvas.needsLayout = true
            } else {
                canvas.refreshGrip()
            }
        }
    }

    @objc private func screensChanged() {
        if composer != nil { placeDock(); return }
        place()
    }

    @objc func refreshPreferences() {
        if !Thread.isMainThread {
            DispatchQueue.main.async { [weak self] in self?.refreshPreferences() }
            return
        }
        syncDockOutsideClick()
        if !ComposerAccessory.bubbles.visible(in: preferences.defaults), bubblePanel != nil {
            bubbleFade?.cancel()
            bubblePanel?.orderOut(nil)
            bubblePanel = nil
            bubbleSize = .zero
        }
        syncAnimationTimer()
        syncMonitors()
        engine.setHoverCards(fleetFeatures.hoverCards.enabled)
        guard composer == nil else { renderDock(); return }
        engine.setMoveMode(DisplayEnvironment.layoutStore.isMoveMode)
        place()
        (contentView as? RailCanvas)?.refreshGrip()
        guard wanted else { return }
        if preferences.visible {
            if !isVisible { orderFrontRegardless() }
        } else if isVisible {
            if eventCard?.containsMatter == true {
                engine.close()
                orderOut(nil)
                return
            }
            eventCard?.reset()
            engine.close()
            orderOut(nil)
        }
    }
}

@MainActor
final class DockContentPanel: NSPanel {
    override var canBecomeKey: Bool { !PreviewCapture.floatingPlaneDemo }
    override func makeKey() {
        guard canBecomeKey else { return }
        super.makeKey()
    }
    override func sendEvent(_ event: NSEvent) {
        if (event.type == .leftMouseDown || event.type == .rightMouseDown), canBecomeKey {
            FloatingAppActivation.activateIfNeeded(for: self)
        }
        if event.type == .leftMouseDown, canBecomeKey {
            if !isKeyWindow { makeKey() }
            if let content = contentView, firstResponder !== content,
               !((firstResponder as? NSView)?.isDescendant(of: content) ?? false)
            {
                makeFirstResponder(content)
            }
        }
        super.sendEvent(event)
    }
}
