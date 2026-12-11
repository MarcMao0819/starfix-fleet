import Foundation
import WebKit
import Testing
import FleetCore
@testable import FleetApp

@Suite @MainActor
struct RemoteBoardsTests {
    @Test @MainActor func addHostFieldsHaveRoomAfterAlertLayout() throws {
        let form = RemoteHostForm(boardPort: 9140)
        form.alert.layout()
        let grid = try #require(form.alert.accessoryView as? NSGridView)
        grid.layoutSubtreeIfNeeded()
        let fields = [form.alias, form.address, form.sshPort, form.port]
        #expect(fields.allSatisfy { $0.frame.width >= 260 })
        #expect(grid.numberOfRows == 5 && grid.column(at: 0).xPlacement == .trailing)
        #expect(form.alias.nextKeyView === form.address && form.address.nextKeyView === form.sshPort && form.sshPort.nextKeyView === form.port)
        #expect(form.sshPort.stringValue == "22")
        #expect(form.port.stringValue == "9140" && form.alert.buttons.first?.keyEquivalent == "\r")
    }

    @Test func validateRemoteSayReportsOversizedAndControlChars() {
        #expect(RemoteBoards.validateRemoteSay(member: "crew", text: "正常发话") == nil)
        #expect(RemoteBoards.validateRemoteSay(member: "crew", text: String(repeating: "a", count: 4001)) != nil)
        #expect(RemoteBoards.validateRemoteSay(member: "crew", text: "bad\u{0007}bell") != nil)
        #expect(RemoteBoards.validateRemoteSay(member: "", text: "hi") != nil)
    }

    @Test func sameKeyOnTwoHostsOpensOnlyTheSelectedTranscript() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let bridge = WebBridge(env: env)
        let web = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 900, height: 600))
        var opened: [String] = []
        bridge.onRemoteMessage = { type, body in
            if type == "remoteMember", let host = body["host"] as? String, let member = body["member"] as? String {
                opened.append(host + "/" + member)
            }
        }
        var loaded = false
        bridge.onPageLoaded = { loaded = true }
        bridge.loadPage(named: "client.html")
        let limit = Date().addingTimeInterval(10)
        while !loaded && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        try #require(loaded)
        _ = try await web.evaluateJavaScript("""
          Fleet.receiveBoard({members:[], chat:[{from:'remote:test', to:'crew', text:'审核样例'}]});
          FleetRemote.list([{id:'first', address:'one.example'}, {id:'second', address:'two.example'}]);
          FleetRemote.update({host:'first', data:{members:[{key:'crew',name:'同名成员',live:'idle'}]}});
          FleetRemote.update({host:'second', data:{members:[{key:'crew',name:'同名成员',live:'waiting'}]}});
          document.querySelectorAll('#remoteHosts .person')[1].click();
          FleetRemote.update({host:'first',data:{member:'crew',messages:[{text:'另一台'}]}});
          FleetRemote.update({host:'second',data:{member:'crew',messages:[{text:'选中的对话'}]}});
          true
        """)
        let result = try await web.evaluateJavaScript("""
          [document.querySelector('#remoteRead article').textContent,
           document.querySelectorAll('#remoteHosts .person')[1].textContent,
           document.querySelector('#remoteHosts details p').textContent]
        """) as? [String]
        #expect(result?[0].contains("选中的对话") == true)
        #expect(result?[0].contains("另一台") == false)
        #expect(result?[1] == "同名成员 · 等你确认")
        #expect(result?[2].contains("审核样例") == true)
        #expect(opened == ["second/crew"])
        _ = try await web.evaluateJavaScript("FleetRemote.update({host:'second',data:{error:'已断开'}}); true")
        let empty = try await web.evaluateJavaScript("document.querySelector('#remoteRead article').textContent") as? String
        #expect(empty == "已断开")
        let hint = try await web.evaluateJavaScript("""
          FleetRemote.update({host:'second', data:{send_status:{code:'not_paired', text:'那台电脑还没允许这台 Mac 发话，到那台上点允许'}}});
          document.querySelector('#remoteSendHint').textContent
        """) as? String
        #expect(hint == "那台电脑还没允许这台 Mac 发话，到那台上点允许")
        let locked = try await web.evaluateJavaScript("document.querySelector('#remoteSendBox').hidden") as? Bool
        #expect(locked == true)
        let unlocked = try await web.evaluateJavaScript("""
          FleetRemote.update({host:'second', data:{send_status:{code:'paired'}}});
          document.querySelector('#remoteSendBox').hidden
        """) as? Bool
        #expect(unlocked == false)
    }
}
