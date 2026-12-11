import AppKit
import SwiftUI
import FleetCore

/// The drawer owns one event window. The same card can peek from a closed bar or open
/// from a captain's hover row. Its controls never participate in the rail's display link.
@MainActor
final class RailEventCard: NSPanel {
    private let feed: FleetFeed
    private weak var drawer: MemberDrawer?
    private let host = FirstMouseHostingView(rootView: AnyView(EmptyView()))
    private var queue: [IslandEvent] = []
    private(set) var event: IslandEvent?
    private(set) var question: PendingQuestion?
    private(set) var selection: PendingQuestion.Option?
    private(set) var phase: Phase = .choose
    private(set) var failureReason: String?
    private(set) var doneText: String?
    private var timeout: DispatchWorkItem?
    private var overCard = false
    private var fromHover = false
    private var hoverRow: String?
    private var generation = 0
    enum Phase { case choose, sending, answered, failed }

    init(drawer: MemberDrawer, feed: FleetFeed) {
        self.drawer = drawer
        self.feed = feed
        super.init(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        title = "成员栏事件"
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        isFloatingPanel = true
        level = NSWindow.Level(rawValue: drawer.level.rawValue + 1)
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        isReleasedWhenClosed = false
        appearance = NSAppearance(named: .darkAqua)
        host.sizingOptions = [.intrinsicContentSize]
        contentView = host
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func makeKey() {}
    override func makeKeyAndOrderFront(_ sender: Any?) { orderFrontRegardless() }

    private var enabled: Bool { !feed.islandDraws && drawer?.isVisible == true }

    var containsMatter: Bool { event?.matterID != nil || queue.contains { $0.matterID != nil } }

    func reset() {
        timeout?.cancel()
        queue.removeAll()
        hoverRow = nil
        clear()
    }

    private func clear() {
        generation += 1
        timeout?.cancel()
        event = nil
        question = nil
        selection = nil
        phase = .choose
        failureReason = nil
        doneText = nil
        overCard = false
        fromHover = false
        orderOut(nil)
    }

    private func advance() {
        clear()
        guard !feed.islandDraws else { queue.removeAll(); return }
        while !queue.isEmpty {
            let next = queue.removeFirst()
            if (enabled || next.matterID != nil) && present(next) { break }
        }
    }

    func receive(_ events: [IslandEvent]) {
        guard !feed.islandDraws else { return }
        let newMatters = events.contains { $0.matterID != nil }
        if fromHover, let event, event.matterID != nil, events.contains(event) {
            fromHover = false
            schedule()
        }
        queue += events.filter { $0 != event && !queue.contains($0) }
        if event == nil || (newMatters && fromHover && !overCard && selection == nil && phase == .choose) {
            advance()
        } else if !queue.isEmpty && question?.qid.hasPrefix("matter:") == true && timeout == nil {
            schedule()
        }
    }

    func stateChanged(_ state: FleetState) {
        if let q = question, !state.questions.contains(q), phase == .choose { advance() }
        if case .reminder = event, let event, !state.reminders.contains(event) { advance() }
    }

    private func rowKey(_ key: String) -> String {
        RailRoster.captainKey(of: key, in: feed.state.members) ?? key
    }

    /// Returns true when the interactive panel replaces the read-only hover card.
    func hover(_ row: String?) -> Bool {
        guard enabled else { return false }
        let changed = hoverRow != row
        hoverRow = row
        guard let row, let q = feed.state.questions.first(where: { rowKey($0.askerKey) == row }) else {
            if changed && fromHover { schedule() }
            return false
        }
        if changed && fromHover && phase == .choose && selection == nil && question?.qid != q.qid { clear() }
        if event == nil && changed { _ = present(.asked(key: q.askerKey, qid: q.qid), hover: true) }
        return question.map { rowKey($0.askerKey) == row } == true
    }

    func pointer(_ inside: Bool) {
        guard event != nil, inside != overCard else { return }
        overCard = inside
        schedule()
    }

    private func retract() {
        guard isVisible, let drawer, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { advance(); return }
        let ticket = generation
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 0.14
            ctx.timingFunction = CAMediaTimingFunction(name: .easeIn)
            animator().alphaValue = 0
            animator().setFrame(frame.offsetBy(dx: drawer.engine.side == .right ? 16 : -16, dy: 0), display: true)
        } completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.generation == ticket else { return }
                if self.overCard || self.selection != nil, self.phase == .choose { self.render() } else { self.advance() }
            }
        }
    }

    private func schedule() {
        timeout?.cancel()
        timeout = nil
        if phase == .answered || phase == .failed {
            timeout = after(phase == .answered ? 1.8 : 5) { [weak self] in self?.advance() }
        } else if !overCard, phase == .choose, selection == nil {
            if fromHover, hoverRow != nil { return }
            // A new member question waits for an answer or dismissal. Yield when another event is waiting.
            if !fromHover, question?.qid.hasPrefix("matter:") == true, queue.isEmpty { return }
            timeout = after(fromHover ? 0.65 : 4.5) { [weak self] in self?.retract() }
        }
    }

    @discardableResult
    private func present(_ next: IslandEvent, hover: Bool = false) -> Bool {
        if case .asked(_, let id) = next {
            guard let q = feed.state.questions.first(where: { $0.qid == id }) else { return false }
            question = q
        }
        if case .reminder = next, !feed.state.reminders.contains(next) { return false }
        event = next
        fromHover = hover
        render(entering: true)
        schedule()
        return true
    }

    private func render(entering: Bool = false) {
        guard let event, let drawer else { return }
        let key: String
        let text: String
        let heading: String
        let lang = feed.language
        switch event {
        case let .asked(k, _):
            key = k; heading = L("等你定", "Needs you", lang); text = question?.stem ?? ""
        case let .reminder(k, _, message):
            key = k; heading = L("提醒", "Reminder", lang); text = message
        case let .file(k, path, _):
            key = k; heading = L("交付文件", "Delivered file", lang); text = URL(fileURLWithPath: path).lastPathComponent
        case let .receipt(k, task):
            key = k; heading = L("交了回执", "Receipt", lang); text = task
        case let .blocked(k, reason):
            key = k; heading = L("卡住", "Blocked", lang); text = reason
        }
        let member = feed.state.member(key)
        let look = MemberLook.table(for: feed.state.members)[key] ?? MemberLook(mark: "?", hue: 0)
        let matter = event.matterID != nil
        let engine = drawer.engine
        let row = engine.rows.first { $0.id == (matter ? key : rowKey(key)) }
        let ownerSlot = matter && (row == nil || !drawer.isVisible)
        let owner = L("负责人", "Owner", lang)
        let name = member?.name ?? (key.isEmpty ? owner : key)
        let view = RailCardView(owner: self, name: name, look: look, captain: member?.isCaptain == true,
                                heading: ownerSlot ? owner + " · " + heading : heading, text: text, question: question,
                                selection: selection, phase: phase, failureReason: failureReason, doneText: doneText, lang: lang)
        host.rootView = AnyView(view)
        host.invalidateIntrinsicContentSize()
        let size = host.intrinsicContentSize
        let right = engine.side == .right
        // The owner card uses the space above the member rows, even with the bar switched off.
        let center = ownerSlot ? drawer.frame.maxY - RailEngine.padV / 2
            : drawer.frame.maxY - RailEngine.padV - (row.map { $0.top + $0.height / 2 } ?? 0) + engine.scroll
        level = matter ? NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)
                       : NSWindow.Level(rawValue: drawer.level.rawValue + 1)
        let screen = drawer.screen?.visibleFrame ?? drawer.frame
        let inset = engine.isOpen ? engine.railWidth : 10
        var x = right ? drawer.frame.maxX - inset - size.width : drawer.frame.minX + inset
        if !entering && isVisible { x = frame.minX }
        let target = CGRect(x: min(max(x, screen.minX), max(screen.minX, screen.maxX - size.width)),
                            y: min(max(center - size.height / 2, screen.minY), max(screen.minY, screen.maxY - size.height)),
                            width: size.width, height: size.height)
        if entering && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            alphaValue = 0
            setFrame(target.offsetBy(dx: right ? 18 : -18, dy: 0), display: true)
            orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.18
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                animator().setFrame(target, display: true)
                animator().alphaValue = 1
            }
        } else {
            alphaValue = 1
            setFrame(target, display: true)
            orderFrontRegardless()
        }
    }

    func choose(_ option: PendingQuestion.Option) {
        guard phase == .choose, let question, question.options.contains(option) else { return }
        if question.fromTerminal && option.value == "open" {
            feed.openQuestionTerminal?(question.askerKey)
            advance()
        } else {
            selection = option
            schedule()
            render()
        }
    }

    func confirm() {
        guard phase == .choose, let selection, let q = question else { return }
        let ticket = generation
        phase = .sending
        failureReason = nil
        doneText = nil
        schedule()
        render()
        Task {
            let result = await feed.answer(q, option: selection)
            if result == .answered { feed.dismiss(qid: q.qid) }
            guard generation == ticket else { return }
            switch result {
            case .answered:
                doneText = nil
                phase = .answered
            case .unconfirmed:
                failureReason = nil
                phase = .failed
            case .saveFailed:
                failureReason = L("没答上，请再试", "Could not save the answer. Please try again.", feed.language)
                phase = .failed
            case .cancelled:
                phase = .choose
            }
            render()
            schedule()
        }
    }

    func dismissMatter() {
        guard phase == .choose, let q = question, q.qid.hasPrefix("matter:") else { return }
        let ticket = generation
        phase = .sending
        failureReason = nil
        doneText = nil
        schedule()
        render()
        Task {
            let result = await feed.dismissMatter(q)
            if result == .answered { feed.dismiss(qid: q.qid) }
            guard generation == ticket else { return }
            switch result {
            case .answered:
                doneText = L("负责人关掉了", "Closed by owner", feed.language)
                phase = .answered
            case .unconfirmed, .saveFailed, .cancelled:
                failureReason = L("没关上，请再试", "Could not close this question. Please try again.", feed.language)
                phase = .failed
            }
            render()
            schedule()
        }
    }

    func closeCard() { if phase != .sending { advance() } }

    func openItem() {
        guard let event else { return }
        switch event {
        case let .file(_, path, _):
            if !DeliveredFile.open(path, using: { NSWorkspace.shared.open($0) }) {
                phase = .failed
                render()
                schedule()
                return
            }
        case let .asked(key, id):
            if question?.fromTerminal == true { feed.openQuestionTerminal?(key) }
            else if id.hasPrefix("matter:") { feed.openMatter?(id) }
        case .reminder:
            break
        case let .receipt(key, _), let .blocked(key, _):
            drawer?.onOpenMember?(key, feed.state.member(key)?.name ?? key)
        }
        advance()
    }
}

