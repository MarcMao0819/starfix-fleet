import Foundation
import FleetCore
import Testing
import WebKit
@testable import FleetApp

/// Runs only inside the paired-board harness with its private roster and tmux server; the app starts the loopback board.
/// A registered iTerm row that names no tab is refused with a reason and offered migration instead.
@MainActor
struct ItermGhostPairTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["STARFIX_PAIR_SOCKET"] != nil))
    func unprovenItermMemberExplainsAndOffersMigration() async throws {
        let process = ProcessInfo.processInfo.environment
        let home = URL(fileURLWithPath: try #require(process["FLEET_HOME"]))
        try #require(FileManager.default.fileExists(atPath: home.appendingPathComponent("paired-board-fixture").path))
        let env = try MemberOperationPair.environment(home: home)
        let server = BoardServer(env)
        defer { server.stop() }
        let local = try await server.ensureRunning()
        let bridge = WebBridge(env: env)
        bridge.managementServer = server
        let view = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 840, height: 640))
        bridge.loadPage(named: "client.html")
        defer { bridge.stopPolling(); view.stopLoading() }
        let deadline = ContinuousClock.now + .seconds(10)
        while !bridge.pageLoaded, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(30)) }
        try #require(bridge.pageLoaded)
        bridge.setBoardURL(local)

        func js(_ body: String, _ arguments: [String: Any] = [:]) async throws -> Any? {
            try await view.callAsyncJavaScript(body, arguments: arguments, in: nil, contentWorld: .page)
        }
        func read(_ path: String) async throws -> [String: Any] {
            let result = try await js("""
                const response = await BoardRequest.fetch(url);
                return {status: response.status, data: await response.json()};
                """, ["url": local.absoluteString + "/api/" + path])
            let reply = try #require(result as? [String: Any])
            try #require(reply["status"] as? Int == 200, "The owner must read the paired management API")
            return try #require(reply["data"] as? [String: Any])
        }

        // The row names no tab, so the paired backend answers from the roster alone and never contacts iTerm.
        // It must leave the roster exactly as the harness wrote it for the member operations that follow.
        let roster = home.appendingPathComponent("fleet-table.json")
        let original = try Data(contentsOf: roster)
        var table = try #require(JSONSerialization.jsonObject(with: original) as? [String: Any])
        let ghost = ["name": "Sample ghost", "role": "crew", "captain": "sample-lead", "vendor": "claude",
                     "backend": "iterm", "agent_session": "unrelated-conversation"]
        let written = try JSONSerialization.data(withJSONObject: table.merging(["sample-ghost": ghost]) { _, new in new })
        try written.write(to: roster)
        defer { try? original.write(to: roster) }
        table = [:]

        let board = try await read("board")
        let members = try #require(board["members"] as? [[String: Any]])
        let row = try #require(members.first { $0["key"] as? String == "sample-ghost" })
        #expect(row["backend"] as? String == "iterm")
        #expect(row["can_reseat"] as? Bool == false && row["reseat_reason"] as? String == "binding_required")
        let preview = try await read("member-close-preview?member=sample-ghost")
        #expect(preview["allowed"] as? Bool == false && preview["reason"] as? String == "binding_unknown")
        #expect(preview["backend"] as? String == "iterm" && preview["preview_id"] is NSNull)

        let copy: [String: [String: String]] = [
            "zh": ["status": "无法核实终端归属，已保留登记。", "back": "返回", "migrate": "迁入 tmux",
                   "switch": "切座", "reason": "需要先核实会话绑定，可迁入 tmux"],
            "en": ["status": "Terminal ownership is unclear. The registration was kept.", "back": "Back",
                   "migrate": "Move into tmux", "switch": "Switch seat",
                   "reason": "Verify the session binding or move the session into tmux."],
        ]
        for lang in ["zh", "en"] {
            let text = try #require(copy[lang])
            _ = try await js("""
                const forward = Fleet.postNative;
                window.sent = [];
                Fleet.postNative = message => { if (message.type === 'importFleet') window.sent.push(message.type); else forward(message); };
                Fleet.setLang(lang, true);
                FleetClient.openMemberOperation({action: 'close', key: 'sample-ghost'});
                """, ["lang": lang])
            let dialog = try await js("""
                const end = Date.now() + 6000;
                while (Date.now() < end) {
                  const box = document.querySelector('dialog.member-ops-dialog[open]');
                  const status = box && box.querySelector('[role=status]');
                  if (status) return {status: status.textContent,
                    buttons: [...box.querySelectorAll('footer button')].map(b => b.textContent)};
                  await new Promise(resolve => setTimeout(resolve, 40));
                }
                return null;
                """)
            let shown = try #require(dialog as? [String: Any], "The refused closure preview must explain itself")
            let buttons = try #require(shown["buttons"] as? [String])
            #expect(shown["status"] as? String == text["status"])
            #expect(buttons == [text["back"], text["migrate"]], "Only Back and migration; no confirmation without a ticket")
            _ = try await js("""
                const box = document.querySelector('dialog.member-ops-dialog[open]');
                [...box.querySelectorAll('footer button')].find(b => b.textContent === migrate).click();
                """, ["migrate": try #require(text["migrate"])])
            let migration = try await js("return window.sent;")
            #expect(migration as? [String] == ["importFleet"])
            _ = try await js("""
                const box = document.querySelector('dialog.member-ops-dialog[open]');
                [...box.querySelectorAll('footer button')].find(b => b.textContent === back).click();
                """, ["back": try #require(text["back"])])
            let closed = try await js("return !document.querySelector('dialog.member-ops-dialog[open]');")
            #expect(closed as? Bool == true)

            _ = try await js("""
                window.sent = [];
                Fleet.setMembers([{key: 'sample-lead', name: 'Sample lead', role: 'captain', vendor: 'codex', backend: 'tmux', main: true},
                                  {key: 'sample-ghost', name: 'Sample ghost', role: 'crew', captain: 'sample-lead', vendor: 'claude', backend: 'iterm'}]);
                Fleet.setLang(lang, true);
                Fleet.refreshBoard();
                """, ["lang": lang])
            let seated = try await js("""
                const end = Date.now() + 6000;
                while (Date.now() < end) {
                  const listed = Fleet.state.board?.members?.some(m => m.key === 'sample-ghost' && m.reseat_reason === 'binding_required');
                  const row = listed && document.querySelector('#membersCol .mrow[data-key="sample-ghost"]');
                  if (row) {
                    if (row.getClientRects().length) { row.click(); return true; }
                    const chevron = document.querySelector('#membersCol .lead[data-key="sample-lead"] .cap-chev');
                    if (chevron && /Expand|展开/.test(chevron.getAttribute('aria-label') || '')) chevron.click();
                  }
                  await new Promise(resolve => setTimeout(resolve, 40));
                }
                return false;
                """)
            try #require(seated as? Bool == true, "The unproven member must be selectable in the seat panel")
            let panel = try await js("""
                const end = Date.now() + 6000;
                while (Date.now() < end) {
                  const host = document.querySelector('#memberSeat');
                  const reason = host && !host.hidden && host.querySelector('.seat-reason');
                  if (reason) {
                    const buttons = [...host.querySelectorAll('button')];
                    return {reason: reason.textContent, texts: buttons.map(b => b.textContent), disabled: buttons.map(b => b.disabled)};
                  }
                  await new Promise(resolve => setTimeout(resolve, 40));
                }
                return null;
                """)
            let seat = try #require(panel as? [String: Any], "The seat panel must explain the refused switch")
            let texts = try #require(seat["texts"] as? [String])
            let disabled = try #require(seat["disabled"] as? [Bool])
            #expect(seat["reason"] as? String == text["reason"])
            let switchLabel = try #require(text["switch"])
            let index = try #require(texts.firstIndex(of: switchLabel), "The switch control must stay visible")
            #expect(disabled[index] == true, "The switch must stay disabled without a proven binding")
            #expect(texts.contains(try #require(text["migrate"])))
            _ = try await js("""
                [...document.querySelectorAll('#memberSeat button')].find(b => b.textContent === migrate).click();
                """, ["migrate": try #require(text["migrate"])])
            let seatMigration = try await js("return window.sent;")
            #expect(seatMigration as? [String] == ["importFleet"])
        }
        let kept = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: roster)) as? [String: Any])
        #expect(kept["sample-ghost"] as? [String: String] == ghost, "Refusals must leave the registration untouched")
    }
}
