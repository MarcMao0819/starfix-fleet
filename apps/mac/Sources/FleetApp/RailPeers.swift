import AppKit
import SwiftUI
import FleetCore

/// Secretaries of other fleets on the screen-edge member bar (peer chat contract U1).
/// They sit after this fleet's members, never join `RailEngine.members`, so the counts, hover cards,
/// member operations and paper plane landings cannot reach them.
enum RailPeers {
    /// Row keys carry a prefix no member key starts with.
    static let keyPrefix = "@peer:"
    /// Extra space above the first peer row, where the separator line is drawn.
    static let separatorGap: CGFloat = 14
    static let badgeFontSize: CGFloat = 10

    static func key(_ id: String) -> String { keyPrefix + id }

    /// "<alias> 的书记"; an upstream that gives no secretary name (an older build) is "<alias> 的上游书记".
    static func name(_ peer: PeerChatPeer, _ lang: String) -> String {
        if peer.kind == .upstream && peer.secretaryName == nil {
            return L("\(peer.alias) 的上游书记", "\(peer.alias)'s upstream secretary", lang)
        }
        return L("\(peer.alias) 的书记", "\(peer.alias)'s secretary", lang)
    }

    static func badge(_ lang: String) -> String { L("非本舰队", "Not in this fleet", lang) }

    /// Their name for the computer and their secretary's name; upstreams add the 8-character fingerprint.
    static func tooltip(_ peer: PeerChatPeer, _ lang: String) -> String {
        let fp = peer.kind == .upstream ? peer.fp8.map { L("指纹 \($0)", "Fingerprint \($0)", lang) } : nil
        return [peer.alias, peer.secretaryName, fp].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// The stand-in member a peer row is laid out with: crew sized, greyed (`off`) while offline.
    static func member(_ peer: PeerChatPeer, _ lang: String, presence: PeerChatPeer.Presence) -> RailMember {
        RailMember(key: key(peer.id), name: name(peer, lang), isCaptain: false,
                   status: presence == .offline ? .off : .idle)
    }

    static func offlineDetail(_ peer: PeerChatPeer, _ lang: String) -> String {
        if peer.secretaryLive == "exited" { return L("对方书记没在跑", "Their secretary isn't running", lang) }
        guard let date = peer.lastConnectedAt.flatMap(UpdatePushRequest.stampDate) else {
            return L("还没连上过", "Never connected", lang)
        }
        let clock = date.formatted(.verbatim(
            "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
            locale: Locale(identifier: "en_US_POSIX"), timeZone: .current, calendar: Calendar(identifier: .gregorian)))
        return L("离线 · 上次在线 \(clock)", "Offline · last seen \(clock)", lang)
    }

    static func queuedLabel(_ count: Int, _ lang: String) -> String? {
        guard count > 0 else { return nil }
        return L("待送 \(count)", "\(count) queued", lang)
    }

    /// Match the font, capsule padding and HStack gaps used by PeerRailPill.
    static func badgeWidth(_ lang: String, queued: Int, spacing: CGFloat) -> CGFloat {
        let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: badgeFontSize, weight: .medium)]
        let width = ceil((badge(lang) as NSString).size(withAttributes: attributes).width) + 12 + spacing
        guard let count = queuedLabel(queued, lang) else { return width }
        return width + spacing + ceil((count as NSString).size(withAttributes: attributes).width)
    }
}

/// The two independent parts of FleetRemote.isOfflineTransition: reader data and peer retry state.
struct RailPeerConnections {
    private struct Host {
        var readerOffline = false
        var peerPaused = false
        var offline: Bool { readerOffline || peerPaused }
    }
    private var hosts: [String: Host] = [:]

    func presence(of peer: PeerChatPeer) -> PeerChatPeer.Presence {
        if peer.kind == .card, hosts[peer.id]?.offline == true { return .offline }
        return peer.presence
    }

    /// Consume the same list and update messages as the web view. Only an effective change needs a redraw.
    mutating func receive(_ method: String, _ argument: Any?) -> Bool {
        if method == "list", let rows = argument as? [[String: Any]] {
            let previous = hosts
            hosts = [:]
            for id in rows.compactMap({ $0["id"] as? String }) { hosts[id] = previous[id] ?? Host() }
            return previous.contains { id, host in host.offline && hosts[id] == nil }
        }
        guard method == "update", let message = argument as? [String: Any],
              let id = message["host"] as? String, var host = hosts[id],
              let data = message["data"] as? [String: Any] else { return false }
        let wasOffline = host.offline
        if let peer = data["peer"] as? [String: Any] {
            host.peerPaused = peer["manual_off"] as? Bool == true || peer["retry"] is [String: Any]
        } else if data["send_status"] == nil && (data["member"] as? String ?? "").isEmpty {
            host.readerOffline = data["connecting"] as? Bool == true || !(data["error"] as? String ?? "").isEmpty
        }
        hosts[id] = host
        return host.offline != wasOffline
    }
}

/// What a peer pill draws besides the shared pill content.
struct PeerPillContent: Equatable {
    var presence: PeerChatPeer.Presence
    var detail: String?
    var queuedLabel: String?
    var badge: String
    /// "外" or "X".
    var mark: String
    /// The first peer row draws the separator above itself.
    var first: Bool

    init(_ peer: PeerChatPeer, presence: PeerChatPeer.Presence, language: String, first: Bool) {
        self.presence = presence
        self.first = first
        detail = presence == .offline ? RailPeers.offlineDetail(peer, language) : nil
        queuedLabel = RailPeers.queuedLabel(peer.queued, language)
        badge = RailPeers.badge(language)
        mark = L("外", "X", language)
    }
}

