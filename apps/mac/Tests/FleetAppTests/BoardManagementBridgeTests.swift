import Foundation
import FleetCore
import Testing
import WebKit
@testable import FleetApp

/// The integration driver provides the paired backend scripts, a disposable roster and a loopback forward.
/// The app starts the board itself, so it holds the owner token.
@MainActor
struct BoardManagementBridgeTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["STARFIX_TEST_PAIRED_BOARD"] == "1"))
    func localAndForwardedManagement() async throws {
        let process = ProcessInfo.processInfo.environment
        let home = URL(fileURLWithPath: try #require(process["FLEET_HOME"]))
        let forward = try #require(Int(process["STARFIX_TEST_FORWARD_PORT"] ?? ""))
        let marker = home.appendingPathComponent("paired-board-fixture")
        try #require(FileManager.default.fileExists(atPath: marker.path))
        let env = try MemberOperationPair.environment(home: home)
        let server = BoardServer(env)
        defer { server.stop() }
        let local = try await server.ensureRunning()
        let remote = try #require(URL(string:"http://127.0.0.1:\(forward)"))
        let bridge = WebBridge(env: env)
        bridge.managementServer = server
        let view = bridge.makeWebView(frame: CGRect(x:0, y:0, width:840, height:640))
        // Real packaged page and message handler. No visible window or terminal.
        bridge.loadPage(named:"client.html")
        defer { bridge.stopPolling(); view.stopLoading() }
        let end = ContinuousClock.now + .seconds(10)
        while !bridge.pageLoaded, ContinuousClock.now < end { try await Task.sleep(for:.milliseconds(30)) }
        try #require(bridge.pageLoaded)
        func status(_ base: URL, _ path: String, _ body: [String:Any]? = nil) async throws -> Int {
            let value = try await view.callAsyncJavaScript("""
                const options = body ? {method:'POST',body:JSON.stringify(body)} : {};
                const response = await BoardRequest.fetch(base + path, options);
                return response.status;
                """, arguments:["body":body as Any? ?? NSNull(), "base":base.absoluteString, "path":path],
                in:nil, contentWorld:.page)
            return try #require(value as? Int)
        }
        let job = UUID().uuidString
        let proposal = ["member":"sample-lead", "case":"example.md"]
        let reseat: [String:Any] = ["request_id":job,"members":["sample-absent"],"seat":"main"]
        bridge.setBoardURL(local)
        let proposed = try await status(local, "/api/case-propose", proposal)
        let submitted = try await status(local, "/api/reseat", reseat)
        let polled = try await status(local, "/api/reseat-status?request_id=" + job)
        #expect(proposed == 200)
        #expect(submitted == 202)
        #expect(polled == 200)
        let ownerBoard = try await view.callAsyncJavaScript("""
            const response = await BoardRequest.fetch(base+'/api/board');
            const member = (await response.json()).members.find(m=>m.key==='sample-lead');
            return !!member && member.reseat_reason !== 'read_only';
            """, arguments:["base":local.absoluteString], in:nil, contentWorld:.page)
        #expect(ownerBoard as? Bool == true)

        var protectedReads = ["/api/reseat-status?request_id=" + job]
        var writes = [("/api/case-propose", proposal as [String:Any]), ("/api/reseat", reseat)]
        if let socket = process["STARFIX_PAIR_SOCKET"] {
            protectedReads += ["/api/member-options", "/api/member-close-preview?member=sample-lead",
                               "/api/member-operation?request_id=" + job]
            for (action, selector) in [("create","form select"), ("close","footer button.primary")] {
                bridge.invoke("FleetClient", "openMemberOperation", ["action":action,"key":"sample-lead"])
                let ready = try await view.callAsyncJavaScript("""
                    const end=Date.now()+5000;
                    while (Date.now()<end) {
                      const box=document.querySelector('dialog.member-ops-dialog[open]');
                      if (box?.querySelector(selector)) { box.querySelector('footer button').click(); return !box.open; }
                      await new Promise(resolve=>setTimeout(resolve,40));
                    }
                    return false;
                    """, arguments:["selector":selector], in:nil, contentWorld:.page)
                try #require(ready as? Bool == true, "Native entry must open and cancel the shared member dialog")
            }
            try await MemberOperationPair.exercise(view: view, local: local, home: home, socket: socket)
            writes += [("/api/member-create", ["name":"Sample","role":"crew","vendor":"claude","request_id":job]),
                       ("/api/member-close", ["member":"sample-lead","request_id":job])]
        }
        for (path, body) in writes {
            var bare = URLRequest(url:local.appendingPathComponent(String(path.dropFirst())))
            bare.httpMethod = "POST"
            bare.setValue("application/json", forHTTPHeaderField:"Content-Type")
            bare.httpBody = try JSONSerialization.data(withJSONObject:body)
            let (_, response) = try await URLSession.shared.data(for:bare)
            #expect((response as? HTTPURLResponse)?.statusCode == 403)
        }
        for path in protectedReads {
            let url = try #require(URL(string: path, relativeTo: local))
            let (_, response) = try await URLSession.shared.data(from: url)
            #expect((response as? HTTPURLResponse)?.statusCode == 403, "Bare management read must be refused")
        }
        let demo = home.appendingPathComponent(DemoMarker.fileName)
        try Data(DemoMarker.contents.utf8).write(to: demo)
        for (path, body) in writes where path.hasPrefix("/api/member-") {
            let result = try await status(local, path, body)
            #expect(result == 403)
        }
        for path in protectedReads {
            let result = try await status(local, path)
            #expect(result == 403, "Demo management read must be refused")
        }
        let demoCase = try await status(local, "/api/case-propose", proposal)
        let demoSeat = try await status(local, "/api/reseat", reseat)
        #expect(demoCase == 403)
        #expect(demoSeat == 403)
        try FileManager.default.removeItem(at: demo)

        bridge.setBoardURL(remote)
        for (path, body) in writes where path.hasPrefix("/api/member-") {
            let result = try await status(remote, path, body)
            #expect(result == 403)
        }
        let remoteCase = try await status(remote, "/api/case-propose", proposal)
        let remoteSeat = try await status(remote, "/api/reseat", reseat)
        for path in protectedReads {
            let result = try await status(remote, path)
            #expect(result == 403, "Forwarded management read must be refused")
        }
        #expect(remoteCase == 403)
        #expect(remoteSeat == 403)
    }
}
