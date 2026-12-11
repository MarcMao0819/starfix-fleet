import AppKit
import Combine
import SwiftUI
import FleetCore

/// 灵动岛的状态：现在多大、弹不弹、展开时答到哪一步。
@MainActor
final class IslandModel: ObservableObject {
    enum Step {
        /// 还没选。
        case pick
        /// 选了一个，等确认。
        case armed
        /// 正在写回去。
        case sending
        /// 答完了，打个勾。
        case done
    }

    struct Toast: Equatable {
        let key: String
        let text: String
        let tone: RailStatus
        var matterID: String? = nil
        var path: String? = nil
        var vendor: String = ""
    }

    @Published var placement: IslandPlacement
    @Published var style: IslandCompactStyle
    @Published var moveMode = false
    @Published var isCustomPosition = false
    @Published private(set) var isOpen = false
    @Published private(set) var toast: Toast?
    @Published private(set) var step: Step = .pick
    @Published private(set) var selected: PendingQuestion.Option?
    @Published private(set) var flashOK = false
    @Published var panelHeight: CGFloat = 160
    /// 正在答的那道题。选了以后先扣住，免得数据一刷新题换了。
    @Published private(set) var latched: PendingQuestion?

    let feed: FleetFeed
    let openFile: (URL) -> Bool
    var onOpenClient: (() -> Void)?
    var onOpenMatter: ((String) -> Void)?
    var screenFrame: CGRect = .zero
    var panelFrame: CGRect = .zero
    /// 这块屏画不画岛。不画的时候不接鼠标、不接新事件。
    @Published var active = true {
        didSet {
            guard oldValue != active, !active else { return }
            enterWork?.cancel()
            leaveWork?.cancel()
            toastWork?.cancel()
            finishWork?.cancel()
            finishWork = nil
            flashWork?.cancel()
            flashWork = nil
            hovering = false
            flashOK = false
            toast = nil
            queue.removeAll()
            close()
        }
    }

    private var queue: [Toast] = []
    private var hovering = false
    private var enterWork: DispatchWorkItem?
    private var leaveWork: DispatchWorkItem?
    private var toastWork: DispatchWorkItem?
    private var finishWork: DispatchWorkItem?
    private var flashWork: DispatchWorkItem?

    init(feed: FleetFeed, placement: IslandPlacement, style: IslandCompactStyle,
         openFile: @escaping (URL) -> Bool = { NSWorkspace.shared.open($0) }) {
        self.openFile = openFile
        self.feed = feed
        self.placement = placement
        self.style = style
    }

    var question: PendingQuestion? { latched ?? feed.state.questions.first }

    var mode: IslandMode {
        guard active else { return .idle }
        if isOpen { return .open(contentHeight: panelHeight) }
        if toast != nil { return .toast }
        if moveMode || !feed.state.questions.isEmpty || !feed.state.working.isEmpty || flashOK { return .compact }
        return .idle
    }

    var effectivePlacement: IslandPlacement {
        if isCustomPosition {
            return IslandPlacement(hasNotch: false, notchWidth: 120, notchHeight: 0,
                                   notchMidX: placement.notchMidX, minWidth: 140)
        }
        return placement
    }

    var shape: IslandShape { IslandLayout.shape(mode: mode, style: style, placement: effectivePlacement) }

    // MARK: - 鼠标

    /// 灵动岛当前实际可见的屏幕矩形（空闲时为空），用于透明区域鼠标与滚轮穿透。
    var interactiveScreenRect: CGRect {
        guard active else { return .zero }
        if moveMode {
            guard panelFrame.width > 0 else { return .zero }
            let w = max(shape.size.width, min(panelFrame.width, 280))
            let h = max(shape.size.height, 52)
            return CGRect(x: panelFrame.midX - w / 2, y: panelFrame.maxY - h, width: w, height: h)
        }
        guard mode != .idle else { return .zero }
        let size = shape.size
        guard size.width > 0, size.height > 0 else { return .zero }
        let detached = isCustomPosition || !placement.hasNotch
        let topPad: CGFloat = detached ? 4 : 0
        let shoulder: CGFloat = detached ? 0 : 8
        var rect: CGRect
        if panelFrame.width > 0 {
            rect = CGRect(
                x: panelFrame.midX - size.width / 2 - shoulder,
                y: panelFrame.maxY - topPad - size.height,
                width: size.width + shoulder * 2,
                height: size.height + topPad
            )
        } else if screenFrame.width > 0 {
            rect = IslandLayout.frame(size: size, screenFrame: screenFrame, notchMidX: placement.notchMidX)
        } else {
            return .zero
        }
        rect = rect.insetBy(dx: -4, dy: 0)
        rect.origin.y -= 4
        rect.size.height += 8
        return rect
    }

    /// 鼠标移到岛上 140 毫秒展开；离开 480 毫秒收回，正在确认时不收。
    func mouseMoved() {
        guard active, !moveMode else { return }
        let rect = interactiveScreenRect
        guard !rect.isEmpty else {
            setHover(false)
            return
        }
        setHover(rect.contains(NSEvent.mouseLocation))
    }

    private func setHover(_ inside: Bool) {
        guard inside != hovering else { return }
        hovering = inside
        enterWork?.cancel()
        leaveWork?.cancel()
        if inside {
            if !isOpen && toast?.path == nil && toast?.matterID?.hasPrefix("alert:") != true { enterWork = after(0.14) { [weak self] in self?.open() } }
        } else if isOpen {
            leaveWork = after(0.48) { [weak self] in
                guard let self, self.step == .pick else { return }
                self.close()
            }
        }
    }

