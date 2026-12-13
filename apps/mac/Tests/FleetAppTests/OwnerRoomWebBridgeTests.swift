import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@MainActor
struct OwnerRoomWebBridgeTests {
    @Test func onlyASameMemberWithAnEnabledRoomAndATemplateMaySend() throws {
        for (member, enabled, template, allowed) in [
            ("sample-lead", true, "/fixture/reply - --re {re}", true),
            ("sample-other", true, "/fixture/reply - --re {re}", false),
            ("sample-lead", false, "/fixture/reply - --re {re}", false),
            ("sample-lead", true, "", false),
            ("sample-lead", true, " \t", false),
            ("sample-lead", true, "/fixture/reply -", false),
            ("sample-lead", true, "/fixture/reply - --re previous", false),
        ] {
            let data = try JSONSerialization.data(withJSONObject: [
                "member_key": member, "enabled": enabled, "reply_template": template, "rows": [],
            ])
            let page = OwnerRoomBoardPage.authorized(data, member: "sample-lead")
            #expect((page?.replyTemplate != nil) == allowed)
        }
    }

    @Test func filesBelongToTheNamedMemberReply() throws {
        let data = Data(#"""
        {"member_key":"sample-lead","enabled":true,"rows":[
          {"id":"room-one","from":"member","from_key":"sample-lead","files":[{"i":0,"kind":"image","path":"/fixture/a.webp","ok":true}]},
          {"id":"room-other","from":"member","from_key":"sample-other","files":[{"i":0,"kind":"image","path":"/fixture/b.webp","ok":true}]},
          {"id":"say-one","from":"owner","files":[{"i":0,"kind":"image","path":"/fixture/c.webp","ok":true}]}
        ]}
        """#.utf8)
        let page = try #require(OwnerRoomBoardPage.authorized(data, member: "sample-lead"))
        #expect(page.attachment(row: "room-one", index: 0)?.path == "/fixture/a.webp")
        #expect(page.attachment(row: "room-one", index: 1) == nil)
        #expect(page.attachment(row: "room-other", index: 0) == nil)
        #expect(page.attachment(row: "say-one", index: 0) == nil)
    }

    @Test func boardCapabilityControlsTheMemberTabAndNativeRefusalReturnsTheRoomCode() async throws {
        _ = NSApplication.shared
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME":home.path, "FLEET_SCRIPTS_DIR":home.path, "FLEET_TMUX":"/usr/bin/false"])
        try #"{"sample-lead":{"name":"Sample","role":"captain","backend":"tmux","vendor":"Claude"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let bridge = WebBridge(env: env)
        let view = bridge.makeWebView(frame: .zero)
        defer { bridge.stopPolling(); view.stopLoading() }
        bridge.loadPage(named: "client.html")
        for _ in 0..<200 where !bridge.pageLoaded { try await Task.sleep(for: .milliseconds(25)) }
        try #require(bridge.pageLoaded)

        let tabs = try await view.callAsyncJavaScript("""
            const row = {key:'sample-lead', name:'Sample', role:'captain', backend:'tmux'};
            Fleet.setMembers([row]);
            Fleet.state.board = {members:[row]};
            FleetClient.openMember({key:row.key,name:row.name,restoring:true});
            const absent = !document.querySelector('.owner-room-tabs');
            Fleet.state.board = {members:[{...row, capabilities:['owner_room']}]};
            FleetClient.openMember({key:row.key,name:row.name,restoring:true});
            return absent && !!document.querySelector('.owner-room-tabs') && !document.querySelector('#ownerRoomPane').hidden;
            """, arguments: [:], in: nil, contentWorld: .page)
        #expect(tabs as? Bool == true)

        let reply = try await view.callAsyncJavaScript("""
            return await new Promise(resolve => {
              Fleet.deliveryResult = (_id, status) => resolve(status);
              Fleet.postNative({type:'say', room:true, id:'say-fixture', to:'sample-lead', text:'Fixture'});
            });
            """, arguments: [:], in: nil, contentWorld: .page)
        #expect(reply as? String == "owner-room-disabled")
        #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))
    }
}
