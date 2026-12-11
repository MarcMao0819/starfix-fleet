import AppKit
import FleetCore
import Testing
import WebKit

@testable import FleetApp

extension ModuleWindowsTests {
    /// Switching to another app keeps an open quota detail; only clicks dismiss it.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["FLEET_SERIAL_SUITE"] == "1")) func appDeactivationKeepsUsageDetailOpen() async throws {
        let process = ProcessInfo.processInfo.environment
        let parent = process["FLEET_HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        let env = try FleetEnv.load(["FLEET_HOME": parent.appendingPathComponent(UUID().uuidString).path,
                                     "FLEET_SCRIPTS_DIR": parent.path, "FLEET_TMUX": "/usr/bin/false"])
        try FileManager.default.createDirectory(at: env.fleetHome, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        try Data(#"{"crew":{"name":"Crew","role":"crew","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let suite = "usage-deactivation-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let modules = client.modules
        defer {
            modules.load(reset: true)
            client.teardown()
        }
        var loaded = false
        client.onPageLoaded = { loaded = true }
        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)
        func until(_ predicate: () async throws -> Bool) async throws -> Bool {
            for _ in 0..<240 {
                if try await predicate() { return true }
                try await Task.sleep(for: .milliseconds(50))
            }
            return false
        }
        try #require(try await until { loaded })
        _ = try await web.evaluateJavaScript("Fleet.receiveUsage({quota:[{name:'Codex',week:40}]});true")
        client.setMoveMode(true, language: "zh")
        // Detach only the quota strip, the same way the browser layout test does, so no edge or orb group owns it.
        _ = try await web.evaluateJavaScript("""
            const h=document.querySelector('[data-module=quota]');
            h.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:7,clientX:20,clientY:20}));
            for (const t of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(t,{pointerId:7,clientX:innerWidth+66,clientY:100}));
            true
            """)
        try #require(try await until { modules.panels["quota"]?.isVisible == true })
        client.setMoveMode(false, language: "zh")
        let panel = try #require(modules.panels["quota"])
        let visible = try #require(panel.screen ?? NSScreen.main).visibleFrame
        panel.setFrameOrigin(CGPoint(x: visible.midX - panel.frame.width / 2, y: visible.midY))
        // The drop lands on a screen edge; clear that so the edge tuck (which closes the detail) stays out of this test.
        modules.edgeController(for: "quota").reset()
        let quota = try #require(panel.moduleView as? WKWebView)
        _ = try await quota.evaluateJavaScript("document.getElementById('quotaModule').click();true")
        try #require(try await until { modules.detail?.isVisible == true })
        #expect(modules.detail?.moduleID == "usage")

        var calls: [String] = []
        let forward = modules.invoke
        modules.invoke = { method, args in
            calls.append(method)
            forward?(method, args)
        }
        NotificationCenter.default.post(name: NSApplication.didResignActiveNotification, object: NSApp)
        try await Task.sleep(for: .milliseconds(300))
        #expect(!calls.contains("dismissUsage"))
        #expect(modules.detail?.isVisible == true && modules.detail?.moduleID == "usage")
    }
}
