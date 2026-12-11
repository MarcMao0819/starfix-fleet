import Foundation
import FleetCore
import Testing
@testable import FleetApp

@Suite("桌面成员投递状态映射")
@MainActor
struct DesktopDeliveryStatusTests {
    @Test("桌面成员 .unconfirmed 保持 unconfirmed，不折成 desktop-failed")
    func desktopUnconfirmedPreservesUnconfirmedStatus() {
        #expect(WebBridge.sayStatus(.unconfirmed, backend: "codex-desktop", effectiveFamily: "codex") == "unconfirmed")
        #expect(WebBridge.sayStatus(.unconfirmed, backend: "gemini-desktop", effectiveFamily: "gemini") == "unconfirmed")
        #expect(WebBridge.sayStatus(.delivered, backend: "codex-desktop", effectiveFamily: "codex") == "desktop-delivered")
        #expect(WebBridge.sayStatus(.queued, backend: "codex-desktop", effectiveFamily: "codex") == "desktop-queued")
        #expect(WebBridge.sayStatus(.failed("boom"), backend: "codex-desktop", effectiveFamily: "codex") == "desktop-failed")
        #expect(WebBridge.sayStatus(.queued, backend: "tmux", effectiveFamily: "codex") == "queued-wait")
        #expect(WebBridge.sayStatus(.unconfirmed, backend: "tmux", effectiveFamily: "claude") == "unconfirmed")
    }

    @Test("桌面成员超时且无回执时，WebBridge.send 返回 unconfirmed 并记未确认送达")
    func desktopTimeoutWithoutReceiptReturnsUnconfirmed() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("desk-unconfirmed-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        let hungDesktop = scripts.appendingPathComponent("send-desktop.py")
        try "import time\ntime.sleep(10)\n".write(to: hungDesktop, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: hungDesktop.path)

        let defaults = FeaturePreferences.preferences.defaults
        let priorCodexDesktop = fleetFeatures.codexDesktop.enabled(in: defaults)
        if !priorCodexDesktop {
            fleetFeatures.codexDesktop.set(true, in: defaults)
        }
        defer {
            if !priorCodexDesktop {
                fleetFeatures.codexDesktop.set(false, in: defaults)
            }
        }
        #expect(fleetFeatures.codexDesktop.enabled(in: defaults))

        let deskSession = UUID().uuidString.lowercased()
        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {
          "desk":{"name":"桌面五哥","role":"captain","vendor":"Codex","backend":"codex-desktop","agent_session":"\(deskSession)"}
        }
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let env = FleetEnv(
            fleetHome: dir,
            scriptsDir: scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil,
            deliveryTimeout: "0.2"
        )
        let bridge = WebBridge(env: env)
        defer { bridge.stopPolling() }

        let start = Date()
        let (status, queuedFor) = await bridge.send(
            id: "req-desk-unconfirmed-1",
            text: "桌面超时无回执",
            plainText: "桌面超时无回执",
            to: "desk"
        )
        #expect(Date().timeIntervalSince(start) < 4.5)
        #expect(status == "unconfirmed")
        #expect(queuedFor == nil)

        let chatText = try String(contentsOf: env.ownerChat, encoding: .utf8)
        #expect(chatText.contains("（未确认送达）桌面超时无回执"))
        #expect(chatText.contains("\"deliveryId\":\"req-desk-unconfirmed-1\""))
        #expect(chatText.contains("\"recipientKey\":\"desk\""))
    }
}
