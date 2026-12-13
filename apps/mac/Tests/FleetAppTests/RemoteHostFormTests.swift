import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite @MainActor
struct RemoteHostFormTests {
    @Test func checkResultsKeepTheSheetUntilItIsSafeToSave() async {
        for editing in [false, true] {
            for code in ["OK", "HOST_KEY_UNKNOWN", "HOST_KEY_CHANGED", "UNREACHABLE", "INVALID", "UNCONFIRMED", "OTHER"] {
                let form = RemoteHostForm(boardPort: 9140, address: "test-desk", editing: editing)
                var attempts = 0, saves: [Bool] = []
                form.check = { _ in
                    attempts += 1
                    return PeerCommandResult(code: code, reason: "")
                }
                form.save = { _, offline in saves.append(offline) }
                await form.submit()
                switch code {
                case "OK", "HOST_KEY_UNKNOWN":
                    #expect(saves == [false])
                case "UNREACHABLE":
                    #expect(saves.isEmpty)
                    #expect(form.status.stringValue == FormCopy.text(RemoteHostForm.unreachable))
                    await form.submit()
                    #expect(saves == [true])
                default:
                    #expect(saves.isEmpty && !form.status.stringValue.isEmpty && form.status.textColor == .systemRed)
                    if code == "HOST_KEY_CHANGED" { #expect(form.status.stringValue == FormCopy.text(RemoteHostForm.changed)) }
                }
                #expect(attempts == 1)
            }
        }
    }

    @Test func invalidInputsNeverReachTheHelper() async {
        let form = RemoteHostForm(boardPort: 9140, address: "desk", editing: true)
        form.check = { _ in Issue.record("invalid input reached check-address"); return nil }
        for field in [form.port, form.sshPort] {
            let original = field.stringValue
            for bad in ["0", "65536", "a", "-1", ""] {
                field.stringValue = bad
                await form.submit()
                #expect(!form.status.stringValue.isEmpty)
            }
            field.stringValue = original
        }
        form.address.stringValue = "-bad host"
        await form.submit()
        #expect(!form.status.stringValue.isEmpty)
    }

    @Test func knownHostFingerprintsMatchBackend() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let peers = root.appendingPathComponent("peers")
        try FileManager.default.createDirectory(at: peers, withIntermediateDirectories: true)
        try """
        fleet-peer-a ecdsa-sha2-nistp256 aG9zdA==
        fleet-peer-b ecdsa-sha2-nistp256 aG9zdA==
        fleet-peer-a ssh-ed25519 Y2FyZA==
        fleet-peer-c ssh-rsa cnNh
        """.write(to: peers.appendingPathComponent("known_hosts"), atomically: true, encoding: .utf8)
        #expect(HostKeyFingerprint.remote(id: "a", fleetHome: root) == "g2fNZv3R")
        #expect(HostKeyFingerprint.remote(id: "b", fleetHome: root) == "R0CuY0ew")
        #expect(HostKeyFingerprint.remote(id: "c", fleetHome: root) == nil)
        #expect(HostKeyFingerprint.remote(id: "d", fleetHome: root) == nil)
    }