    /// 点在岛外面：收回（选了没确认的不算数）。
    func cancelHover() {
        enterWork?.cancel()
        leaveWork?.cancel()
        hovering = false
    }

    func clearNotifications() {
        toastWork?.cancel()
        toastWork = nil
        toast = nil
        queue.removeAll()
    }

    func clickedOutside() {
        if isOpen && !hovering { close() }
    }

    func tap() {
        guard active else { return }
        enterWork?.cancel()
        if toast?.matterID?.hasPrefix("alert:") == true {
            nextToast()
        } else if let path = toast?.path {
            DeliveredFile.open(path, using: openFile)
            nextToast()
        } else if isOpen && !fleetFeatures.islandHover.enabled {
            close()
        } else {
            open()
        }
    }

    private func open() {
        guard active, !isOpen else { return }
        toastWork?.cancel()
        if let qid = toast?.matterID { latched = feed.state.questions.first { $0.qid == qid } }
        toast = nil
        isOpen = true
    }

    func close() {
        guard isOpen else { return }
        isOpen = false
        step = .pick
        selected = nil
        latched = nil
        if active { nextToast() }
    }

    // MARK: - 答题：两步确认

    func select(_ option: PendingQuestion.Option) {
        guard step == .pick || step == .armed, let q = question else { return }
        if q.fromTerminal && option.value == "open" {
            close()
            feed.openQuestionTerminal?(q.askerKey)
            return
        }
        latched = q
        selected = option
        step = .armed
    }

    func back() {
        guard step == .armed else { return }
        selected = nil
        step = .pick
    }

    func confirm() {
        guard step == .armed, let q = latched, let option = selected else { return }
        step = .sending
        Task {
            let result = await feed.answer(q, option: option)
            guard latched?.qid == q.qid else { return }
            switch result {
            case .answered: finish(q)
            case .cancelled: step = .armed
            case .unconfirmed:
                let message = L("未确认送达", "Delivery unconfirmed", feed.language)
                queue.insert(Toast(key: q.askerKey, text: message, tone: .asking), at: 0)
                close()
                if q.fromTerminal { feed.openQuestionTerminal?(q.askerKey) }
            case .saveFailed:
                let message = L("没答上，请再试", "Could not save the answer. Please try again.", feed.language)
                queue.insert(Toast(key: q.askerKey, text: message, tone: .blocked), at: 0)
                close()
            }
        }
    }

    func dismissMatter() {
        guard step != .sending, let q = question, q.qid.hasPrefix("matter:") else { return }
        latched = q
        step = .sending
        Task {
            let result = await feed.dismissMatter(q)
            guard latched?.qid == q.qid else { return }
            if result == .answered {
                feed.dismiss(qid: q.qid)
                latched = nil
                selected = nil
                step = .pick
                if feed.state.questions.isEmpty || !isOpen {
                    close()
                    flashOK = true
                    after(1.4) { [weak self] in self?.flashOK = false }
                }
            } else {
                let message = L("没关上，请再试", "Could not close this question. Please try again.", feed.language)
                queue.insert(Toast(key: q.askerKey, text: message, tone: .blocked), at: 0)
                close()
            }
        }
    }

    private func finish(_ q: PendingQuestion) {
        finishWork?.cancel()
        finishWork = after(0.52) { [weak self] in
            guard let self, self.active else { return }
            self.step = .done
            self.finishWork = after(0.9) { [weak self] in
                guard let self else { return }
                self.feed.dismiss(qid: q.qid)
                self.latched = nil
                self.selected = nil
                self.step = .pick
                guard self.active else { return }
                if self.feed.state.questions.isEmpty || !self.isOpen {      // 没有下一道就收回，收着时显示一下绿勾
                    self.close()
                    self.flashOK = true
                    self.flashWork?.cancel()
                    self.flashWork = after(1.4) { [weak self] in self?.flashOK = false }
                }
            }
        }
    }

    func openClient() {
        close()
        onOpenClient?()
    }

    // MARK: - 弹一下

    func enqueue(_ events: [IslandEvent]) {
        guard active else { return }
        let lang = feed.language
        for event in events {
            if isOpen, event.matterID == nil {
                guard case .file = event else { continue }
            }
            if isOpen, case let .asked(_, id) = event, id == question?.qid { continue }
            switch event {
            case .file(let key, let path, let vendor):
                queue.append(Toast(key: key, text: L("交了：", "delivered ", lang), tone: .receipt, path: path, vendor: vendor))
            case .asked(let key, let id):
                let question = feed.state.questions.first { $0.qid == id }
                queue.append(Toast(key: key, text: event.matterID == nil ? L("等你定", "needs you", lang)
                                   : question?.stem ?? "", tone: .asking, matterID: event.matterID))
            case let .reminder(key, _, text):
                queue.append(Toast(key: key, text: text, tone: .idle, matterID: event.matterID))
            case .blocked(let key, let reason):
                let head = L("卡住", "blocked", lang)
                queue.append(Toast(key: key, text: reason.isEmpty ? head : "\(head) · \(reason)", tone: .blocked))
            case .receipt(let key, let task):
                let head = L("交回执", "handed in a receipt", lang)
                queue.append(Toast(key: key, text: task.isEmpty ? head : "\(head) · \(task)", tone: .receipt))
            }
        }
        guard !isOpen else { return }
        if toast == nil { nextToast() }
        else if toast?.matterID?.hasPrefix("matter:") == true && !queue.isEmpty && toastWork == nil {
            scheduleNextToast()
        }
    }

