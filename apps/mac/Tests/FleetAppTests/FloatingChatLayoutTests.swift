import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@MainActor
@Suite(.serialized)
struct FloatingChatLayoutTests {
    private func waitFor(_ condition: () async throws -> Bool) async throws -> Bool {
        let deadline = Date().addingTimeInterval(12)
        repeat {
            if try await condition() { return true }
            try await Task.sleep(for: .milliseconds(50))
        } while Date() < deadline
        return false
    }

    @Test func growingEditorKeepsChatOutsideTheEntireInput() async throws {
        let process = ProcessInfo.processInfo.environment
        let parent = process["FLEET_HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        let env = try FleetEnv.load(["FLEET_HOME": parent.appendingPathComponent(UUID().uuidString).path,
                                     "FLEET_SCRIPTS_DIR": parent.path, "FLEET_TMUX": "/usr/bin/false"])
        try FileManager.default.createDirectory(at: env.fleetHome, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        try Data(#"{"crew":{"name":"Crew","role":"crew","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let suite = "floating-chat-layout-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        try #require(InterfaceStyleStore(defaults).switchStyle(to: .minimal, screens: DisplayEnvironment.screens.map(\.display)))
        let demo = process["FLEET_PREFERENCES_SUITE"] == "floating-chat-preview" && PreviewCapture.outputDirectory != nil
        if demo { NSApplication.shared.setActivationPolicy(.prohibited) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let modules = client.modules
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: DisplayPreferences(defaults))
        modules.drawer = drawer
        var planeLayout: [String: Any]?
        drawer.dockAction = { [weak client] action, fields in
            if action == "planeLayout", let json = fields["geometry"] {
                planeLayout = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any]
            }
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        defer { client.teardown(); drawer.teardown(); feed.stop() }
        try #require(try await waitFor { client.bridge.pageLoaded && modules.composerGroup.count == 3 })
        client.presentPreferredSurface()
        client.openMemberSurface(key: "crew", name: "Crew")
        let main = try #require(client.bridge.webView)
        let chat = try #require(modules.panels["member"])
        let composer = try #require(modules.panels["composer"])
        let quota = try #require(modules.panels["quota"])
        let web = try #require(composer.moduleView as? WKWebView)
        try #require(try await waitFor {
            try await main.evaluateJavaScript("FleetModules.memberJoined() && FleetModules.memberChatExpanded()") as? Bool == true
        })
        drawer.setPlaneView(WKWebView(frame: .zero))
        let overlay = try #require(drawer.planeOverlay)
        let visible = try #require(composer.screen).visibleFrame
        let minimum = try #require(ModuleAppearance.piece("member")?.minHeight)
        for side in [SeamDetector.Edge.left, .right] {
            drawer.attachMembersToSide(side)
            for height in [minimum, min(minimum + 150, visible.height - 210)] {
                let box = CGRect(x: visible.midX - 210, y: visible.maxY - height - 120, width: 420, height: 120)
                modules.performAssemblyBatch {
                    composer.setFrame(box, display: true)
                    chat.setFrame(CGRect(x: box.minX, y: box.maxY, width: box.width, height: height), display: true)
                    quota.setFrame(CGRect(x: box.minX, y: box.minY - 28, width: box.width, height: 28), display: true)
                }
                try #require(abs(chat.frame.minY - composer.frame.maxY) <= 1)
                // A second composer row raises its minimum (e.g. an attachment or question action).
                modules.receive(["command": "fitHeight", "id": "composer", "height": CGFloat(144),
                                 "minimumHeight": CGFloat(144)], source: main)
                try #require(composer.frame.height == 144)
                let overlap = max(0, composer.frame.maxY - chat.frame.minY)
                drawer.placeDock()
                let relative = try #require(planeLayout?["chat"] as? [CGFloat])
                #expect(relative == [chat.frame.minX - overlay.frame.minX, overlay.frame.maxY - chat.frame.maxY,
                                     chat.frame.width, chat.frame.height])
                let chatFrame = chat.frame
                let composerFrame = composer.frame
                let order = (NSWindow.windowNumbers(options: []) ?? []).map(\.intValue)
                let rect = try #require(try await web.evaluateJavaScript("""
                    (() => {
                        const r = document.getElementById('memberInput').getBoundingClientRect();
                        return [r.top / innerHeight, r.bottom / innerHeight, r.height / innerHeight];
                    })()
                    """) as? [CGFloat])
                #expect(rect[2] > 0 && rect[0] >= 0 && rect[1] <= 1)
                let inputTop = composerFrame.maxY - rect[0] * composerFrame.height
                #expect(chatFrame.minY >= inputTop - 0.5)
                #expect(overlap <= 0.5)
                #expect(abs(chatFrame.maxY - visible.maxY) <= 1)
                let point = CGPoint(x: composerFrame.midX, y: inputTop - 2)
                let windows = [(chat, chatFrame), (composer, composerFrame)].filter { $0.1.contains(point) }.map { $0.0 }
                if let hit = order.compactMap({ number in windows.first { $0.windowNumber == number } }).first {
                    print("Input upper edge routes to \(hit.moduleID)")
                    #expect(hit === composer)
                }
                if !demo, side == .right, height == minimum {
                    try await dropAtTopEdge(of: web, env: env)
                }
                if demo, height == minimum, side == .right, let dir = PreviewCapture.outputDirectory {
                    PreviewCapture.captureOwnWindowsComposite([chat, composer, quota, drawer],
                        to: dir.appendingPathComponent("short-composer.png"))
                }
                print("Floating layout \(side) chat=\(height) overlap=\(overlap) inputCovered=\(max(0, inputTop - chatFrame.minY))")
            }
        }
    }

    private func dropAtTopEdge(of web: WKWebView, env: FleetEnv) async throws {
        let content = "upper edge file contents"
        let saved = Attachments.directory(env).appendingPathComponent("upper-edge.txt")
        let accepted = try await web.callAsyncJavaScript("""
            const input = document.querySelector('#memberInput'), rect = input.getBoundingClientRect();
            const target = document.elementFromPoint(rect.x + rect.width / 2, rect.top + 2);
            if (target !== input) return false;
            const transfer = new DataTransfer();
            transfer.items.add(new File([content], 'upper-edge.txt', {type:'text/plain'}));
            return ['dragover','drop'].every(type => !target.dispatchEvent(
                new DragEvent(type, {bubbles:true,cancelable:true,dataTransfer:transfer})));
            """, arguments: ["content": content], in: nil, contentWorld: .page)
        try #require(accepted as? Bool == true)
        try #require(try await waitFor {
            try await web.evaluateJavaScript("""
                [...document.querySelectorAll('.attach-chip:not(.saving):not(.failed) .attach-name')]
                  .some(el => el.textContent === 'upper-edge.txt')
                """) as? Bool == true
        })
        #expect(try Data(contentsOf: saved) == Data(content.utf8))
        print("Upper-edge drop: attachment tray and file contents verified")
    }
}
