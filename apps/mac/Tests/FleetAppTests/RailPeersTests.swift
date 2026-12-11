import AppKit
import SwiftUI
import FleetCore
import Testing
@testable import FleetApp

/// Other fleets' secretaries on the screen-edge member bar (peer chat contract U1).
@Suite @MainActor
struct RailPeersTests {
    let captain = RailMember(key: "cap", name: "Captain", isCaptain: true, status: .working)
    let crew = RailMember(key: "crew", name: "Crew", isCaptain: false, captainKey: "cap", status: .asking, askCount: 1)
    let busy = PeerChatPeer(id: "card-busy", kind: .card, alias: "旁边那台", secretaryName: "书记甲", connection: "connected", secretaryLive: "busy")
    let idle = PeerChatPeer(id: "card-idle", kind: .card, alias: "对面那台", connection: "connected", secretaryLive: "idle")
    let online = PeerChatPeer(id: "up-0011223344556677", kind: .upstream, alias: "楼上那台", fp8: "Ab12Cd34", connection: "connected")
    let offline = PeerChatPeer(id: "card-off", kind: .card, alias: "出差那台", connection: "disconnected", secretaryLive: "busy", lastConnectedAt: "1999-01-02T08:30:00+08:00", queued: 3)

    @Test func peerRowsFollowTheMembersAfterASeparatorGap() throws {
        let engine = RailEngine(side: .right)
        engine.setMembers([captain, crew])
        let before = engine.rows.map(\.width)
        engine.setPeers([busy, idle, online, offline], language: "zh")
        #expect(engine.rows.map(\.id) == ["cap", "crew", "@peer:card-busy", "@peer:card-idle", "@peer:up-0011223344556677", "@peer:card-off"])
        #expect(engine.rows.prefix(2).map(\.width) == before, "member rows are unchanged")
        #expect(engine.members == [captain, crew], "peers never join the members")
        let lastMember = engine.rows[1], firstPeer = engine.rows[2], secondPeer = engine.rows[3]
        #expect(firstPeer.top == lastMember.top + lastMember.height + RailEngine.gap + RailPeers.separatorGap)
        #expect(secondPeer.top == firstPeer.top + firstPeer.height + RailEngine.gap, "only the first peer row gets the extra gap")
        #expect(engine.rows.dropFirst(2).allSatisfy { $0.peer != nil && $0.need == nil && $0.askCount == 0 && $0.depth == 0 && $0.disclosure == nil })
        #expect(engine.rows.map(\.member.name).dropFirst(2) == ["旁边那台 的书记", "对面那台 的书记", "楼上那台 的上游书记", "出差那台 的书记"])
        engine.setPeers([], language: "zh")
        #expect(engine.rows.map(\.id) == ["cap", "crew"])
        engine.setMembers([])
        engine.setPeers([idle], language: "zh")
        #expect(engine.rows.map(\.id) == ["@peer:card-idle"] && engine.rows[0].top == 0, "no gap without members above")
    }

    @Test func fourStatesAndOfflineGoesGrey() {
        let engine = RailEngine(side: .left)
        engine.setMembers([captain])
        engine.setPeers([busy, idle, online, offline], language: "en")
        let peers = engine.rows.compactMap(\.peer)
        #expect(peers.map(\.presence) == [.busy, .idle, .online, .offline])
        #expect(engine.rows.dropFirst().map(\.member.status) == [.idle, .idle, .idle, .off], "an offline row is laid out as off, so it is dimmed")
        #expect(PeerAvatar.color(.busy) == Tone.of(.working) && PeerAvatar.color(.idle) == Tone.of(.idle))
        #expect(PeerAvatar.color(.online) == Tone.done && PeerAvatar.color(.offline) == nil, "offline is a hollow ring")
        #expect(engine.rows.map(\.member.name).dropFirst() == ["旁边那台's secretary", "对面那台's secretary", "楼上那台's upstream secretary", "出差那台's secretary"])
        engine.setPeers([busy, idle, online, offline], language: "zh")
        #expect(engine.rows[1].member.name == "旁边那台 的书记", "a language change renames the rows")
    }

    @Test func peerRowsStayOutOfMemberCountsAndOperations() {
        let engine = RailEngine(side: .right)
        engine.setMembers([captain, crew])
        let team = RailRoster.Branches(engine.members).team(of: captain)
        engine.setPeers([busy, offline], language: "zh")
        #expect(RailRoster.Branches(engine.members).team(of: captain) == team, "the six-state tallies only see members")
        #expect(engine.rows.first { $0.id == "cap" }?.need == team.need)
        #expect(!engine.members.contains { $0.key.hasPrefix(RailPeers.keyPrefix) })
        #expect(RailPeers.member(busy, "zh", presence: .busy).key == "@peer:card-busy" && !RailPeers.member(busy, "zh", presence: .busy).isCaptain)
    }