    func reconcile(_ state: FleetState) {
        guard active else { return }
        let pending = Set(state.questions.map(\.qid) + state.reminders.compactMap(\.matterID))
        queue.removeAll { $0.matterID.map { !pending.contains($0) } ?? false }
        if let id = toast?.matterID, !pending.contains(id) { nextToast() }
        if let q = latched, q.qid.hasPrefix("matter:"), !pending.contains(q.qid), step == .pick || step == .armed {
            latched = nil
            selected = nil
            step = .pick
            if state.questions.isEmpty { close() }
        }
    }

    private func nextToast() {
        toastWork?.cancel()
        toast = queue.isEmpty ? nil : queue.removeFirst()
        toastWork = nil
        guard let toast else { return }
        if toast.path != nil || toast.matterID?.hasPrefix("alert:") == true { enterWork?.cancel() }
        if toast.matterID?.hasPrefix("matter:") != true || !queue.isEmpty { scheduleNextToast() }
    }

    private func scheduleNextToast() {
        toastWork = after(3.2) { [weak self] in self?.nextToast() }
    }
}

// MARK: - 画

/// 岛跟屏幕顶边相接处的小凹角。
private struct Shoulder: Shape {
    let leading: Bool

    func path(in rect: CGRect) -> Path {
        var p = Path()
        if leading {
            p.move(to: CGPoint(x: rect.minX, y: rect.minY))
            p.addLine(to: CGPoint(x: rect.maxX, y: rect.minY))
            p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
            p.addQuadCurve(to: CGPoint(x: rect.minX, y: rect.minY), control: CGPoint(x: rect.maxX, y: rect.minY))
        } else {
            p.move(to: CGPoint(x: rect.maxX, y: rect.minY))
            p.addLine(to: CGPoint(x: rect.minX, y: rect.minY))
            p.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
            p.addQuadCurve(to: CGPoint(x: rect.maxX, y: rect.minY), control: CGPoint(x: rect.minX, y: rect.minY))
        }
        p.closeSubpath()
        return p
    }
}

private struct WaveBars: View {
    let visible: Bool
    var height: CGFloat = 14
    var width: CGFloat = 2.5

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 24, paused: !visible)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 2.5) {
                ForEach(0..<4, id: \.self) { i in
                    let phase = [0.0, 0.35, 0.7, 0.15][i]
                    let s = 0.3 + 0.7 * (0.5 - 0.5 * cos((t / 1.1 + phase) * 2 * .pi))
                    Capsule().fill(.white).frame(width: width, height: max(2, height * s))
                }
            }
            .frame(height: height)
        }
    }
}

private struct CheckDot: View {
    var size: CGFloat = 19

    var body: some View {
        Circle().fill(Tone.done).frame(width: size, height: size)
            .overlay(Image(systemName: "checkmark").font(.system(size: size * 0.5, weight: .heavy)).foregroundStyle(Color(red: 0.02, green: 0.15, blue: 0.06)))
    }
}

private struct Sparkline: View {
    let values: [Double]

    var body: some View {
        GeometryReader { g in
            let top = max(values.max() ?? 1, 1)
            Path { p in
                for (i, v) in values.enumerated() {
                    let x = values.count > 1 ? g.size.width * CGFloat(i) / CGFloat(values.count - 1) : 0
                    let y = g.size.height - 2 - (g.size.height - 4) * CGFloat(v / top)
                    if i == 0 { p.move(to: CGPoint(x: x, y: y)) } else { p.addLine(to: CGPoint(x: x, y: y)) }
                }
            }
            .stroke(.white.opacity(0.85), style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
        }
    }
}

private struct PanelHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

private struct SoftPress: ButtonStyle {
    var scale: CGFloat = 0.97

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

struct IslandView: View {
    @ObservedObject var model: IslandModel
    @ObservedObject var feed: FleetFeed
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var lang: String { feed.language }
    private var looks: [String: MemberLook] { MemberLook.table(for: feed.state.members) }

    var body: some View {
        let shape = model.shape
        let mode = model.mode
        let detached = model.isCustomPosition || !model.placement.hasNotch
        let capsuleShape = AnyShape(
            detached
                ? AnyShape(RoundedRectangle(cornerRadius: min(shape.radius, 20), style: .continuous))
                : AnyShape(UnevenRoundedRectangle(
                    cornerRadii: .init(bottomLeading: shape.radius, bottomTrailing: shape.radius), style: .continuous
                ))
        )
        HStack(alignment: .top, spacing: 0) {
            if !detached {
                Shoulder(leading: true).fill(.black).frame(width: 8, height: 8)
            }
            ZStack(alignment: .top) {
                Color.black
                content(shape: shape, mode: mode)
                if model.moveMode {Color(nsColor:ModuleAppearance.systemColor(\.accent)).opacity(0.14)}
            }
            .frame(width: shape.size.width, height: max(shape.size.height, model.moveMode ? 32 : 0), alignment: .top)
            .clipShape(capsuleShape)
            .overlay {
                if model.moveMode {
                    RoundedRectangle(cornerRadius: min(shape.radius, 20), style: .continuous)
                        .strokeBorder(Color(nsColor: ModuleAppearance.systemColor(\.accent)), lineWidth: 1.5)
                }
            }
            .overlay(alignment: .trailing) { if model.moveMode { MoveModeChromeBadge(label:L("灵动岛", "Island",lang)).fixedSize().alignmentGuide(.trailing){ _ in -12 } } }
            .contentShape(Rectangle())
            .onTapGesture { model.tap() }
            if !detached {
                Shoulder(leading: false).fill(.black).frame(width: 8, height: 8)
            }
        }
        .padding(.top, detached ? 4 : 0)
        .opacity(mode == .idle ? 0 : 1)          // 没事的时候什么都不画，就是刘海；移动模式下露出胶囊可拖
        .animation(reduceMotion ? .easeOut(duration: 0.15) : .spring(response: 0.42, dampingFraction: 0.78), value: shape)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .environment(\.colorScheme, .dark)
    }

