import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite @MainActor
struct PeerHostSettingsTests {
    private static let unsetAliasEnglish = "No name set. Others will see “同事” (“colleague”)."
    static let first = "SHA256:Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56Qr78St90Uv1"
    static let second = "SHA256:Zz99Yy88Xx77Ww66Vv55Uu44Tt33Ss22Rr11Qq00Pp9"
    static let blocked = "SHA256:Bl0cked0000111122223333444455556666777788"
    static let longName = "名字特别特别长的一台电脑名字特别特别长的一台电脑名字特别特别长"

    @MainActor final class Fake {
        var commands: [HostSendCommand] = []
        var status = HostSendStatus(enabled: false, paired: [
            .init(alias: "旁边那台", fingerprint: PeerHostSettingsTests.first, at: "1999-01-02T08:00:00.5+08:00"),
            .init(alias: PeerHostSettingsTests.longName, fingerprint: PeerHostSettingsTests.second, at: nil),
        ], revoked: [
            .init(alias: "以前那台", fingerprint: PeerHostSettingsTests.blocked, at: "1999-01-02T09:30:00Z"),
        ], authorizedKeys: "ok")
        var fail = false
        var asked: [String] = []
        var answer = true

        func with(enabled: Bool? = nil, paired: [HostSendStatus.Peer]? = nil, revoked: [HostSendStatus.Peer]? = nil) -> HostSendStatus {
            HostSendStatus(enabled: enabled ?? status.enabled, paired: paired ?? status.paired, revoked: revoked ?? status.revoked,
                           authorizedKeys: status.authorizedKeys)
        }
    }

    /// A throwaway host key pair made by ssh-keygen; no key text is kept in the source.
    static func hostKeys(_ types: [String]) throws -> (folder: URL, files: [URL]) {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("hostkey-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        var files: [URL] = []
        for type in types {
            let key = folder.appendingPathComponent("ssh_host_\(type)_key")
            try sshKeygen(["-q", "-t", type, "-N", "", "-C", "fixture", "-f", key.path])
            files.append(key.appendingPathExtension("pub"))
        }
        return (folder, files)
    }

    @discardableResult
    static func sshKeygen(_ arguments: [String]) throws -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ssh-keygen")
        process.arguments = arguments
        let out = Pipe()
        process.standardOutput = out
        process.standardError = FileHandle.nullDevice
        try process.run()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        #expect(process.terminationStatus == 0)
        return String(decoding: data, as: UTF8.self)
    }

    /// What `ssh-keygen -lf <pub>` prints, shortened for display: after `SHA256:`, first 8 characters.
    static func keygenFp8(_ pub: URL) throws -> String {
        let line = try sshKeygen(["-lf", pub.path])
        let digest = try #require(line.split(separator: " ").first { $0.hasPrefix("SHA256:") })
        return String(digest.dropFirst(7).prefix(8))
    }

    private func make(_ fake: Fake, language: String = "zh", pushUpdates: Bool = true, hostKeyFiles: [URL] = [],
                      home: URL? = nil, computerName: String? = "Test Mac") -> (PeerHostSettings, PeerAutoInstall, () -> Void) {
        let suite = "starfix-peer-host-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        let auto = PeerAutoInstall(home: URL(fileURLWithPath: "/tmp/fleet-test-home"), defaults: defaults)
        let ownHome = home == nil ? FileManager.default.temporaryDirectory.appendingPathComponent("peer-host-" + UUID().uuidString) : nil
        let settings = PeerHostSettings(language: language, autoInstall: auto, fleetHome: home ?? ownHome,
                                        computerName: { computerName }, pushUpdates: pushUpdates,
                                        hostKeyFiles: hostKeyFiles) { command in
            fake.commands.append(command)
            if fake.fail { return nil }
            switch command {
            case .enable: fake.status = fake.with(enabled: true)
            case .disable: fake.status = fake.with(enabled: false)
            case .revoke(let fp):
                let row = fake.status.paired.first { $0.fingerprint == fp }
                fake.status = fake.with(paired: fake.status.paired.filter { $0.fingerprint != fp },
                                        revoked: fake.status.revoked + [.init(alias: row?.alias ?? "", fingerprint: fp, at: "1999-01-02T10:00:00Z")])
            case .unblock(let fp):
                fake.status = fake.with(revoked: fake.status.revoked.filter { $0.fingerprint != fp })
            case .status: break
            }
            return fake.status
        }
        settings.confirm = { message, _ in fake.asked.append(message); return fake.answer }
        settings.view.frame = NSRect(x: 0, y: 0, width: 520, height: 400)
        settings.view.widthAnchor.constraint(equalToConstant: 520).isActive = true
        return (settings, auto, {
            defaults.removePersistentDomain(forName: suite)
            if let ownHome { try? FileManager.default.removeItem(at: ownHome) }
        })
    }