/// Polls `GET /api/peer-chat/peers` through the owner-token management route every five seconds.
@MainActor
final class PeerRailPoller {
    typealias Fetch = (URL) async -> Data?
    static let interval: Duration = .seconds(5)

    var onPeers: (([PeerChatPeer]) -> Void)?
    private let fetch: Fetch
    private let interval: Duration
    private var task: Task<Void, Never>?

    init(interval: Duration = PeerRailPoller.interval, fetch: @escaping Fetch) {
        self.interval = interval
        self.fetch = fetch
    }

    /// The board's owner-token route; anything but a 200 reply is no answer.
    static func fetch(_ url: URL, from server: BoardServer) async -> Data? {
        guard let reply = try? await server.managementRequest(method: "GET", url: url, body: nil), reply.status == 200 else { return nil }
        return reply.json
    }

    /// A reply that cannot be read keeps the rows already shown.
    func start(boardURL: URL) {
        stop()
        let url = boardURL.appendingPathComponent("api/peer-chat/peers")
        task = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if let data = await fetch(url), !Task.isCancelled, let peers = PeerChatPeer.parse(data) { onPeers?(peers) }
                try? await Task.sleep(for: interval)
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
    }
}

/// A peer row: dashed avatar with "外"/"X", the name, a "Not in this fleet" text badge and the four-state dot.
struct PeerRailPill: View {
    let c: PillContent
    let peer: PeerPillContent
    var measureAvatar: (CGRect) -> Void

    var body: some View {
        let label = VStack(alignment: c.right ? .trailing : .leading, spacing: 0) {
            Text(c.name)
                .font(.system(size: c.layout.fontSize, weight: .medium))
                .foregroundStyle(.white.opacity(peer.presence == .offline ? 0.75 : 1))
            if let detail = peer.detail {
                Text(detail)
                    .font(.system(size: RailPeers.badgeFontSize))
                    .foregroundStyle(.white.opacity(0.8))
            }
        }
        .lineLimit(1)
        .fixedSize()
        let badge = Text(peer.badge)
            .font(.system(size: RailPeers.badgeFontSize, weight: .medium))
            .foregroundStyle(.white.opacity(0.75))
            .lineLimit(1)
            .fixedSize()
            .padding(.horizontal, 6)
            .padding(.vertical, 1.5)
            .overlay(Capsule().stroke(.white.opacity(0.4), lineWidth: 1))
        let queued = peer.queuedLabel.map { text in
            Text(text)
                .font(.system(size: RailPeers.badgeFontSize, weight: .medium))
                .foregroundStyle(.white.opacity(0.85))
                .fixedSize()
        }
        let avatar = PeerAvatar(mark: peer.mark, size: c.layout.avatar, presence: peer.presence, badgeLeading: !c.right)
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("peerPill")) } action: { measureAvatar($0) }
        HStack(spacing: c.layout.spacing) {
            if c.right { queued; badge; label; avatar } else { avatar; label; badge; queued }
        }
        .padding(.leading, c.right ? c.layout.endPadding : 4)
        .padding(.trailing, c.right ? 4 : c.layout.endPadding)
        .frame(width: c.width, height: c.height)
        .background(
            ZStack {
                GlassBackground(shape: Capsule())
                    .shadow(color: .black.opacity(0.26), radius: 10, y: 6)
                Capsule().fill(.white.opacity(c.hot ? 0.08 : 0))
                    .animation(.easeOut(duration: 0.12), value: c.hot)
            }
        )
        .overlay(alignment: .top) {
            if peer.first {
                Rectangle().fill(.white.opacity(0.3)).frame(height: 1)
                    .offset(y: -(RailEngine.gap + RailPeers.separatorGap) / 2)
            }
        }
        .coordinateSpace(name: "peerPill")
        .padding(RailPill.bleed)
        .environment(\.colorScheme, .dark)
    }
}

/// Dashed outline and a text mark; the state dot sits on the outer corner. Offline is a hollow grey ring.
struct PeerAvatar: View {
    let mark: String
    let size: CGFloat
    let presence: PeerChatPeer.Presence
    var badgeLeading = false

    static func color(_ presence: PeerChatPeer.Presence) -> Color? {
        switch presence {
        case .busy: return Tone.of(.working)
        case .idle: return Tone.of(.idle)
        case .online: return Tone.done
        case .offline: return nil
        }
    }

    var body: some View {
        let dot = size * 0.34
        ZStack {
            Circle().fill(.white.opacity(0.08))
            Circle().strokeBorder(.white.opacity(0.7), style: StrokeStyle(lineWidth: 1.2, dash: [3, 2.5]))
            Text(mark).font(.system(size: size * 0.46, weight: .semibold)).foregroundStyle(.white)
        }
        .frame(width: size, height: size)
        .overlay(alignment: badgeLeading ? .topLeading : .topTrailing) {
            Group {
                if let color = Self.color(presence) {
                    Circle().fill(color).overlay(Circle().stroke(.black.opacity(0.35), lineWidth: 1))
                } else {
                    Circle().strokeBorder(Color.gray, lineWidth: 1.5)
                }
            }
            .frame(width: dot, height: dot)
            .offset(x: badgeLeading ? -dot * 0.2 : dot * 0.2, y: -dot * 0.2)
        }
    }
}