    private func fade(_ on: Bool) -> Animation {
        on ? .easeOut(duration: 0.22).delay(0.12) : .easeOut(duration: 0.1)     // 内容比外形晚一点淡入、早一点收
    }

    @ViewBuilder
    private func content(shape: IslandShape, mode: IslandMode) -> some View {
        let isOpen = model.isOpen
        let isToast = !isOpen && model.toast != nil
        let isDrop = mode == .compact && !shape.showsWings
        let looks = looks

        // 刘海两侧：左边是谁，右边是几道题（或者有人在干活的小波形）
        HStack(spacing: 0) {
            wingLeft(looks)
            Spacer(minLength: 0)
            wingRight(visible: shape.showsWings)
        }
        .padding(.horizontal, 12)
        .frame(height: max(shape.band, mode == .compact ? shape.size.height : 0))
        .opacity(shape.showsWings ? 1 : 0)
        .animation(fade(shape.showsWings), value: shape.showsWings)

        // 下探：不往两边长，往下垂一小条
        HStack(spacing: 8) {
            if model.flashOK {
                CheckDot(size: 16)
                Text(L("已答", "Answered", lang))
            } else if !feed.state.questions.isEmpty {
                Circle().fill(Tone.ask).frame(width: 7, height: 7).shadow(color: Tone.ask, radius: 4)
                Text(L("\(feed.state.questions.count) 道待定", "\(feed.state.questions.count) to decide", lang))
                if !feed.state.working.isEmpty { WaveBars(visible: isDrop, height: 11, width: 2) }
            } else {
                WaveBars(visible: isDrop, height: 11, width: 2)
                Text(L("\(feed.state.working.count) 人在干活", "\(feed.state.working.count) working", lang))
            }
        }
        .font(.system(size: 12, weight: .semibold)).foregroundStyle(.white)
        .fixedSize()
        .frame(height: IslandLayout.dropHeight - 5)
        .offset(y: shape.band)
        .opacity(isDrop ? 1 : 0)
        .animation(fade(isDrop), value: isDrop)

        // 弹一下：图标 · 谁 · 什么事
        HStack(spacing: 9) {
            if let toast = model.toast {
                let member = feed.state.member(toast.key) ?? RailMember(key: toast.key, name: toast.key.isEmpty ? L("负责人", "Owner", lang) : toast.key, isCaptain: false)
                if toast.path != nil {
                    let shown = member.shownVendor
                    let label = shown.isEmpty ? (toast.vendor == "cursor-agent" ? "Cursor" : VendorName.standard(toast.vendor)) : shown
                    Text(label)
                        .font(.system(size: 10, weight: .bold)).lineLimit(1)
                        .foregroundStyle(vendorColor(label))
                } else {
                    mini(member, looks, size: 22)
                }
                Text(member.name).lineLimit(1).font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
                if let path = toast.path {
                    (Text(toast.text) + Text(URL(fileURLWithPath: path).lastPathComponent))
                        .font(.system(size: 13)).foregroundStyle(.white).lineLimit(1).truncationMode(.middle)
                } else {
                    Text(toast.text).font(.system(size: 13)).foregroundStyle(.white.opacity(0.66)).lineLimit(1)
                }
                Spacer(minLength: 8)
                Circle().fill(Tone.of(toast.tone)).frame(width: 8, height: 8)
            }
        }
        .padding(.horizontal, 18)
        .frame(width: IslandLayout.toastWidth, height: IslandLayout.toastHeight - 6)
        .offset(y: shape.band)
        .opacity(isToast ? 1 : 0)
        .animation(fade(isToast), value: isToast)

        // 展开：有题答题，没题看舰队现在；超长时可纵向滚动，不裁掉底部按钮。
        let topInset: CGFloat = model.placement.hasNotch ? model.placement.notchHeight : 10
        let maxBodyHeight = Self.maxExpandedBodyHeight(panelHeight: model.panelFrame.height, topInset: topInset)
        ScrollView(.vertical, showsIndicators: true) {
            panel(looks)
                .frame(width: IslandLayout.openWidth)
                .fixedSize(horizontal: false, vertical: true)
                .background(GeometryReader { g in
                    Color.clear.preference(key: PanelHeightKey.self, value: min(g.size.height, maxBodyHeight))
                })
        }
        .frame(width: IslandLayout.openWidth)
        .frame(height: min(max(model.panelHeight, 80), maxBodyHeight))
        .offset(y: topInset)
        .opacity(isOpen ? 1 : 0)
        .animation(fade(isOpen), value: isOpen)
        .allowsHitTesting(isOpen)
        .onPreferenceChange(PanelHeightKey.self) { h in
            // 这一下是在排版过程里叫的。排完再写，避免更新过程中发布。
            guard h > 0, abs(h - model.panelHeight) > 0.5 else { return }
            let height = h
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    if abs(height - model.panelHeight) > 0.5 { model.panelHeight = height }
                }
            }
        }
    }

