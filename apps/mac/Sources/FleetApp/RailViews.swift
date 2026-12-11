import AppKit
import SwiftUI
import FleetCore

/// 状态用的四个颜色。颜色之外还有形状（角标、圆点、弧），不只靠颜色认。
enum Tone {
    /// 紫：等你定。
    static let ask = Color(red: 0.77, green: 0.64, blue: 1.0)
    /// 琥珀：卡住。
    static let block = Color(red: 0.97, green: 0.73, blue: 0.24)
    /// 绿：交了回执。
    static let done = Color(red: 0.25, green: 0.86, blue: 0.53)
    /// 红：上下文快满。
    static let hot = Color(red: 1.0, green: 0.37, blue: 0.33)
    /// 压在紫、琥珀、绿上面的深色字。
    static let ink = Color(red: 0.10, green: 0.06, blue: 0.20)

    static func of(_ status: RailStatus) -> Color {
        switch status {
        case .asking: return ask
        case .blocked: return block
        case .receipt: return done
        case .working: return .white
        case .idle, .off: return .white.opacity(0.35)
        }
    }
}

/// 过一会儿在主线程上做一件事；返回的东西可以拿来取消。
@MainActor
@discardableResult
func after(_ seconds: Double, _ body: @escaping @MainActor () -> Void) -> DispatchWorkItem {
    let item = DispatchWorkItem { MainActor.assumeIsolated { body() } }
    DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: item)
    return item
}

func compactCount(_ n: Double) -> String {
    n < 1000 ? String(Int(n.rounded())) : String(format: "%.1fk", n / 1000)
}

/// 浮在别的程序上面的窗口不当前台，第一下点击也要算数；滚轮交给外面。
final class FirstMouseHostingView<Content: View>: NSHostingView<Content> {
    var onScroll: ((CGFloat) -> Void)?

    required init(rootView: Content) {
        super.init(rootView: rootView)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not supported")
    }

    override var needsPanelToBecomeKey: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func scrollWheel(with event: NSEvent) {
        if let onScroll {
            onScroll(event.scrollingDeltaY)
        } else {
            super.scrollWheel(with: event)
        }
    }
}

/// 老系统上的毛玻璃：能透出窗口后面别的程序。
private struct BehindWindowBlur: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = .hudWindow
        view.blendingMode = .behindWindow
        view.state = .active
        view.appearance = NSAppearance(named: .darkAqua)
        return view
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

/// 深色玻璃底：新系统用系统玻璃，老系统退到毛玻璃。内容叠在它上面（不放进玻璃里），头像颜色才不会被冲淡。
struct GlassBackground<S: InsettableShape>: View {
    let shape: S
    var strong = false

    var body: some View {
        if #available(macOS 26.0, *) {
            Color.clear.glassEffect(.clear.tint(.black.opacity(strong ? 0.6 : 0.5)), in: shape)
        } else {
            ZStack {
                BehindWindowBlur()
                Color.black.opacity(strong ? 0.4 : 0.3)
            }
            .clipShape(shape)
            .overlay(shape.strokeBorder(Color.white.opacity(0.18), lineWidth: 0.5))
        }
    }
}