    private func click(_ button: NSButton) { _ = button.target?.perform(button.action, with: button) }

    private func settle(_ fake: Fake, count: Int) async throws {
        let limit = Date().addingTimeInterval(5)
        while fake.commands.count < count && Date() < limit { try await Task.sleep(for: .milliseconds(10)) }
        try await Task.sleep(for: .milliseconds(20))
    }

    @Test func listsUpstreamsAndRevokedWithShortFingerprintsOnly() async {
        let fake = Fake()
        let (settings, _, cleanup) = make(fake)
        defer { cleanup() }
        await settings.run(.status)
        let text = settings.visibleText().joined(separator: "\n")
        #expect(text.contains("已撤销") && text.contains("以前那台") && text.contains("指纹 Bl0cked0"))
        #expect(text.contains("旁边那台") && text.contains("指纹 Ab12Cd34") && text.contains("配对时间不详"))
        #expect(!text.contains(Self.first) && !text.contains("Ab12Cd34E"), "only 8 characters of a fingerprint are shown")
        #expect(settings.toggle.state == .off && settings.pairedButtons.allSatisfy { $0.auto.state == .off })
        #expect(HostSendStatus.fp8("SHA256:abcdefghijk") == "abcdefgh" && HostSendStatus.fp8("abc") == "abc")
    }

    @Test func withPushedUpdatesOffTheAutoInstallChoiceIsNotShown() async {
        let fake = Fake()
        let (settings, _, cleanup) = make(fake, pushUpdates: false)
        defer { cleanup() }
        await settings.run(.status)
        let text = settings.visibleText().joined(separator: "\n")
        #expect(!text.contains("允许推送后自动安装") && !text.contains("推送"), "nothing mentions pushed updates")
        #expect(settings.pairedButtons.allSatisfy { $0.auto.superview == nil && $0.revoke.superview != nil })
        #expect(text.contains("撤销") && text.contains("旁边那台"), "the rest of the upstream list stays")
    }

    @Test func turningOnNeedsTheConfirmSentenceAndOffNeedsNone() async {
        let fake = Fake()
        let (settings, _, cleanup) = make(fake)
        defer { cleanup() }
        await settings.run(.status)
        settings.toggle.state = .on
        _ = settings.toggle.target?.perform(settings.toggle.action, with: settings.toggle)
        #expect(!settings.confirmBox.isHidden && fake.commands == [.status], "nothing is written before the sentence is confirmed")
        _ = settings.cancelButton.target?.perform(settings.cancelButton.action, with: settings.cancelButton)
        #expect(settings.confirmBox.isHidden && settings.toggle.state == .off && fake.commands == [.status])
        await settings.run(.enable)
        #expect(fake.commands.last == .enable && settings.toggle.state == .on)
        #expect(HostSendCommand.enable.arguments == ["enable", "--confirm", HostSendCommand.confirmSentence])
        await settings.run(.disable)
        #expect(settings.toggle.state == .off)
    }

    @Test func revokeUnblockUseFullFingerprintsAndAutoInstallIsKeptBySide() async throws {
        let fake = Fake()
        let (settings, auto, cleanup) = make(fake)
        defer { cleanup() }
        await settings.run(.status)
        let row = try #require(settings.pairedButtons.first)
        row.auto.state = .on
        _ = row.auto.target?.perform(row.auto.action, with: row.auto)
        #expect(auto.allows(Self.first) && !auto.allows(Self.second))
        await settings.run(.unblock(Self.blocked))
        #expect(settings.revokedButtons.isEmpty && settings.pairedButtons.count == 2)
        #expect(HostSendCommand.unblock(Self.blocked).arguments == ["unblock", "--fingerprint", Self.blocked])
        #expect(HostSendCommand.revoke(Self.first).arguments == ["revoke", "--fingerprint", Self.first])
        await settings.run(.revoke(Self.first))
        #expect(!auto.allows(Self.first), "revoking also forgets the automatic install choice")
        #expect(settings.pairedButtons.map(\.fingerprint) == [Self.second])
        #expect(settings.revokedButtons.map(\.fingerprint) == [Self.first])
        fake.fail = true
        await settings.run(.status)
        #expect(!settings.errorLabel.isHidden && settings.errorLabel.stringValue == "读不到远程来话设置，稍后再试。")
    }