    static func maxExpandedBodyHeight(panelHeight: CGFloat, topInset: CGFloat) -> CGFloat {
        let ceiling = panelHeight > 0 ? panelHeight : (topInset + 620)
        return max(160, min(600, ceiling - topInset - 12))
    }

    private func vendorColor(_ vendor: String) -> Color {
        switch vendor.lowercased() {
        case "claude": return .orange
        case "codex": return .mint
        default: return .white
        }
    }

    private func mini(_ member: RailMember, _ looks: [String: MemberLook], size: CGFloat) -> some View {
        let look = looks[member.key] ?? MemberLook(mark: "?", hue: 0)
        return AvatarView(mark: look.mark, hue: look.hue, icon: look.icon, isCaptain: member.isCaptain, size: size)
            .help([member.name, member.shownVendor, member.vendorHint(lang: lang)].filter { !$0.isEmpty }.joined(separator: " · "))
    }

    @ViewBuilder
    private func wingLeft(_ looks: [String: MemberLook]) -> some View {
        let asking = Set(feed.state.questions.map(\.askerKey))
        let askers = feed.orderedMembers.filter { asking.contains($0.key) }.prefix(2)
        HStack(spacing: -6) {
            if !askers.isEmpty {
                ForEach(Array(askers)) { member in
                    mini(member, looks, size: 18).overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(.black, lineWidth: 1.5).padding(-1.5))
                }
            } else if let worker = feed.orderedMembers.first(where: { $0.status == .working }) {
                mini(worker, looks, size: 18)
            }
        }
    }

    @ViewBuilder
    private func wingRight(visible: Bool) -> some View {
        if model.flashOK {
            CheckDot()
        } else if !feed.state.questions.isEmpty {
            Text("\(feed.state.questions.count)")
                .font(.system(size: 11.5, weight: .bold)).foregroundStyle(Tone.ink)
                .padding(.horizontal, 5).frame(minWidth: 19, minHeight: 19)
                .background(Capsule().fill(Tone.ask))
        } else if !feed.state.working.isEmpty {
            WaveBars(visible: visible)
        }
    }

    @ViewBuilder
    private func panel(_ looks: [String: MemberLook]) -> some View {
        if let q = model.question {
            if q.qid.hasPrefix("matter:") {
                VStack(alignment: .leading, spacing: 8) {
                    Button {
                        model.close()
                        model.onOpenMatter?(q.qid)
                    } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(L("等你定", "Needs you", lang)).font(.caption)
                            Text(q.stem).font(.headline)
                            Text(L("打开事项作答", "Open to answer", lang)).font(.callout)
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }.buttonStyle(.plain)
                    Button {
                        model.dismissMatter()
                    } label: {
                        Text(L("不用答了", "Dismiss", lang)).font(.caption)
                            .foregroundStyle(.white.opacity(0.65))
                    }.buttonStyle(.plain).disabled(model.step == .sending)
                }.foregroundStyle(.white).padding(16)
            } else {
                askPanel(q, looks)
            }
        } else {
            fleetPanel(looks)
        }
    }

    private func askPanel(_ q: PendingQuestion, _ looks: [String: MemberLook]) -> some View {
        let armed = model.step != .pick
        let left = feed.state.questions.count
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                if let asker = feed.state.member(q.askerKey) {
                    mini(asker, looks, size: 22)
                    Text(asker.name).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(.white)
                }
                Text(L("等你定", "needs you", lang)).font(.system(size: 12.5)).foregroundStyle(.white.opacity(0.58))
                Spacer(minLength: 0)
                if left > 1 {
                    Text(L("还剩 \(left) 道", "\(left) left", lang)).font(.system(size: 12.5).monospacedDigit()).foregroundStyle(.white.opacity(0.58))
                }
            }
            .frame(height: 30)
            if model.step == .done {
                VStack(spacing: 9) {
                    CheckDot(size: 34)
                    Text(L("已答 \(model.selected?.label ?? "")", "Answered \(model.selected?.label ?? "")", lang))
                        .font(.system(size: 13.5, weight: .semibold)).foregroundStyle(.white)
                }
                .frame(maxWidth: .infinity).frame(height: 92)
                .transition(.opacity)
            } else {
                Text(q.stem).font(.system(size: 15, weight: .semibold)).foregroundStyle(.white)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 6).padding(.bottom, 6)
                ForEach(q.options) { option in
                    optionRow(option, armed: armed)
                }
                if armed {
                    HStack(spacing: 8) {
                        Button { model.back() } label: {
                            Text(L("换一个", "Change", lang)).font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
                                .padding(.horizontal, 16).frame(height: 38)
                                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(.white.opacity(0.11)))
                        }
                        .buttonStyle(SoftPress())
                        Button { model.confirm() } label: {
                            ZStack {
                                if model.step == .sending {
                                    ProgressView().controlSize(.small).tint(Tone.ink)
                                } else {
                                    Text(L("确认 \(model.selected?.label ?? "")", "Confirm \(model.selected?.label ?? "")", lang))
                                        .font(.system(size: 13, weight: .semibold)).foregroundStyle(Tone.ink)
                                }
                            }
                            .frame(maxWidth: .infinity).frame(height: 38)
                            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Tone.ask))
                        }
                        .buttonStyle(SoftPress())
                        .disabled(model.step == .sending)
                    }
                    .padding(.top, 12)
                    .transition(.opacity)
                }
            }
        }
        .padding(EdgeInsets(top: 4, leading: 16, bottom: 16, trailing: 16))
        .id(q.qid)
        .transition(.opacity)
        .animation(.easeOut(duration: 0.2), value: model.step)
    }

    private func optionRow(_ option: PendingQuestion.Option, armed: Bool) -> some View {
        let on = model.selected?.label == option.label
        return Button { model.select(option) } label: {
            HStack(spacing: 11) {
                Text(option.label).font(.system(size: 12, weight: .bold))
                    .foregroundStyle(on ? Tone.ink : .white)
                    .frame(width: 24, height: 24)
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(on ? Tone.ask : .white.opacity(0.13)))
                VStack(alignment: .leading, spacing: 2) {
                    Text(option.title).font(.system(size: 13.5, weight: .semibold)).foregroundStyle(.white)
                        .fixedSize(horizontal: false, vertical: true)
                    if !option.note.isEmpty {
                        Text(option.note).font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.55))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                Spacer(minLength: 6)
                if option.recommended {
                    Text(L("推荐", "Suggested", lang)).font(.system(size: 10.5, weight: .semibold)).foregroundStyle(Tone.ask)
                        .padding(.horizontal, 7).padding(.vertical, 3)
                        .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(Tone.ask.opacity(0.2)))
                }
            }
            .padding(.horizontal, 12).padding(.vertical, 8)
            .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(on ? Tone.ask.opacity(0.26) : .white.opacity(0.085))
                    .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(Tone.ask.opacity(on ? 1 : 0), lineWidth: 1.5))
            )
            .contentShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
        .buttonStyle(SoftPress(scale: 0.985))
        .opacity(armed && !on ? 0.34 : 1)
        .padding(.top, 6)
        .disabled(model.step == .sending)
    }

    private func fleetPanel(_ looks: [String: MemberLook]) -> some View {
        let working = feed.orderedMembers.filter { $0.status == .working }
        let blocked = feed.orderedMembers.filter { $0.status == .blocked }
        return VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(L("舰队现在", "Fleet now", lang)).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(.white)
                Spacer()
                Text(working.isEmpty ? L("没人在干活", "Nobody working", lang) : L("\(working.count) 人在干活", "\(working.count) working", lang))
                    .font(.system(size: 12.5)).foregroundStyle(.white.opacity(0.58))
            }
            .frame(height: 30)
            if feed.showTokens {
                HStack(alignment: .bottom) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(compactCount(feed.state.perMinute)).font(.system(size: 26, weight: .semibold).monospacedDigit()).foregroundStyle(.white)
                        Text(L("token / 分钟", "tokens / min", lang)).font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.55))
                    }
                    Spacer()
                    if feed.state.spark.count > 1 {
                        Sparkline(values: feed.state.spark).frame(width: 132, height: 30)
                    }
                }
                .padding(.top, 6).padding(.bottom, 10)
            }
            ForEach(Array(working.prefix(3))) { member in
                HStack(spacing: 9) {
                    mini(member, looks, size: 24)
                    Text(member.name).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(.white).fixedSize()
                    Text(member.activity).font(.system(size: 12.5)).foregroundStyle(.white.opacity(0.55)).lineLimit(1)
                    Spacer(minLength: 6)
                    if let tokens = member.tokens, tokens > 0 {
                        Text(compactCount(Double(tokens))).font(.system(size: 12.5).monospacedDigit()).foregroundStyle(.white.opacity(0.8))
                    }
                }
                .frame(height: 36)
                .overlay(alignment: .top) { Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5) }
            }
            if working.count > 3 {
                Text(L("还有 \(working.count - 3) 人在干活", "\(working.count - 3) more working", lang))
                    .font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.5)).padding(.top, 8).padding(.bottom, 2)
            }
            ForEach(blocked) { member in
                HStack(spacing: 9) {
                    mini(member, looks, size: 24)
                    Text(member.name).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(.white).fixedSize()
                    Text(StatusLine.of(member, lang: lang).main).font(.system(size: 12.5)).foregroundStyle(Tone.block).lineLimit(1)
                    Spacer(minLength: 0)
                }
                .frame(height: 36)
                .overlay(alignment: .top) { Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5) }
            }
            Button { model.openClient() } label: {
                Text(L("打开 Starfix", "Open Starfix", lang)).font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
                    .frame(maxWidth: .infinity).frame(height: 38)
                    .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(.white.opacity(0.11)))
            }
            .buttonStyle(SoftPress())
            .padding(.top, 12)
        }
        .padding(EdgeInsets(top: 4, leading: 16, bottom: 16, trailing: 16))
    }
}