    @Test func editingAnOldRegistrationChecksThenRestartsOnlyItsReader() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let suite = "peer-form-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let env = try FleetEnv.load(["FLEET_HOME":home.path, "FLEET_SCRIPTS_DIR":home.path, "FLEET_TMUX":"/bin/sh"])
        let preference = "remoteBoards:" + env.fleetHome.standardizedFileURL.path
        let old = #"[{"id":"desk","alias":"Desk","address":"old","key":"/test-key","port":9140,"peer_secretary":{"key":"sec","name":"Secretary"},"registered_at":"original"}]"#
        defaults.set(Data(old.utf8), forKey: preference)
        try """
        import sys, os
        from pathlib import Path
        root = Path(os.environ["FLEET_HOME"])
        assert sys.argv[1:] == ["check-address", "desk", "desk-new", "2222"]
        code = (root / "reply").read_text()
        print(code)
        sys.exit({"HOST_KEY_CHANGED": 3, "HOST_KEY_UNKNOWN": 4, "OK": 1}[code])
        """.write(to: home.appendingPathComponent("fleet-peer.py"), atomically: true, encoding: .utf8)
        let reader = try PeerScriptGate(home)
        try """
        import sys
        \(PeerScriptGate.wait)
        with (root / "starts").open("a") as stream:
            print(" ".join(sys.argv[1:]), file=stream)
        sys.stdin.read()
        """.write(to: home.appendingPathComponent("remote-board.py"), atomically: true, encoding: .utf8)
        let boards = RemoteBoards(env: env, bridge: WebBridge(env: env), defaults: defaults)
        defer { boards.stopAll() }
        let file = home.appendingPathComponent("starts")
        func starts(_ count: Int) async throws -> [String] {
            var lines: [String] = []
            try #require(try await AppTestWait.until {
                guard let text = try? String(contentsOf: file, encoding: .utf8) else { return false }
                lines = text.split(separator: "\n").map(String.init)
                return text.hasSuffix("\n") && lines.count >= count
            })
            return lines
        }
        boards.list()
        try await reader.release { #expect(!FileManager.default.fileExists(atPath: file.path)) }
        #expect(try await starts(1) == ["old /test-key 9140 --ssh-port 22"])
        let form = try #require(boards.makeForm("desk"))
        #expect(form.alias.stringValue == "Desk" && form.address.stringValue == "old")
        #expect(form.port.stringValue == "9140" && form.sshPort.stringValue == "22")
        form.alias.stringValue = "Updated"
        form.address.stringValue = "desk-new"
        form.sshPort.stringValue = "2222"
        form.port.stringValue = "9240"
        for code in ["HOST_KEY_CHANGED", "OK", "HOST_KEY_UNKNOWN"] {
            try code.write(to: home.appendingPathComponent("reply"), atomically: true, encoding: .utf8)
            await form.submit()
            if code != "HOST_KEY_UNKNOWN" { #expect(defaults.data(forKey: preference) == Data(old.utf8)) }
        }
        let logs = try await starts(2)
        #expect(logs == ["old /test-key 9140 --ssh-port 22", "desk-new /test-key 9240 --ssh-port 2222"])
        let stored = try #require(defaults.data(forKey: preference))
        for data in [stored, try Data(contentsOf: PeersMirror.url(fleetHome: home))] {
            let rows = try #require(try JSONSerialization.jsonObject(with: data) as? [[String: Any]])
            #expect(rows.count == 1 && rows[0]["id"] as? String == "desk")
            #expect(rows[0]["ssh_port"] as? Int == 2222 && rows[0]["port"] as? Int == 9240)
            #expect(rows[0]["address"] as? String == "desk-new" && rows[0]["alias"] as? String == "Updated")
            #expect(rows[0]["registered_at"] as? String == "original")
            #expect((rows[0]["peer_secretary"] as? [String:String])?["key"] == "sec")
        }
    }

    @Test func editSheetInBothLanguages() async throws {
        let lang = FormCopy.language
        defer { FormCopy.language = lang }
        for language in ["zh", "en"] {
            FormCopy.language = language
            let form = RemoteHostForm(boardPort: 9140, alias: "Desk", address: "masked", editing: true)
            let view = try #require(form.alert.window.contentView)
            for state in ["normal", "HOST_KEY_CHANGED", "UNREACHABLE"] {
                if state != "normal" {
                    form.check = { _ in PeerCommandResult(code: state, reason: "") }
                    await form.submit()
                }
                form.alert.layout()
                if language == "en" {
                    #expect(form.alert.messageText == "Edit remote host")
                    if state == "UNREACHABLE" { #expect(form.status.stringValue == "Can't reach this address right now. Save anyway?") }
                }
                if ProcessInfo.processInfo.environment["PEER_SEC_SHOTS"] != nil {
                    form.address.stringValue = "••••••"
                    OffscreenShot.write(OffscreenShot.render(view, dark: false), name: "edit-\(language)-\(state)")
                    form.address.stringValue = "masked"
                }
            }
        }
    }
}