    @Test func clickingAPeerRowOpensItsChatAndNotAMember() {
        let engine = RailEngine(side: .right)
        engine.setMembers([captain])
        engine.setPeers([online], language: "zh")
        var peers: [String] = [], members: [String] = []
        engine.onOpenPeer = { peers.append($0) }
        engine.onOpenMember = { members.append($0.key) }
        engine.activate("@peer:up-0011223344556677")
        #expect(peers == ["up-0011223344556677"] && members.isEmpty)
        engine.activate("cap")
        #expect(peers == ["up-0011223344556677"] && members == ["cap"])
    }

    @Test func pillsCarryTheBadgeTooltipAndSeparator() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("rail-peers-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let feed = FleetFeed(env: env)
        for lang in ["zh", "en"] {
            feed.language = lang
            let engine = RailEngine(side: .right)
            engine.setMembers([captain, crew])
            let queued = PeerChatPeer(id: "queued", kind: .card, alias: "Desk", connection: "connected", queued: 2)
            let never = PeerChatPeer(id: "never", kind: .card, alias: "Desk", connection: "disconnected")
            let exited = PeerChatPeer(id: "stopped", kind: .card, alias: "Annex", connection: "connected", secretaryLive: "exited")
            let examples = [busy, idle, online, offline, queued, never, exited]
            engine.setPeers(examples, language: lang)
            let canvas = RailCanvas(engine: engine, feed: feed)
            canvas.frame = NSRect(x: 0, y: 0, width: engine.windowWidth, height: engine.contentHeight)
            engine.setMoveMode(true) // settle the visible rows off screen, including the offline opacity
            canvas.sync()
            let tips = canvas.subviews.compactMap(\.toolTip)
            #expect(tips.contains("旁边那台 · 书记甲"), "card: their name and their secretary's name, no fingerprint")
            #expect(tips.contains("对面那台"))
            #expect(tips.contains(lang == "en" ? "楼上那台 · Fingerprint Ab12Cd34" : "楼上那台 · 指纹 Ab12Cd34"), "upstream adds fp8")
            #expect(!tips.contains { $0.contains("up-0011223344556677") }, "ids are not shown")
            let shotNames = ["busy", "idle", "online", "offline", "queued-2", "offline-empty", "offline-exited"]
            let hosts = canvas.subviews.compactMap { $0 as? NSHostingView<RailPill> }
            for (index, peer) in examples.enumerated() {
                let row = try #require(engine.rows.first { $0.peer == peer })
                let pill = try #require(hosts.first { $0.toolTip == RailPeers.tooltip(peer, lang) &&
                    $0.rootView.c.peer?.presence == peer.presence }).rootView
                let content = try #require(pill.c.peer)
                let expected = peer.queued > 0 ? (lang == "en" ? "\(peer.queued) queued" : "待送 \(peer.queued)") : nil
                #expect(content.queuedLabel == expected)
                if peer.id == offline.id {
                    // Same local clock the web view displays, irrespective of the machine running the test.
                    let date = try #require(UpdatePushRequest.stampDate("1999-01-02T08:30:00+08:00"))
                    let parts = Calendar.current.dateComponents([.hour, .minute], from: date)
                    let time = String(format: "%02d:%02d", try #require(parts.hour), try #require(parts.minute))
                    #expect(content.detail == L("离线 · 上次在线 \(time)", "Offline · last seen \(time)", lang))
                } else if peer.id == never.id {
                    #expect(content.detail == L("还没连上过", "Never connected", lang))
                } else if peer.id == exited.id {
                    #expect(content.detail == L("对方书记没在跑", "Their secretary isn't running", lang))
                } else {
                    #expect(content.detail == nil)
                }
                #expect(content.badge == RailPeers.badge(lang) && content.first == (index == 0))
                let host = NSHostingView(rootView: ZStack { Color(white: 0.18); pill.opacity(row.opacity) })
                host.frame = NSRect(x: 0, y: 0, width: row.width + 2 * RailPill.bleed, height: row.height + 2 * RailPill.bleed)
                let png = try #require(OffscreenShot.png(host, dark: true))
                OffscreenShot.write(png, name: "rail-peer-\(lang)-\(shotNames[index])")
            }
        }
        #expect(RailPeers.badge("zh") == "非本舰队" && RailPeers.badge("en") == "Not in this fleet")
        #expect(RailPeers.badgeWidth("en", queued: 0, spacing: 8) > RailPeers.badgeWidth("zh", queued: 0, spacing: 8))
    }

    @Test func pollerReadsThePeersRouteEveryIntervalAndKeepsRowsOnAFailedRead() async throws {
        var urls: [URL] = []
        var answers: [Data?] = [Data(PeerChatPeersFixture.reply.utf8), nil, Data(#"{"error":"x"}"#.utf8), Data(#"{"peers": []}"#.utf8)]
        var delivered: [[PeerChatPeer]] = []
        let poller = PeerRailPoller(interval: .milliseconds(30)) { url in
            urls.append(url)
            // After the scripted answers nothing more can be read, so exactly two lists are handed over however late the test looks.
            return answers.isEmpty ? nil : answers.removeFirst()
        }
        poller.onPeers = { delivered.append($0) }
        poller.start(boardURL: URL(string: "http://127.0.0.1:1/")!)
        let limit = Date().addingTimeInterval(15)
        while delivered.count < 2 && Date() < limit { try await Task.sleep(for: .milliseconds(10)) }
        poller.stop()
        #expect(urls.first?.absoluteString == "http://127.0.0.1:1/api/peer-chat/peers")
        #expect(delivered.first?.map(\.id) == ["card-a", "up-0011223344556677"])
        #expect(delivered.count == 2 && delivered[1] == [], "an empty answer clears, unreadable ones are skipped")
        let calls = urls.count
        try await Task.sleep(for: .milliseconds(120))
        #expect(urls.count == calls, "stop ends polling")
        #expect(PeerRailPoller.interval == .seconds(5))
    }
}

enum PeerChatPeersFixture {
    static let reply = """
    {"at": "1999-01-02T10:00:00Z", "peers": [
      {"id": "card-a", "kind": "card", "alias": "旁边那台", "fp8": null, "secretary_name": "书记甲", "connection": "connected",
       "secretary_live": "idle", "last_connected_at": "1999-01-02T09:59:58Z", "queued": 0, "blocked": null,
       "revoked_by_peer": false, "legacy": false},
      {"id": "up-0011223344556677", "kind": "upstream", "alias": "楼上那台", "fp8": "Ab12Cd34", "secretary_name": null,
       "connection": "disconnected", "secretary_live": null, "last_connected_at": null, "queued": 1, "blocked": null,
       "revoked_by_peer": false, "legacy": true}
    ]}
    """
}

extension RailPeersTests {
    @Test func queuedCountChangesThePillAndReservesItsWidth() throws {
        let engine = RailEngine(side: .right)
        for language in ["zh", "en"] {
            var widths: [CGFloat] = []
            for count in [0, 2, 20, 0] {
                let peer = PeerChatPeer(id: "desk", kind: .card, alias: "Desk", connection: "connected", queued: count)
                engine.setPeers([peer], language: language)
                widths.append(try #require(engine.rows.first).width)
            }
            #expect(widths[1] > widths[0], "the queued label needs space on the pill")
            #expect(widths[2] > widths[1], "the second digit must fit")
            #expect(widths[3] == widths[0], "the queue drained")
        }
    }
}

extension RailPeersTests {
    @Test func movingFromMemberCardToPeerDismissesMemberActions() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let engine = RailEngine(side: .left)
        let canvas = RailCanvas(engine: engine, feed: FleetFeed(env: env))
        engine.onContent = { [weak canvas] in canvas?.sync() }
        engine.autoHover = false
        engine.setMembers([captain])
        engine.setPeers([busy], language: "zh")
        engine.windowFrame = CGRect(x: 0, y: 0, width: engine.windowWidth, height: engine.contentHeight)
        canvas.frame = engine.windowFrame
        let link = canvas.displayLink(target: engine, selector: #selector(RailEngine.step(_:)))
        defer { engine.close(); link.invalidate() }
        func hover(_ row: RailEngine.Row) {
            engine.fakeMouse = CGPoint(x: 20, y: engine.windowFrame.maxY - RailEngine.padV - row.top - row.height / 2)
            engine.step(link)
        }
        engine.openImmediately()
        hover(engine.rows[0])
        let deadline = Date().addingTimeInterval(5)
        while !engine.cardOn && Date() < deadline { try await Task.sleep(for: .milliseconds(20)) }
        try #require(engine.cardOn && engine.cardKey == captain.key)
        try #require(!canvas.cardArea.isNull)
        hover(engine.rows[1])
        #expect(engine.hoverKey == RailPeers.key(busy.id))
        #expect(!engine.cardOn, "a peer only has a tooltip")
        #expect(canvas.cardArea.isNull, "the old member actions must lose their hit area")
        hover(engine.rows[0])
        #expect(engine.cardOn && engine.cardKey == captain.key)
        engine.setMembers([])
        #expect(canvas.cardArea.isNull, "the member disappeared while the card was open")
    }
}

extension RailPeersTests {
    @Test func planeRejectsPeerRowKeys() {
        let engine = RailEngine(side: .right)
        engine.setMembers([captain])
        engine.setPeers([busy], language: "zh")
        #expect(engine.openForLanding(on: busy.id) == nil)
        #expect(engine.openForLanding(on: RailPeers.key(busy.id)) == nil)
        #expect(!engine.isOpen)
        #expect(engine.openForLanding(on: captain.key)?.row.id == captain.key)
        engine.close()
    }
}