// MARK: - 窗口

private func islandPlacement(of screen: NSScreen) -> IslandPlacement {
    IslandGeometry.placement(
        screenFrame: screen.frame,
        safeTop: screen.safeAreaInsets.top,
        auxLeft: screen.auxiliaryTopLeftArea,
        auxRight: screen.auxiliaryTopRightArea
    )
}

/// 有刘海的那块屏：岛贴着它的刘海长。外接屏没有刘海，不会选它。
@MainActor
private func notchedScreen() -> NSScreen? {
    NSScreen.screens.first { islandPlacement(of: $0).hasNotch }
}

/// 灵动岛：刘海的延伸，纯黑，没有阴影和灰边。大小全按这块屏的刘海量（不同机型刘海宽窄不一样）。
/// 窗口本身是一块固定的透明区域，岛在里面长大缩小；透明的地方鼠标直接穿过去，不挡菜单栏。
/// 「自动」只在大刘海的机器上画：摄像头挖孔的屏和没刘海的屏，窗口不上屏（见 `IslandLayout.draws`）。
@MainActor
final class IslandPanel: NSPanel {
    let model: IslandModel
    private let feed: FleetFeed
    private var watchID: UUID?
    private var clickMonitor: Any?
    private let dragOverlay = IslandDragOverlayView(frame: .zero)
    /// 该不该在屏上（客户端开着的时候）。真上不上屏还要看这块屏画不画岛。
    private var wanted = false