/// 成员头像：舰长是圆角方块，舰员是圆。状态全画在头像上，不写字。
struct AvatarView: View {
    let mark: String
    let hue: Double
    var icon: String? = nil
    var neutral = false
    let isCaptain: Bool
    var size: CGFloat = 32
    var status: RailStatus = .idle
    /// 要负责人过来的事：等你定、卡住。栏里的舰长算的是他这一摊（连名下舰员），所以跟 `status` 分开给。
    var need: RailStatus?
    var askCount = 0
    var watermark: Double?
    /// 岛里、卡里的小头像不画状态。
    var showsState = false
    /// 角标朝哪边（贴右边的栏朝右上，贴左边的朝左上）。
    var badgeLeading = false
    /// 转圈、呼吸动不动（看不见的时候别白转）。
    var animates = true

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        // 转圈和呼吸自己计时，只有「干活、等你定」的头像才每帧重画；别的头像画一次就不动。
        if showsState, animates, !reduceMotion, status == .working || need == .asking {
            TimelineView(.animation(minimumInterval: 1.0 / 60)) { ctx in
                layers(clock: ctx.date.timeIntervalSinceReferenceDate)
            }
        } else {
            layers(clock: 0)
        }
    }

    private func layers(clock: Double) -> some View {
        let radius = isCaptain ? size * 0.33 : size / 2
        return ZStack {
            face(radius, clock: clock)
            if showsState {
                rings(radius, clock: clock)
                badges
            }
        }
        .frame(width: size, height: size)
    }

    private func face(_ radius: CGFloat, clock: Double) -> some View {
        let h = hue / 360
        let h2 = (hue + 26).truncatingRemainder(dividingBy: 360) / 360
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        let pulse = showsState && need == .asking && clock > 0 ? (0.5 - 0.5 * cos(clock * 2 * .pi / 2.4)) : 0
        return shape
            .fill(LinearGradient(
                colors: [Color(hue: h, saturation: 0.52, brightness: 0.96), Color(hue: h2, saturation: 0.78, brightness: 0.62)],
                startPoint: .topLeading, endPoint: .bottomTrailing
            ))
            .overlay(shape.strokeBorder(
                LinearGradient(colors: [.white.opacity(0.45), .clear], startPoint: .top, endPoint: .center), lineWidth: 1
            ))
            .overlay {
                if let icon, let image = MemberLook.icons[icon] {
                    Image(nsImage: image).resizable().scaledToFit().padding(size * 0.15)
                } else {
                    Text(mark)
                        .font(.system(size: size * (mark.count > 1 ? 0.38 : 0.44), weight: .bold))
                        .foregroundStyle(.white)
                        .shadow(color: .black.opacity(0.28), radius: 0.5, y: 1)
                }
            }
            .saturation(neutral || status == .off ? 0 : 1)
            .brightness(status == .off ? -0.08 : 0)
            .shadow(color: Tone.ask.opacity(0.85 * pulse), radius: 7 * pulse)
    }

    @ViewBuilder
    private func rings(_ radius: CGFloat, clock: Double) -> some View {
        let ring = RoundedRectangle(cornerRadius: radius + 3.5, style: .continuous)
        // 上下文水位：到 60% 才画，85% 以上变红。
        if status != .off, let wm = watermark, wm >= 60 {
            let f = min(max(wm / 100, 0), 1)
            let color = wm >= 85 ? Tone.hot : Tone.block
            ring.strokeBorder(
                AngularGradient(gradient: Gradient(stops: [
                    .init(color: color, location: 0), .init(color: color, location: f),
                    .init(color: .white.opacity(0.13), location: f), .init(color: .white.opacity(0.13), location: 1),
                ]), center: .center, startAngle: .degrees(-90), endAngle: .degrees(270)),
                lineWidth: 1.7
            )
            .padding(-3.5)
        }
        // 干活：外面一圈细弧在转。
        if status == .working {
            let phase = (clock / 1.5).truncatingRemainder(dividingBy: 1) * 360
            ring.strokeBorder(
                AngularGradient(gradient: Gradient(stops: [
                    .init(color: .clear, location: 0), .init(color: .clear, location: 0.52),
                    .init(color: .white.opacity(0.96), location: 0.97), .init(color: .clear, location: 1),
                ]), center: .center, angle: .degrees(phase)),
                lineWidth: 1.7
            )
            .padding(-3.5)
        }
    }

    @ViewBuilder
    private var badges: some View {
        let outline = Color(red: 0.09, green: 0.09, blue: 0.10).opacity(0.92)
        if let need {
            let label = need == .blocked ? "!" : (askCount > 1 ? String(askCount) : "")
            let color = need == .blocked ? Tone.block : Tone.ask
            Group {
                if label.isEmpty {
                    Circle().fill(color).frame(width: 11, height: 11)
                } else {
                    Text(label)
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(Tone.ink)
                        .padding(.horizontal, 4)
                        .frame(minWidth: 15, minHeight: 15)
                        .background(Capsule().fill(color))
                }
            }
            .overlay(Capsule().strokeBorder(outline, lineWidth: 2).padding(-2))
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: badgeLeading ? .topLeading : .topTrailing)
            .offset(x: badgeLeading ? -5 : 5, y: -5)
        }
        if status == .receipt {
            Circle().fill(Tone.done).frame(width: 10, height: 10)
                .overlay(Circle().strokeBorder(outline, lineWidth: 2).padding(-2))
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: badgeLeading ? .bottomLeading : .bottomTrailing)
                .offset(x: badgeLeading ? -3 : 3, y: 3)
        }
    }
}

