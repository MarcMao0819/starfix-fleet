import AppKit
import SwiftUI
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@Suite @MainActor
struct RailPeersWindowTests {
    private func withClient(_ run: @MainActor (ClientWindow, WKWebView) async throws -> Void) async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let suite = "rail-peer-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        defer { client.teardown() }
        let deadline = Date().addingTimeInterval(20)
        while !client.bridge.pageLoaded && Date() < deadline { try await Task.sleep(for: .milliseconds(20)) }
        try #require(client.bridge.pageLoaded)
        try await run(client, #require(client.bridge.webView))
    }

    @Test func peerClickPresentsHiddenMainWindowWithDetachedModules() async throws {
        for module in ["member", "composer"] {
            try await withClient { client, web in
                let engine = RailEngine(side: .right)
                engine.onOpenPeer = client.openPeerChat
                let panel = ModulePanel(view: NSView())
                client.modules.install(panel, id: module, frame: CGRect(x: 150, y: 150, width: 400, height: 180), name: module)
                client.orderOut(nil)
                #expect(!client.isVisible)
                let peer = PeerChatPeer(id: module, kind: .card, alias: "Desk", connection: "connected")
                engine.setPeers([peer], language: "en")
                engine.activate(RailPeers.key(peer.id))
                #expect(client.isVisible, "main window should be visible for the peer conversation")
                let paneOpen = try await web.evaluateJavaScript("!document.querySelector('#peerChatPane').hidden")
                #expect(paneOpen as? Bool == true)
            }
        }
    }
}

extension RailPeersWindowTests {
    @Test func railTracksWebTransitionsWhileBoardStillReportsConnected() async throws {
        try await withClient { client, web in
            let feed = FleetFeed(env: client.env)
            let drawer = MemberDrawer(env: client.env, feed: feed)
            defer { drawer.teardown() }
            client.modules.drawer = drawer
            let peer = PeerChatPeer(id: "desk", kind: .card, alias: "Desk", connection: "connected", secretaryLive: "busy")
            let other = PeerChatPeer(id: "other", kind: .card, alias: "Other", connection: "connected", secretaryLive: "idle")
            drawer.setPeers([peer, other])
            client.bridge.invoke("FleetRemote", "list", [["id": peer.id, "alias": peer.alias, "address": "Desk"]])
            let steps: [(String, [String: Any], Bool)] = [
                ("connecting", ["connecting": true], true),
                ("delivery receipt", ["send_status": ["code": "sent"]], true),
                ("connected", ["members": []], false),
                ("disconnected", ["error": "closed"], true),
                ("manual disconnect", ["peer": ["manual_off": true]], true),
                ("recent roster", ["members": []], true),
                ("backoff", ["peer": ["retry": ["attempt": 1, "seconds": 5]]], true),
                ("reconnected", ["peer": ["manual_off": false]], false)
            ]
            for (step, data, expectedOffline) in steps {
                client.bridge.invoke("FleetRemote", "update", ["host": peer.id, "data": data])
                let webOffline = try await web.evaluateJavaScript("FleetRemote.isOfflineTransition('desk')")
                #expect(webOffline as? Bool == expectedOffline, "web: \(step)")
                drawer.setPeers([peer, other]) // an unchanged board poll must preserve the local transition
                let rows = drawer.engine.rows.suffix(2)
                #expect(rows.first?.member.status == (expectedOffline ? .off : .idle), "rail: \(step)")
                #expect(rows.last?.member.status == .idle)
                let canvas = try #require(drawer.contentView as? RailCanvas)
                let host = try #require(canvas.subviews.compactMap { $0 as? NSHostingView<RailPill> }
                    .first { $0.toolTip == peer.alias })
                #expect(host.rootView.c.peer?.presence == (expectedOffline ? .offline : .busy), "dot: \(step)")
            }
        }
    }
}

extension RailPeersWindowTests {
    @Test func railPeersStayOutOfSixStateCountsAndAllRecipients() async throws {
        try await withClient { client, web in
            let drawer = MemberDrawer(env: client.env, feed: FleetFeed(env: client.env))
            defer { drawer.teardown() }
            let states: [RailStatus] = [.idle, .working, .asking, .blocked, .receipt, .off]
            let members = states.map { RailMember(key: $0.rawValue, name: $0.rawValue, isCaptain: false, status: $0) }
            let roster = Dictionary(uniqueKeysWithValues: members.map { ($0.key, ["name": $0.name, "role": "crew", "backend": "tmux"]) })
            try JSONSerialization.data(withJSONObject: roster).write(to: client.env.fleetTable)
            drawer.engine.setMembers(members)
            let peer = PeerChatPeer(id: "desk", kind: .card, alias: "Desk", connection: "connected")
            drawer.setPeers([peer])
            #expect(drawer.engine.rows.last?.peer == peer)
            #expect(drawer.engine.members == members)
            for status in states { #expect(drawer.engine.members.filter { $0.status == status }.count == 1) }
            client.bridge.pushMembers()
            let recipients = try await web.evaluateJavaScript("""
                Fleet.memberView(Fleet.state.board, Fleet.state.members).map(row => row.key).filter(Boolean).sort()
                """)
            #expect(recipients as? [String] == members.map(\.key).sorted())
        }
    }
}