    /// 点了「打开客户端」。
    var onOpenMatter: ((String) -> Void)? {
        didSet { model.onOpenMatter = onOpenMatter }
    }
    var onOpenClient: (() -> Void)? {
        didSet { model.onOpenClient = onOpenClient }
    }

    init(env: FleetEnv, feed: FleetFeed) {
        self.feed = feed
        let host = notchedScreen() ?? NSScreen.main
        let placement = host.map { islandPlacement(of: $0) }
            ?? IslandGeometry.placement(screenFrame: CGRect(x: 0, y: 0, width: 1440, height: 900), safeTop: 0, auxLeft: nil, auxRight: nil)
        model = IslandModel(feed: feed, placement: placement, style: Self.savedStyle())

        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 440, height: 600),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )

        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        isFloatingPanel = true
        // 要压在菜单栏和菜单栏图标上面，不然字被图标盖住、鼠标也被菜单栏接走。
        // 一定放在 isFloatingPanel 后面设：那一句会把层级改回 3（浮动层），岛就被菜单栏压住了。
        level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        isReleasedWhenClosed = false
        appearance = NSAppearance(named: .darkAqua)

        let container = IslandHitContainerView(frame: NSRect(x: 0, y: 0, width: 440, height: 600), model: model)
        let view = FirstMouseHostingView(rootView: IslandView(model: model, feed: feed))
        view.sizingOptions = []
        view.frame = container.bounds
        view.autoresizingMask = [.width, .height]
        container.addSubview(view)

        dragOverlay.frame = container.bounds
        dragOverlay.autoresizingMask = [.width, .height]
        dragOverlay.isHidden = true
        dragOverlay.hitBandHeight = 52
        dragOverlay.onDragBegan = { [weak self] in self?.model.isCustomPosition=true }
        dragOverlay.onFinishedDrag = { [weak self] in
            guard let self else { return }
            let screens = DisplayEnvironment.screens.map(\.display)
            _ = DisplayEnvironment.layoutStore.recordIslandDrop(frame: self.frame, among: screens)
            self.model.isCustomPosition = true
            self.model.panelFrame = self.frame
        }
        container.addSubview(dragOverlay)
        contentView = container

        feed.onIslandSnapshot = { [weak model] state in model?.reconcile(state) }
        feed.onEvents = { [weak model] events in model?.enqueue(events) }
        NotificationCenter.default.addObserver(
            self, selector: #selector(screensChanged),
            name: NSApplication.didChangeScreenParametersNotification, object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(refreshPreferences),
            name: UserDefaults.didChangeNotification, object: DisplayEnvironment.preferences.defaults
        )
        place()
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func makeKey() {}
    override func order(_ place: NSWindow.OrderingMode, relativeTo otherWin: Int) {
        if place != .out && !(shouldDraw && wanted) {
            super.order(.out, relativeTo: 0)
            return
        }
        super.order(place, relativeTo: otherWin)
    }
    override func orderFront(_ sender: Any?) {
        guard shouldDraw && wanted else { orderOut(nil); return }
        super.orderFront(sender)
    }
    override func orderFrontRegardless() {
        guard shouldDraw && wanted else { orderOut(nil); return }
        super.orderFrontRegardless()
    }
    override func makeKeyAndOrderFront(_ sender: Any?) { orderFrontRegardless() }

    // 岛要贴着屏幕最顶上、盖在菜单栏上。AppKit 默认会把窗口顶边推回菜单栏下面，这里原样放行。
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect {
        frameRect
    }

    func teardown() {
        NotificationCenter.default.removeObserver(self)
        if let watchID { MouseWatch.shared.remove(watchID) }
        watchID = nil
        if let clickMonitor { NSEvent.removeMonitor(clickMonitor) }
        clickMonitor = nil
        feed.onIslandSnapshot = nil
        feed.onEvents = nil
        wanted = false
        orderOut(nil)
    }

    /// 该上屏了。这块屏不画岛的话什么都不出现。
    func show() {
        wanted = true
        applyDraws()
    }

    func syncMoveMode(_ active: Bool, reset: Bool = false) {
        if active { model.close() }
        model.moveMode = active
        dragOverlay.isHidden = !active
        place()
    }

    var hoverInstalled: Bool { watchID != nil || clickMonitor != nil }

    private var shouldDraw: Bool {
        let setting = Self.savedSetting()
        let baseDraws = IslandLayout.draws(setting: setting, placement: model.placement)
        return fleetFeatures.island.enabled && setting != .off && (model.moveMode || model.isCustomPosition || baseDraws)
    }

    func updateMousePassthrough(at point: CGPoint = NSEvent.mouseLocation) {
        guard shouldDraw && wanted else {
            ignoresMouseEvents = true
            return
        }
        if dragOverlay.isDragging {
            ignoresMouseEvents = false
            return
        }
        let rect = model.interactiveScreenRect
        ignoresMouseEvents = rect.isEmpty || !rect.contains(point)
    }

    private func applyDraws() {
        let draws = shouldDraw
        let monitor = draws && wanted && fleetFeatures.islandHover.enabled
        if monitor && watchID == nil {
            watchID = MouseWatch.shared.add { [weak self] in
                self?.model.mouseMoved()
                self?.updateMousePassthrough()
            }
            clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak model] _ in
                MainActor.assumeIsolated { model?.clickedOutside() }
            }
        } else if !monitor, let watchID {
            MouseWatch.shared.remove(watchID)
            self.watchID = nil
            if let clickMonitor { NSEvent.removeMonitor(clickMonitor) }
            clickMonitor = nil
            model.cancelHover()
        }
        if model.active != draws { model.active = draws }
        if feed.islandDraws != draws { feed.islandDraws = draws }
        if draws && wanted {
            if monitor {
                updateMousePassthrough()
            } else {
                ignoresMouseEvents = model.mode == .idle
            }
            super.orderFrontRegardless()
        } else {
            ignoresMouseEvents = true
            orderOut(nil)
        }
    }

    private static func savedStyle() -> IslandCompactStyle {
        DisplayEnvironment.preferences.style
    }

    private static func savedSetting() -> IslandSetting {
        DisplayEnvironment.preferences.island
    }

    /// 有刘海的屏优先；都没有刘海就留在现在这块屏，再不行才回主屏。
    private func hostScreen() -> NSScreen? {
        if let notched = notchedScreen() { return notched }
        return screen ?? NSScreen.main ?? NSScreen.screens.first
    }

    private func place() {
        guard let scr = hostScreen() else {
            applyDraws()
            return
        }
        let placement = islandPlacement(of: scr)
        if model.placement != placement { model.placement = placement }
        model.screenFrame = scr.frame
        let width = max(IslandLayout.openWidth, IslandLayout.toastWidth, placement.notchWidth + IslandLayout.wing * 2 + 40) + 16 + 24
        let height = min(scr.frame.height, placement.notchHeight + 620)
        let size = CGSize(width: width, height: height)
        let screens = DisplayEnvironment.screens.map(\.display)
        let target: CGRect
        let customPosition: Bool
        if let custom = DisplayEnvironment.layoutStore.islandFrame(size: size, among: screens) {
            customPosition = custom.isCustom
            target = custom.frame
        } else {
            customPosition = false
            target = IslandLayout.frame(size: size, screenFrame: scr.frame, notchMidX: placement.notchMidX)
        }
        if model.isCustomPosition != customPosition { model.isCustomPosition = customPosition }
        if !target.equalTo(frame) { setFrame(target, display: true) }
        model.panelFrame = target
        applyDraws()
    }

    @objc private func screensChanged() {
        place()
    }

    @objc func refreshPreferences() {
        if !Thread.isMainThread {
            DispatchQueue.main.async { [weak self] in self?.refreshPreferences() }
            return
        }
        let style = Self.savedStyle()
        if model.style != style { model.style = style }
        let move = DisplayEnvironment.layoutStore.isMoveMode
        if model.moveMode != move {
            model.moveMode = move
            dragOverlay.isHidden = !move
        }
        place()
    }
}