    @Test func bundledScriptGetsHomeAndExactArguments() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("hostsend-" + UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let scripts = root.appendingPathComponent("scripts/fleet-board")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        try """
        import json, os, sys
        open(os.path.join(os.environ["FLEET_HOME"], "argv.json"), "w").write(json.dumps(sys.argv[1:], ensure_ascii=False))
        print(json.dumps({"enabled": True, "pending": [], "paired": [{"alias": "a", "fingerprint": "SHA256:xyz12345678", "paired_at": None}], "recent": []}))
        """.write(to: scripts.appendingPathComponent("host_send.py"), atomically: true, encoding: .utf8)
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.appendingPathComponent("scripts").path, "FLEET_TMUX": "/bin/sh"])
        let view = try #require(PeerHostSettings.section(env: env, language: "en") as? PeerHostSettings.SectionView)
        let settings = try #require(view.controller)
        let limit = Date().addingTimeInterval(10)
        while settings.status == nil && Date() < limit { try await Task.sleep(for: .milliseconds(20)) }
        #expect(settings.status?.enabled == true && settings.toggle.state == .on)
        await settings.run(.enable)
        let argv = try JSONSerialization.jsonObject(with: Data(contentsOf: root.appendingPathComponent("argv.json"))) as? [String]
        #expect(argv == ["enable", "--confirm", HostSendCommand.confirmSentence, "--home", env.fleetHome.path])
        #expect(settings.visibleText().joined(separator: "\n").contains("Fingerprint xyz12345 · Pairing time not recorded"))
    }

    @Test func sectionRendersInBothLanguagesAndThemes() async throws {
        let keys = try Self.hostKeys(["ed25519"])
        defer { try? FileManager.default.removeItem(at: keys.folder) }
        for language in ["zh", "en"] {
            let fake = Fake()
            // Every new line shows at once: the yellow warning, this Mac's host key, a greyed upstream and the revoked list.
            fake.status = HostSendStatus(enabled: false, paired: [fake.status.paired[0], .init(alias: Self.longName, fingerprint: Self.second,
                                         at: nil, authorized: false)], revoked: fake.status.revoked, authorizedKeys: "missing")
            // Rendered as this build ships it.
            let (settings, auto, cleanup) = make(fake, language: language, pushUpdates: PeerFeatures.pushUpdate, hostKeyFiles: keys.files)
            defer { cleanup() }
            auto.set(Self.first, allowed: true)
            await settings.run(.status)
            let text = settings.visibleText().joined(separator: "\n")
            if language == "en" {
                let copy = text.replacingOccurrences(of: "以前那台", with: "").replacingOccurrences(of: "旁边那台", with: "")
                    .replacingOccurrences(of: Self.longName, with: "")
                    .replacingOccurrences(of: Self.unsetAliasEnglish, with: "")
                #expect(!copy.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) }, "English copy only")
            }
            settings.view.layoutSubtreeIfNeeded()
            settings.view.frame.size = NSSize(width: 520, height: settings.view.fittingSize.height)
            Self.shot(settings.view, name: "peer-settings-\(language)")
            settings.toggle.state = .on
            _ = settings.toggle.target?.perform(settings.toggle.action, with: settings.toggle)
            settings.view.layoutSubtreeIfNeeded()
            settings.view.frame.size = NSSize(width: 520, height: settings.view.fittingSize.height)
            Self.shot(settings.view, name: "peer-settings-confirm-\(language)")
        }
    }

    // MARK: U5 and U6 (peer chat, first block)

    @Test func noPendingListAndNoApproveOrDecline() async throws {
        let status = try #require(HostSendStatus.parse(Data("""
        {"enabled": true, "authorized_keys": "ok", "recent": [],
         "pending": [{"alias": "新来的 Mac", "fingerprint": "SHA256:Pend1ng0000111122223333", "at": "1999-01-02T09:30:00+08:00"}],
         "paired": [{"alias": "旁边那台", "fingerprint": "SHA256:Ab12Cd34Ef56Gh78", "paired_at": null,
                     "peer_id": "up-0011223344556677", "authorized": true, "source": "authorized_keys"}],
         "revoked": [{"alias": "", "fingerprint": "SHA256:Bl0cked000011112222", "revoked_at": "1999-01-02T09:00:00Z"}]}
        """.utf8)))
        #expect(status.paired.map(\.fingerprint) == ["SHA256:Ab12Cd34Ef56Gh78"] && status.revoked.map(\.alias) == [""])
        for language in ["zh", "en"] {
            let fake = Fake()
            fake.status = status
            let (settings, _, cleanup) = make(fake, language: language)
            defer { cleanup() }
            await settings.run(.status)
            let text = settings.visibleText().joined(separator: "\n")
            for gone in ["待批", "同意", "拒绝", "申请于", "新来的 Mac", "Pend1ng0", "Waiting for approval", "Approve", "Decline", "Requested"] {
                #expect(!text.contains(gone), "\(gone) is not shown")
            }
            #expect(text.contains(language == "en"
                ? "Once they add this Mac's public key to authorized_keys and you turn on Remote messages, their first message pairs automatically."
                : "对方把本机公钥加进 authorized_keys、你打开远程来话以后，对方第一次发话就自动配上。"))
            #expect(text.contains(language == "en" ? "Unknown" : "未知"), "a revoked row without a name says unknown")
            #expect(settings.pairedButtons.count == 1 && settings.revokedButtons.count == 1)
        }
    }

    @Test func revokeAsksTheU6SentenceAndMovesTheRowToRevoked() async throws {
        for language in ["zh", "en"] {
            let fake = Fake()
            let (settings, auto, cleanup) = make(fake, language: language)
            defer { cleanup() }
            await settings.run(.status)
            auto.set(Self.first, allowed: true)
            let row = try #require(settings.pairedButtons.first { $0.fingerprint == Self.first })
            fake.answer = false
            click(row.revoke)
            try await Task.sleep(for: .milliseconds(50))
            let sentence = language == "en"
                ? "After revoking, they can't send to you. To restore, unblock them under 'Revoked' below."
                : "撤销后对方发不进来。要恢复，得在下面『已撤销』里手动解除。"
            #expect(fake.asked == [sentence] && fake.commands == [.status], "cancelling the question runs nothing")
            #expect(auto.allows(Self.first))
            fake.answer = true
            click(row.revoke)
            try await settle(fake, count: 2)
            #expect(fake.asked == [sentence, sentence] && fake.commands == [.status, .revoke(Self.first)])
            #expect(settings.pairedButtons.map(\.fingerprint) == [Self.second])
            #expect(settings.revokedButtons.map(\.fingerprint) == [Self.blocked, Self.first])
            #expect(!auto.allows(Self.first), "revoking still clears the automatic install choice")
            let text = settings.visibleText().joined(separator: "\n")
            let revoked = try #require(text.range(of: language == "en" ? "Revoked" : "已撤销"))
            #expect(text[revoked.upperBound...].contains("旁边那台") && text.contains(language == "en" ? "Fingerprint Ab12Cd34" : "指纹 Ab12Cd34"))
        }
    }

    @Test func unblockAsksTheU6SentenceThenCallsUnblockWithTheFullFingerprint() async throws {
        for language in ["zh", "en"] {
            let fake = Fake()
            let (settings, _, cleanup) = make(fake, language: language)
            defer { cleanup() }
            await settings.run(.status)
            let row = try #require(settings.revokedButtons.first)
            #expect(row.unblock.title == (language == "en" ? "Unblock" : "解除") && row.unblock.superview != nil)
            let sentence = language == "en"
                ? "After unblocking, they'll pair again automatically the next time they send."
                : "解除后，对方下次发话时会自动重新配上。"
            fake.answer = false
            click(row.unblock)
            try await Task.sleep(for: .milliseconds(50))
            #expect(fake.asked == [sentence] && fake.commands == [.status])
            fake.answer = true
            click(row.unblock)
            try await settle(fake, count: 2)
            #expect(fake.commands == [.status, .unblock(Self.blocked)])
            #expect(settings.revokedButtons.isEmpty)
            let text = settings.visibleText().joined(separator: "\n")
            #expect(!text.contains(language == "en" ? "Revoked" : "已撤销") && !text.contains("以前那台"), "an empty revoked list is not shown")
        }
    }

    @Test func anUpstreamMissingFromAuthorizedKeysGetsAGreyNote() async throws {
        for language in ["zh", "en"] {
            let fake = Fake()
            fake.status = HostSendStatus(enabled: true, paired: [fake.status.paired[0], .init(alias: "钥匙删了的那台", fingerprint: Self.second,
                                         at: nil, authorized: false)], authorizedKeys: "ok")
            let (settings, _, cleanup) = make(fake, language: language)
            defer { cleanup() }
            await settings.run(.status)
            let note = language == "en" ? "Their key is no longer in authorized_keys" : "对方钥匙已不在 authorized_keys 里，发不进来"
            let fields = Self.fields(in: settings.view).filter { $0.stringValue == note }
            #expect(fields.count == 1, "only the upstream whose key is gone carries the note")
            #expect(fields.first?.textColor == .secondaryLabelColor)
            let field = try #require(fields.first)
            let row = try #require(field.superview as? NSStackView)
            #expect(row.arrangedSubviews.compactMap { ($0 as? NSTextField)?.stringValue }.first == "钥匙删了的那台")
            #expect(settings.pairedButtons.allSatisfy { $0.revoke.superview != nil }, "a greyed upstream can still be revoked")
        }
    }

    @Test func authorizedKeysProblemsShowOneOfThreeYellowLines() async throws {
        let lines: [String: (String, String)] = [
            "missing": ("本机还没有 ~/.ssh/authorized_keys", "This Mac has no ~/.ssh/authorized_keys yet"),
            "unsafe": ("~/.ssh/authorized_keys 权限不安全，已不认", "~/.ssh/authorized_keys has unsafe permissions and is ignored"),
            "unreadable": ("读不了 ~/.ssh/authorized_keys", "Can't read ~/.ssh/authorized_keys"),
        ]
        for language in ["zh", "en"] {
            for state in ["missing", "unsafe", "unreadable", "ok", nil] as [String?] {
                let fake = Fake()
                fake.status = HostSendStatus(enabled: true, paired: [], authorizedKeys: state)
                let (settings, _, cleanup) = make(fake, language: language)
                defer { cleanup() }
                await settings.run(.status)
                if let state, let line = lines[state] {
                    #expect(!settings.keysWarning.isHidden && settings.keysWarning.stringValue == (language == "en" ? line.1 : line.0))
                    let light = settings.keysWarning.textColor?.usingColorSpace(.sRGB)
                    #expect(light.map { $0.redComponent > 0.5 && $0.greenComponent > 0.4 && $0.blueComponent < 0.1 } == true, "yellow")
                } else {
                    #expect(settings.keysWarning.isHidden, "no warning for \(state ?? "nil")")
                }
                let index = try #require(settings.view.arrangedSubviews.firstIndex(of: settings.keysWarning))
                #expect(index == 2, "the warning sits right under the switch")
            }
        }
    }

    @Test func thisMacsHostKeyMatchesSshKeygen() async throws {
        let keys = try Self.hostKeys(["ed25519", "ecdsa"])
        defer { try? FileManager.default.removeItem(at: keys.folder) }
        let ed25519 = try Self.keygenFp8(keys.files[0]), ecdsa = try Self.keygenFp8(keys.files[1])
        #expect(ed25519.count == 8 && ecdsa.count == 8 && ed25519 != ecdsa)
        #expect(HostKeyFingerprint.fp8(files: keys.files) == ed25519, "ed25519 comes first")
        let missing = keys.folder.appendingPathComponent("ssh_host_ed25519_key.absent.pub")
        #expect(HostKeyFingerprint.fp8(files: [missing, keys.files[1]]) == ecdsa, "ecdsa only when there is no ed25519")
        #expect(HostKeyFingerprint.fp8(files: [missing]) == nil)
        #expect(HostKeyFingerprint.systemFiles.map(\.path) == ["/etc/ssh/ssh_host_ed25519_key.pub", "/etc/ssh/ssh_host_ecdsa_key.pub"])
        for language in ["zh", "en"] {
            let (shown, _, cleanup) = make(Fake(), language: language, hostKeyFiles: keys.files)
            defer { cleanup() }
            #expect(!shown.hostKeyLabel.isHidden)
            #expect(shown.hostKeyLabel.stringValue == (language == "en" ? "This Mac's host key: " : "本机主机指纹：") + ed25519)
            #expect(shown.view.arrangedSubviews.firstIndex(of: shown.hostKeyLabel) == 3, "under the switch")
            let (hidden, _, cleanupHidden) = make(Fake(), language: language, hostKeyFiles: [missing])
            defer { cleanupHidden() }
            #expect(hidden.hostKeyLabel.isHidden && !hidden.visibleText().contains { $0.contains("本机主机指纹") || $0.contains("host key") })
        }
    }

    @Test func englishContractWordingComesFromFormEnglish() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../Sources/FleetApp/Resources/FormEnglish.strings").standardizedFileURL
        let table = try #require(NSDictionary(contentsOf: file) as? [String: String])
        for (key, chinese) in PeerHostCopy.contractWording {
            #expect(PeerHostCopy.text(key, "zh") == chinese)
            let english = PeerHostCopy.text(key, "en")
            #expect(table[chinese] != nil && english == table[chinese], "\(key)")
            if key == "selfAliasUnset" {
                #expect(english == Self.unsetAliasEnglish)
            } else {
                #expect(english != chinese && !english.unicodeScalars.contains { (0x4E00...0x9FFF).contains($0.value) }, "\(key)")
            }
        }
    }

    // MARK: 本机对外称呼 (addendum 2)

    @Test func selfAliasUsesComputerNameOnlyAsPlaceholderAndWritesOnlyOnSave() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("self-alias-" + UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: home) }
        let file = home.appendingPathComponent("peers/self.json")
        for language in ["zh", "en"] {
            let (settings, _, cleanup) = make(Fake(), language: language, home: home)
            defer { cleanup() }
            let text = settings.visibleText()
            #expect(text.contains(language == "en" ? "Name shown to others" : "本机对外称呼"))
            #expect(text.contains(language == "en" ? "This is the name others see as the sender" : "对方看到的发信人就是这个名字"))
            #expect(settings.aliasField.stringValue.isEmpty)
            #expect(settings.aliasField.placeholderString == "Test Mac")
            let warning = language == "en" ? Self.unsetAliasEnglish : "还没设，对方看到的是「同事」"
            let label = Self.fields(in: settings.view).first { $0.stringValue == warning && !$0.isHiddenOrHasHiddenAncestor }
            #expect(label?.textColor == settings.keysWarning.textColor, "the visible fallback warning is yellow")
            #expect(!FileManager.default.fileExists(atPath: file.path), "nothing is written before Save")
        }
        let (settings, _, cleanup) = make(Fake(), home: home)
        defer { cleanup() }
        settings.aliasField.stringValue = "  楼下那台  "
        click(settings.aliasSave)
        #expect(settings.aliasStatus.stringValue == "已保存。" && settings.aliasStatus.textColor == .secondaryLabelColor)
        #expect(settings.aliasField.stringValue == "楼下那台")
        let saved = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: String])
        #expect(saved == ["alias": "楼下那台"])
        let fileMode = try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int
        let folderMode = try FileManager.default.attributesOfItem(atPath: file.deletingLastPathComponent().path)[.posixPermissions] as? Int
        #expect(fileMode == 0o600 && folderMode == 0o700)
        #expect(try FileManager.default.contentsOfDirectory(atPath: file.deletingLastPathComponent().path) == ["self.json"],
                "no temporary file is left behind")
        let (reopened, _, cleanupReopened) = make(Fake(), home: home, computerName: "Other")
        defer { cleanupReopened() }
        #expect(reopened.aliasField.stringValue == "楼下那台", "the saved name wins over the computer name")
        settings.aliasField.stringValue = "第二个名字"
        _ = settings.aliasField.target?.perform(settings.aliasField.action, with: settings.aliasField)
        #expect(PeerSelfAlias.read(home: home) == "第二个名字", "Return in the field saves too")
    }

    @Test(arguments: ["zh", "en"])
    func selfAliasWarningClearsOnlyAfterSaving(language: String) {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("alias-save-" + UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: home) }
        let (settings, _, cleanup) = make(Fake(), language: language, home: home)
        defer { cleanup() }
        let warning = language == "en" ? Self.unsetAliasEnglish : "还没设，对方看到的是「同事」"
        click(settings.aliasSave)
        #expect(settings.visibleText().contains(warning), "an empty save leaves the fallback warning visible")
        settings.aliasField.stringValue = "Desk A"
        click(settings.aliasSave)
        #expect(PeerSelfAlias.read(home: home) == "Desk A")
        #expect(!settings.visibleText().contains(warning))
        let (reopened, _, cleanupReopened) = make(Fake(), language: language, home: home)
        defer { cleanupReopened() }
        #expect(reopened.aliasField.stringValue == "Desk A" && !reopened.visibleText().contains(warning))
    }

    @Test func noComputerNameLeavesTheFieldEmptyAndRequired() {
        for language in ["zh", "en"] {
            let (settings, _, cleanup) = make(Fake(), language: language, computerName: nil)
            defer { cleanup() }
            #expect(settings.aliasField.stringValue.isEmpty && settings.aliasField.placeholderString == (language == "en" ? "Required" : "必填"))
            click(settings.aliasSave)
            #expect(settings.aliasStatus.stringValue == (language == "en" ? "The name can't be empty." : "称呼不能为空。"))
        }
    }

    @Test func badNamesShowRedAndAreNotSaved() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("self-alias-" + UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: home) }
        let (settings, _, cleanup) = make(Fake(), home: home)
        defer { cleanup() }
        settings.aliasField.stringValue = "原来的名字"
        click(settings.aliasSave)
        let cases: [(String, String)] = [
            ("   ", "称呼不能为空。"),
            (String(repeating: "一", count: 41), "称呼最多 40 个字。"),
            ("a\u{07}b", "称呼里不能有控制字符。"),
            ("a\u{85}b", "称呼里不能有控制字符。"),
            ("a\u{7F}b", "称呼里不能有控制字符。"),
            ("【楼下】", "称呼里不能有「【」「】」。"),
            ("楼】下", "称呼里不能有「【」「】」。"),
        ]
        for (name, message) in cases {
            settings.aliasField.stringValue = name
            click(settings.aliasSave)
            #expect(settings.aliasStatus.stringValue == message && settings.aliasStatus.textColor == .systemRed && !settings.aliasStatus.isHidden)
            #expect(PeerSelfAlias.read(home: home) == "原来的名字", "a bad name leaves the saved one alone")
        }
        settings.aliasField.stringValue = String(repeating: "一", count: 40)
        click(settings.aliasSave)
        #expect(PeerSelfAlias.read(home: home) == String(repeating: "一", count: 40), "40 characters are fine")
    }

    /// Paints the window colour under the section itself: `OffscreenShot.save` leaves dark pictures on white.
    private final class Backdrop: NSView {
        override func draw(_ dirtyRect: NSRect) {
            NSColor.windowBackgroundColor.setFill()
            dirtyRect.fill()
        }
    }

    private static func shot(_ view: NSView, name: String) {
        for dark in [false, true] {
            let backdrop = Backdrop(frame: view.bounds)
            backdrop.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            backdrop.addSubview(view)
            defer { view.removeFromSuperview() }
            backdrop.layoutSubtreeIfNeeded()
            guard let rep = backdrop.bitmapImageRepForCachingDisplay(in: backdrop.bounds) else { continue }
            backdrop.cacheDisplay(in: backdrop.bounds, to: rep)
            OffscreenShot.write(rep.representation(using: .png, properties: [:]), name: "\(name)-\(dark ? "dark" : "light")")
        }
    }

    private static func fields(in view: NSView) -> [NSTextField] {
        ((view as? NSTextField).map { [$0] } ?? []) + view.subviews.flatMap { fields(in: $0) }
    }
}