@MainActor
private struct RailCardView: View {
    weak var owner: RailEventCard?
    let name: String
    let look: MemberLook
    let captain: Bool
    let heading: String
    let text: String
    let question: PendingQuestion?
    let selection: PendingQuestion.Option?
    let phase: RailEventCard.Phase
    let failureReason: String?
    let doneText: String?
    let lang: String

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 8) {
                AvatarView(mark: look.mark, hue: look.hue, icon: look.icon, isCaptain: captain, size: 26)
                Text(name).bold().lineLimit(1)
                Text(heading).foregroundStyle(question == nil ? Tone.done : Tone.ask)
                Spacer()
                Button { owner?.closeCard() } label: { Image(systemName: "xmark") }
                    .buttonStyle(.plain).disabled(phase == .sending).accessibilityLabel(L("收起", "Close", lang))
            }
            ViewThatFits(in: .vertical) {
                content
                ScrollView { content }
            }.frame(maxHeight: 340)
                .fixedSize(horizontal: false, vertical: true)
        }
        .font(.system(size: 13)).foregroundStyle(.white)
        .padding(14).frame(width: 300, alignment: .leading)
        .background(GlassBackground(shape: RoundedRectangle(cornerRadius: 18, style: .continuous)))
        .environment(\.colorScheme, .dark)
        .onHover { owner?.pointer($0) }
    }

    @ViewBuilder private var content: some View {
        VStack(alignment: .leading, spacing: 6) {
            if phase == .answered {
                let label = doneText ?? ((question?.qid.hasPrefix("matter:") == true
                    ? L("已送到", "Delivered", lang) : L("已答", "Answered", lang)) + " · " + (selection?.title ?? ""))
                Label(label, systemImage: "checkmark.circle.fill")
                    .foregroundStyle(Tone.done)
            } else if phase == .failed {
                Text(failureReason ?? (question == nil ? L("文件未打开", "File could not be opened", lang) : L("未确认送达", "Delivery unconfirmed", lang)))
                if let question, question.fromTerminal || question.qid.hasPrefix("matter:") {
                    action(question.fromTerminal ? L("看终端", "Open terminal", lang) : L("查看事项", "Open item", lang)) { owner?.openItem() }
                }
            } else {
                if !text.isEmpty { Text(text).fontWeight(.semibold).fixedSize(horizontal: false, vertical: true) }
                if let question {
                    ForEach(question.options) { option in
                        action(option.label + "　" + option.title, selected: selection == option) { owner?.choose(option) }
                    }
                    if let selection {
                        action(phase == .sending ? L("正在核对送达…", "Checking delivery…", lang) :
                                L("确认 ", "Confirm ", lang) + selection.label, selected: true) { owner?.confirm() }
                    }
                    if question.qid.hasPrefix("matter:") {
                        action(L("不用答了", "Dismiss", lang)) { owner?.dismissMatter() }
                    }
                } else if case .reminder = owner?.event {
                    EmptyView()
                } else {
                    let file: Bool = { if case .file = owner?.event { return true }; return false }()
                    action(file ? L("打开文件", "Open file", lang) : L("查看成员", "Open member", lang)) { owner?.openItem() }
                }
            }
        }.disabled(phase == .sending)
    }

    private func action(_ title: String, selected: Bool = false, run: @escaping () -> Void) -> some View {
        Button(action: run) {
            Text(title).fontWeight(selected ? .bold : .medium)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 9).padding(.vertical, 5)
                .background(RoundedRectangle(cornerRadius: 8).fill(selected ? Tone.ask.opacity(0.48) : Color.white.opacity(0.1)))
                .contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}