@MainActor
private final class IslandHitContainerView: NSView {
    private unowned let model: IslandModel

    init(frame: NSRect, model: IslandModel) {
        self.model = model
        super.init(frame: frame)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not supported")
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        let rect = model.interactiveScreenRect
        guard !rect.isEmpty else { return nil }
        if let window {
            let screenPoint = window.convertPoint(toScreen: point)
            guard rect.contains(screenPoint) else { return nil }
        }
        return super.hitTest(point)
    }
}

@MainActor
private final class IslandDragOverlayView: NSView {
    var onDragBegan:(()->Void)?
    private var moved=false
    var hitBandHeight: CGFloat = 52
    var onFinishedDrag: (() -> Void)?
    private var dragOrigin: NSPoint?
    var isDragging: Bool { dragOrigin != nil }

    private var dragRect: NSRect {
        let w = min(bounds.width, 280)
        return NSRect(x: (bounds.width - w) / 2, y: max(0, bounds.height - hitBandHeight), width: w, height: hitBandHeight)
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { !isHidden }

    override func hitTest(_ point: NSPoint) -> NSView? {
        guard !isHidden, dragRect.contains(point) else { return nil }
        return self
    }

    override func resetCursorRects() {
        super.resetCursorRects()
        if !isHidden { addCursorRect(dragRect, cursor: .openHand) }
    }

    override func mouseDown(with event: NSEvent) {
        moved=false
        dragOrigin = event.locationInWindow
        NSCursor.closedHand.push()
    }

    override func mouseDragged(with event: NSEvent) {
        guard let start = dragOrigin, let window else { return }
        if !moved {guard hypot(event.locationInWindow.x-start.x,event.locationInWindow.y-start.y)>=3 else{return};moved=true;onDragBegan?()}
        let screenPoint = window.convertPoint(toScreen: event.locationInWindow)
        window.setFrameOrigin(CGPoint(x: screenPoint.x - start.x, y: screenPoint.y - start.y))
    }

    override func mouseUp(with event: NSEvent) {
        guard dragOrigin != nil else { return }
        dragOrigin = nil
        NSCursor.pop()
        if moved {onFinishedDrag?()}
    }
}
