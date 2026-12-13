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
        // 投递前后都要回主线程，单独进程可避免把其他界面测试占用主线程的时间算进投递。
        #if compiler(>=6.2)
        try await #require(processExitsWith: .success) {
            try await Self.checkDesktopTimeout()
        }
        #else
        try await Self.checkDesktopTimeout()
        #endif
    }

    private static func checkDesktopTimeout() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("desk-unconfirmed-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        let hungDesktop = scripts.appendingPathComponent("send-desktop.py")
        try "import signal\nsignal.alarm(10)\nsignal.pause()\n".write(to: hungDesktop, atomically: true, encoding: .utf8)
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
        try #require(fleetFeatures.codexDesktop.enabled(in: defaults))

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

        let start = ContinuousClock.now
        let (status, queuedFor) = await bridge.send(
            id: "req-desk-unconfirmed-1",
            text: "桌面超时无回执",
            plainText: "桌面超时无回执",
            to: "desk"
        )
        try #require(ContinuousClock.now - start < .seconds(4.5))
        try #require(status == "unconfirmed")
        try #require(queuedFor == nil)

        let chatText = try String(contentsOf: env.ownerChat, encoding: .utf8)
        try #require(chatText.contains("（未确认送达）桌面超时无回执"))
        try #require(chatText.contains("\"deliveryId\":\"req-desk-unconfirmed-1\""))
        try #require(chatText.contains("\"recipientKey\":\"desk\""))
    }
}
