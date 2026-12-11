import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

/// The peer secretary card mounted in Settings → Connections & updates. Rendered off screen only.
@Suite(.serialized) @MainActor
struct SettingsPeerCardTests {
    /// Settings beside a fake fleet folder whose `host_send.py` answers two paired upstreams, one pending and one revoked.
    private func makePage(language: String) throws -> (settings: SettingsController, fleet: URL, scripts: URL, cleanup: () -> Void) {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("peer-card-" + UUID().uuidString)
        let settingsHome = root.appendingPathComponent("home"), fleet = root.appendingPathComponent("fleet")
        let scripts = root.appendingPathComponent("scripts")
        for folder in [settingsHome, fleet, scripts.appendingPathComponent("fleet-board")] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        try """
        import json
        print(json.dumps({"enabled": False, "recent": [],
          "pending": [{"alias": "新来的 Mac", "fingerprint": "SHA256:Pend1ng0000111122223333", "at": "1999-01-02T09:30:00+08:00"}],
          "paired": [{"alias": "旁边那台", "fingerprint": "SHA256:Ab12Cd34Ef56Gh78", "paired_at": "1999-01-02T08:00:00+08:00"},
                     {"alias": "名字特别特别长的一台电脑名字特别特别长的一台电脑", "fingerprint": "SHA256:Zz99Yy88Xx77", "paired_at": None}]}, ensure_ascii=False))
        """.write(to: scripts.appendingPathComponent("fleet-board/host_send.py"), atomically: true, encoding: .utf8)
        let domain = "peer-card-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        let settings = SettingsController(language: language, preferences: DisplayPreferences(defaults),
                                          settingsHome: settingsHome.path, motion: .fixed(reduceMotion: true))
        return (settings: settings, fleet: fleet, scripts: scripts, cleanup: {
            try? FileManager.default.removeItem(at: root)
            defaults.removePersistentDomain(forName: domain)
        })
    }

    /// Builds the card through the page path under the fixture computer name, so this Mac's name is never read.
    private func builtCard(_ settings: SettingsController) throws -> (view: PeerHostSettings.SectionView, controller: PeerHostSettings) {
        PeerSelfAlias.$computerName.withValue({ "Fixture Mac" }) { settings.syncPeerSecretarySection() }
        let view = try #require(settings.peerSecretaryHost.subviews.first as? PeerHostSettings.SectionView)
        let controller = try #require(view.controller)
        return (view: view, controller: controller)
    }

    /// The section gives host_send.py 15 seconds in the product; the test waits that long plus a margin.
    private func settled(_ controller: PeerHostSettings) async {
        let limit = Date().addingTimeInterval(20)
        while controller.status == nil && Date() < limit { try? await Task.sleep(for: .milliseconds(20)) }
    }

    /// Pushed updates are on in this build, so the card carries one automatic install choice per paired peer.
    @Test func connectionsPageCarriesThePeerSecretaryCardWithThePushChoicePerPairedPeer() async throws {
        for language in ["zh", "en"] {
            let page = try makePage(language: language)
            defer { page.cleanup() }
            let fleet = page.fleet, scripts = page.scripts
            let settings = page.settings
            let card = try #require(settings.sectionCard(id: "connections.peerSecretary"))
            #expect(card.titleLabel.stringValue == (language == "en" ? "Peer secretary" : "同事书记"))
            // Before the fleet folder is known the card only explains.
            settings.syncPeerSecretarySection()
            #expect(settings.peerSecretaryHost.subviews.first is NSTextField)
            settings.diagnosticHome = { fleet.path }
            settings.peerScriptsDir = { scripts }
            let (section, controller) = try builtCard(settings)
            await settled(controller)
            #expect(controller.status?.paired.count == 2)
            let text = controller.visibleText().joined(separator: "\n")
    // Uses PeerFeatures.pushUpdate for the available choices.
            // The paired list comes from the fake host_send.py above; whether the sentence shows does not
            // depend on this Mac.
            let pushChoice = language == "en" ? "Install pushed updates automatically" : "允许推送后自动安装"
            #expect(text.components(separatedBy: pushChoice).count - 1 == 2, "one push choice per paired peer")
            #expect(controller.pairedButtons.allSatisfy { $0.auto.superview != nil }, "each paired peer carries the choice")
            #expect(text.contains(language == "en" ? "Remote messages" : "远程来话"))
            #expect(!text.contains(language == "en" ? "Peer secretary" : "同事书记"), "the card title is not repeated inside")
            settings.syncPeerSecretarySection()
            #expect(settings.peerSecretaryHost.subviews.first === section, "unchanged folder and language keep the section")

            let window = settings.window
            #expect(!window.isVisible, "settings stay off screen")
            settings.selectCategory(.connections, animated: false)
            window.setContentSize(NSSize(width: 900, height: 1200))
            let content = try #require(window.contentView)
            for dark in [false, true] {
                OffscreenShot.write(OffscreenShot.render(content, dark: dark),
                                    name: "settings-connections-\(language)-\(dark ? "dark" : "light")")
            }
            controller.aliasField.stringValue = "Desk A"
            controller.saveAlias()
            #expect(PeerSelfAlias.read(home: fleet) == "Desk A")
            OffscreenShot.write(OffscreenShot.render(content, dark: false), name: "settings-connections-\(language)-saved")
            try FileManager.default.removeItem(at: PeerSelfAlias.file(home: fleet))
            if language == "zh" {
                // The rebuild reads the computer name again, so it sits inside the fixture name too.
                PeerSelfAlias.$computerName.withValue({ "Fixture Mac" }) {
                    settings.updateLanguage("en")
                }
                let rebuilt = try #require(settings.peerSecretaryHost.subviews.first as? PeerHostSettings.SectionView)
                #expect(rebuilt !== section, "a language change rebuilds the section")
            }
        }
    }

    /// Turned off, the page rebuilds the card without the automatic install choice; the upstream list stays.
    @Test func connectionsPageDropsThePushChoiceWhenPushedUpdatesAreOff() async throws {
        for language in ["zh", "en"] {
            let page = try makePage(language: language)
            defer { page.cleanup() }
            let fleet = page.fleet, scripts = page.scripts
            let settings = page.settings
            settings.diagnosticHome = { fleet.path }
            settings.peerScriptsDir = { scripts }
            let (section, onCard) = try builtCard(settings)
            await settled(onCard)
            #expect(onCard.status?.paired.count == 2)
            #expect(onCard.pairedButtons.allSatisfy { $0.auto.superview != nil }, "on: each paired peer carries the choice")
            settings.peerPushUpdates = false
            let (rebuilt, offCard) = try builtCard(settings)
            #expect(rebuilt !== section, "the page rebuilds the section for the turned-off switch")
            await settled(offCard)
            #expect(offCard.status?.paired.count == 2, "the upstream list stays")
            let pushChoice = language == "en" ? "Install pushed updates automatically" : "允许推送后自动安装"
            let offText = offCard.visibleText().joined(separator: "\n")
            #expect(offText.components(separatedBy: pushChoice).count - 1 == 0, "off: no choice on the page")
            let choicesGone = offCard.pairedButtons.count == 2 && offCard.pairedButtons.allSatisfy {
                $0.auto.superview == nil && $0.revoke.superview != nil
            }
            #expect(choicesGone, "off: no checkbox under any paired peer, revoking stays")
        }
    }

    /// The page shows the host key of the files it is given, and none of this Mac's when it is given none.
    @Test func connectionsPageShowsOnlyTheHostKeyFilesItIsGiven() throws {
        for language in ["zh", "en"] {
            let page = try makePage(language: language)
            defer { page.cleanup() }
            let fleet = page.fleet, scripts = page.scripts
            let fakeKey = scripts.appendingPathComponent("ssh_host_fixture_key.pub")
            try "ssh-ed25519 Zml4dHVyZSBob3N0IGtleQ== fixture\n".write(to: fakeKey, atomically: true, encoding: .utf8)
            let settings = page.settings
            settings.diagnosticHome = { fleet.path }
            settings.peerScriptsDir = { scripts }
            settings.peerHostKeyFiles = [fakeKey]
            let (section, shown) = try builtCard(settings)
            let expected = try #require(HostKeyFingerprint.fp8(files: [fakeKey]))
            let prefix = language == "en" ? "This Mac's host key: " : "本机主机指纹："
            #expect(shown.hostKeyLabel.stringValue == prefix + expected, "the page shows the given key file's fingerprint")
            settings.peerHostKeyFiles = []
            let (rebuilt, hidden) = try builtCard(settings)
            #expect(rebuilt !== section, "the page rebuilds the section for the changed key files")
            #expect(hidden.hostKeyLabel.isHidden, "no key file, no fingerprint line")
            let namesThisMac = hidden.visibleText().contains { $0.contains("本机主机指纹") || $0.contains("host key") }
            #expect(!namesThisMac, "nothing names this Mac's host key")
        }
    }

    /// The page's「来话设置」: Settings lands on Connections & updates with the peer secretary card in view.
    @Test func focusingThePeerSecretaryShowsItsCardOnConnections() throws {
        _ = NSApplication.shared
        let domain = "peer-card-focus-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let settings = SettingsController(language: "zh", preferences: DisplayPreferences(defaults),
                                          settingsHome: FileManager.default.temporaryDirectory.path, motion: .fixed(reduceMotion: true))
        settings.window.setContentSize(NSSize(width: 900, height: 420))
        #expect(settings.selectedCategory == .general)
        settings.focusPeerSecretary()
        #expect(settings.selectedCategory == .connections)
        let card = try #require(settings.sectionCard(id: "connections.peerSecretary"))
        let clip = try #require(card.enclosingScrollView?.contentView)
        let shown = card.convert(card.bounds, to: clip).intersection(clip.bounds)
        #expect(!card.isHiddenOrHasHiddenAncestor && shown.height > 0, "the card is scrolled into view")
        #expect(!settings.window.isVisible, "settings stay off screen")
    }
}
