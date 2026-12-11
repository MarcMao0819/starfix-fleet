import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@MainActor
struct WebBridgeReloadTests {
    @Test func eachNewDocumentReceivesTheCurrentBootstrap() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        let bridge = WebBridge(env: env)
        let view = bridge.makeWebView(frame: NSRect(x: 0, y: 0, width: 900, height: 650), moduleWindows: true)
        var loads = 0
        var replaced = 0
        bridge.onDocumentReplaced = { replaced += 1 }
        bridge.onPageLoaded = {
            loads += 1
            bridge.invoke("Fleet", "applyLang", "en")
        }
        for generation in 1...3 {
            let key = "captain-\(generation)"
            try Data(#"{"\#(key)":{"role":"captain","backend":"tmux","name":"Captain"}}"#.utf8).write(to: env.fleetTable)
            switch generation {
            case 1: bridge.loadPage(named: "client.html")
            case 2: try #require(view.reload() != nil)
            default: bridge.webViewWebContentProcessDidTerminate(view)
            }
            for _ in 0..<200 where loads < generation { try await Task.sleep(for: .milliseconds(25)) }
            try #require(loads == generation)
            #expect(replaced == generation - 1)
            let state = try await view.evaluateJavaScript("""
                [Fleet.state.members[0].key, Fleet.state.lang, typeof Fleet.state.features.quota,
                 typeof FleetModuleTokens.modules, window.previousDocument || 'fresh']
                """) as? [String]
            #expect(state == [key, "en", "boolean", "object", "fresh"])
            _ = try await view.evaluateJavaScript("window.previousDocument = true")
        }
    }
}