/// 成员的字标和色相，栏里、岛里、卡里用同一份。
struct MemberLook: Equatable {
    let mark: String
    let hue: Double

    var icon: String? = nil
    var neutral = false

    @MainActor static let icons: [String: NSImage] = {
        guard let directory = WebResources.locateWebDirectory()?.appendingPathComponent("quota-icons") else { return [:] }
        let files = ["codex": "codex.png", "claude": "claude.png", "cursor": "cursor.svg", "opencode": "opencode.svg", "agy": "agy.png"]
        return files.compactMapValues { NSImage(contentsOf: directory.appendingPathComponent($0)) }
    }()

    static func table(for members: [RailMember]) -> [String: MemberLook] {
        let marks = RailRoster.marks(members)
        var out: [String: MemberLook] = [:]
        for (i, member) in members.enumerated() {
            let brand = member.shownVendor.lowercased().prefix { !" （-".contains($0) }
            let letter = ["glm": "G", "minimax": "M"][String(brand)]
            out[member.key] = MemberLook(mark: letter ?? marks[member.key] ?? "?",
                                         hue: RailRoster.hue(at: i), icon: String(brand))
        }
        return out
    }
}

extension RailMember {
    /// 名册和实际在跑的对不上时的一句话；一致、没认出来、名册没写：空串。
    func vendorHint(lang: String) -> String {
        guard let pair = vendorMismatch else { return "" }
        return L("名册写的是 \(pair.roster)，实际在跑 \(pair.live)", "Roster says \(pair.roster), actually running \(pair.live)", lang)
    }
}

/// 一句人话：这个人现在怎么样。
struct StatusLine {
    let tone: RailStatus
    let main: String
    var sub: String?

    /// `island` 是这块屏画不画灵动岛：不画的时候，题到客户端里答。
    static func of(_ m: RailMember, lang: String, island: Bool = true) -> StatusLine {
        switch m.status {
        case .asking:
            let place = island
                ? L("到顶上灵动岛答", "Answer in the island up top", lang)
                : L("在成员栏卡片里答", "Answer in the member card", lang)
            let more = m.askCount > 1
                ? L("还有 \(m.askCount - 1) 道，\(place)", "\(m.askCount - 1) more. \(place)", lang)
                : place
            let head = L("等你定", "Needs you", lang)
            return StatusLine(tone: .asking, main: m.detail.isEmpty ? head : "\(head)\(L("：", ": ", lang))\(m.detail)", sub: more)
        case .working:
            var text = m.activity.isEmpty ? L("施工中", "In progress", lang) : m.activity
            if let tokens = m.tokens, tokens > 0 {
                text += L(" · 这一轮 \(compactCount(Double(tokens))) 词元", " · \(compactCount(Double(tokens))) tokens this turn", lang)
            }
            return StatusLine(tone: .working, main: text)
        case .blocked:
            let head = L("卡住", "Blocked", lang)
            return StatusLine(tone: .blocked, main: m.detail.isEmpty ? head : "\(head)\(L("：", ": ", lang))\(m.detail)")
        case .receipt:
            let who = m.isCaptain ? L("等你验收", "waiting for your review", lang) : L("等舰长验收", "waiting for the captain's review", lang)
            let id = m.detail.isEmpty ? "" : " \(m.detail)"
            return StatusLine(tone: .receipt, main: L("交了回执\(id)，\(who)", "Receipt\(id) handed in, \(who)", lang))
        case .off:
            return StatusLine(tone: .off, main: L("没在跑，点一下重新开", "Not running. Click to start it again", lang))
        case .idle:
            return StatusLine(tone: .idle, main: m.activity.isEmpty ? L("看不出忙闲", "Can’t tell if busy", lang) : m.activity)
        }
    }
}
