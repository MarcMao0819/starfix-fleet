import AppKit
import CryptoKit
import Foundation
import FleetCore

/// What the bundled `host_send.py` reports about remote messages on this Mac.
/// Pairing is automatic, so the script no longer reports pending requests and none are read.
struct HostSendStatus: Equatable {
    struct Peer: Equatable {
        let alias: String
        let fingerprint: String
        /// Pairing time for paired rows, revocation time for revoked rows; nil when not recorded.
        let at: String?
        /// False when a paired upstream's key is no longer in authorized_keys.
        var authorized = true
    }

    let enabled: Bool
    let paired: [Peer]
    let revoked: [Peer]
    /// `ok`, `missing`, `unsafe` or `unreadable`; nil when the script does not say.
    let authorizedKeys: String?

    init(enabled: Bool, paired: [Peer], revoked: [Peer] = [], authorizedKeys: String? = nil) {
        self.enabled = enabled
        self.paired = paired
        self.revoked = revoked
        self.authorizedKeys = authorizedKeys
    }

    static func parse(_ data: Data) -> HostSendStatus? {
        let text = String(decoding: data, as: UTF8.self)
        let candidates = [text] + text.split(whereSeparator: \.isNewline).reversed().map(String.init)
        for candidate in candidates {
            guard let value = try? JSONSerialization.jsonObject(with: Data(candidate.utf8)) as? [String: Any],
                  let enabled = value["enabled"] as? Bool else { continue }
            func rows(_ key: String, time: String) -> [Peer] {
                ((value[key] as? [[String: Any]]) ?? []).compactMap { row in
                    guard let fingerprint = row["fingerprint"] as? String, !fingerprint.isEmpty else { return nil }
                    return Peer(alias: (row["alias"] as? String) ?? "", fingerprint: fingerprint, at: row[time] as? String,
                                authorized: (row["authorized"] as? Bool) ?? true)
                }
            }
            return HostSendStatus(enabled: enabled, paired: rows("paired", time: "paired_at"), revoked: rows("revoked", time: "revoked_at"),
                                  authorizedKeys: value["authorized_keys"] as? String)
        }
        return nil
    }

    /// The first 8 characters of the digest after `SHA256:`. The full fingerprint is never shown.
    static func fp8(_ fingerprint: String) -> String {
        let digest = fingerprint.hasPrefix("SHA256:") ? String(fingerprint.dropFirst(7)) : fingerprint
        return String(digest.prefix(8))
    }
}

/// This Mac's SSH host key, shown as a short fingerprint: the ed25519 public key (else ecdsa),
/// SHA256 of the key blob written as `ssh-keygen -l` prints it, `SHA256:` dropped, first 8 characters.
enum HostKeyFingerprint {
    static let systemFiles = ["/etc/ssh/ssh_host_ed25519_key.pub", "/etc/ssh/ssh_host_ecdsa_key.pub"].map { URL(fileURLWithPath: $0) }

    /// Nil when none of the files holds a readable key; the line is then not shown.
    static func fp8(files: [URL] = systemFiles) -> String? {
        for file in files {
            guard let text = try? String(contentsOf: file, encoding: .utf8) else { continue }
            let fields = text.split(whereSeparator: \.isWhitespace)
            if fields.count >= 2, let value = digest8(fields[1]) { return value }
        }
        return nil
    }

    private static func digest8(_ encoded: Substring) -> String? {
        guard let blob = Data(base64Encoded: String(encoded)), !blob.isEmpty else { return nil }
        return String(Data(SHA256.hash(data: blob)).base64EncodedString().prefix(8))
    }

    static func remote(id: String, fleetHome: URL) -> String? {
        let file = fleetHome.appendingPathComponent("peers/known_hosts")
        guard let text = try? String(contentsOf: file, encoding: .utf8) else { return nil }
        let alias = "fleet-peer-" + id
        let keys = text.split(whereSeparator: \.isNewline).compactMap { line -> (Substring, Substring)? in
            let fields = line.split(whereSeparator: \.isWhitespace)
            guard fields.count >= 3, fields[0].split(separator: ",").contains(Substring(alias)) else { return nil }
            return (fields[1], fields[2])
        }.sorted(by: <)
        for prefix in ["ssh-ed25519", "ecdsa-"] {
            for (kind, blob) in keys where kind.hasPrefix(prefix) {
                if let value = digest8(blob) { return value }
            }
        }
        return nil
    }

}

/// The commands of `scripts/fleet-board/host_send.py` used by this section.
enum HostSendCommand: Equatable {
    case status, enable, disable
    case revoke(String)
    case unblock(String)

    /// Must match the script's CONFIRM sentence exactly; turning messages on passes it through unchanged.
    static let confirmSentence = "打开以后，配对过的那台 Mac 上的 Fleet 能往这台电脑的舰队里发话，等于能让它们干活。确定打开吗？"

    var arguments: [String] {
        switch self {
        case .status: return ["status"]
        case .enable: return ["enable", "--confirm", Self.confirmSentence]
        case .disable: return ["disable"]
        case .revoke(let fingerprint): return ["revoke", "--fingerprint", fingerprint]
        case .unblock(let fingerprint): return ["unblock", "--fingerprint", fingerprint]
        }
    }
}

enum PeerHostCopy {
    /// Wording fixed by the peer chat contract (U5, U6). The English is kept in FormEnglish.strings with the other native form copy.
    static let contractWording: [String: String] = [
        "explain": "对方把本机公钥加进 authorized_keys、你打开远程来话以后，对方第一次发话就自动配上。",
        "notAuthorized": "对方钥匙已不在 authorized_keys 里，发不进来",
        "keys.missing": "本机还没有 ~/.ssh/authorized_keys",
        "keys.unsafe": "~/.ssh/authorized_keys 权限不安全，已不认",
        "keys.unreadable": "读不了 ~/.ssh/authorized_keys",
        "hostKey": "本机主机指纹：%@",
        "revokeConfirm": "撤销后对方发不进来。要恢复，得在下面『已撤销』里手动解除。",
        "unblockConfirm": "解除后，对方下次发话时会自动重新配上。",
        "revoked": "已撤销",
        "unblock": "解除",
        "unknown": "未知",
        "revokedAt": "撤销于 %@",
        "selfAlias": "本机对外称呼",
        "selfAliasUnset": "还没设，对方看到的是「同事」",
        "selfAliasHint": "对方看到的发信人就是这个名字",
    ]

    static func text(_ key: String, _ language: String) -> String {
        if let chinese = contractWording[key] {
            return language == "en" ? Bundle.module.localizedString(forKey: chinese, value: chinese, table: "FormEnglish") : chinese
        }
        let pair: (String, String)
        switch key {
        case "title": pair = ("同事书记", "Peer secretary")
        case "switch": pair = ("远程来话", "Remote messages")
        case "hint": pair = ("默认关。打开后，配对过的电脑可以给这台的书记发话、推送更新。",
                             "Off by default. When on, paired computers can message this Mac's secretary and push updates.")
        case "hintMessages": pair = ("默认关。打开后，配对过的电脑可以给这台的书记发话。",
                                     "Off by default. When on, paired computers can message this Mac's secretary.")
        case "confirm": pair = (HostSendCommand.confirmSentence,
                                "Once this is on, Fleet on a paired Mac can send messages into this computer's fleet, which means it can put the fleet to work. Turn it on?")
        case "confirmYes": pair = ("确定打开", "Turn on")
        case "cancel": pair = ("取消", "Cancel")
        case "paired": pair = ("上游（配对过的电脑）", "Upstreams (paired computers)")
        case "nonePaired": pair = ("还没有配对过的电脑。", "No paired computers yet.")
        case "revoke": pair = ("撤销", "Revoke")
        case "auto": pair = ("允许推送后自动安装", "Install pushed updates automatically")
        case "fp": pair = ("指纹 %@", "Fingerprint %@")
        case "pairedAt": pair = ("配对于 %@", "Paired %@")
        case "pairedUnknown": pair = ("配对时间不详", "Pairing time not recorded")
        case "unnamed": pair = ("未命名的电脑", "Unnamed computer")
        case "unavailable": pair = ("读不到远程来话设置，稍后再试。", "Remote message settings are unavailable. Try again later.")
        case "save": pair = ("保存", "Save")
        case "required": pair = ("必填", "Required")
        case "alias.empty": pair = ("称呼不能为空。", "The name can't be empty.")
        case "alias.tooLong": pair = ("称呼最多 40 个字。", "The name can be at most 40 characters.")
        case "alias.control": pair = ("称呼里不能有控制字符。", "The name can't contain control characters.")
        case "alias.brackets": pair = ("称呼里不能有「【」「】」。", "The name can't contain 【 or 】.")
        case "alias.failed": pair = ("没存上，稍后再试。", "Couldn't save. Try again later.")
        case "alias.saved": pair = ("已保存。", "Saved.")
        default: pair = (key, key)
        }
        return language == "en" ? pair.1 : pair.0
    }

    static func when(_ stamp: String?) -> String? {
        guard let stamp, let date = UpdatePushRequest.stampDate(stamp) else { return nil }
        let format = DateFormatter()
        format.dateFormat = "MM-dd HH:mm"
        return format.string(from: date)
    }
}

/// The "Peer secretary" settings section: remote message switch, this Mac's host key, upstreams and revoked upstreams.
/// Mount it with `PeerHostSettings.section(env:language:)`; the returned view keeps its controller alive.
@MainActor
final class PeerHostSettings {
    typealias Runner = @MainActor (HostSendCommand) async -> HostSendStatus?
    /// Asks before revoking or unblocking: the sentence and the button that goes ahead. True means go ahead.
    typealias Confirm = @MainActor (_ message: String, _ action: String) -> Bool

    final class SectionView: NSStackView {
        fileprivate(set) var controller: PeerHostSettings?
    }

    let view = SectionView()
    let toggle = NSSwitch()
    let confirmBox = NSStackView()
    let confirmButton = NSButton(title: "", target: nil, action: nil)
    let cancelButton = NSButton(title: "", target: nil, action: nil)
    let errorLabel = NSTextField(wrappingLabelWithString: "")
    /// Yellow line under the switch while authorized_keys is not usable.
    let keysWarning = NSTextField(wrappingLabelWithString: "")
    let hostKeyLabel = NSTextField(labelWithString: "")
    /// This Mac's own name as the sender other fleets see (`peers/self.json`); shown only when the fleet folder is known.
    let aliasRow = NSStackView()
    let aliasField = NSTextField(string: "")
    private let aliasWarning = NSTextField(wrappingLabelWithString: "")
    let aliasSave = NSButton(title: "", target: nil, action: nil)
    /// Red when the name cannot be saved, grey once it is.
    let aliasStatus = NSTextField(wrappingLabelWithString: "")
    var confirm: Confirm = PeerHostSettings.ask
    private(set) var pairedButtons: [(fingerprint: String, auto: NSButton, revoke: NSButton)] = []
    private(set) var revokedButtons: [(fingerprint: String, unblock: NSButton)] = []
    private(set) var status: HostSendStatus?
    private let list = NSStackView()
    private let language: String
    private let autoInstall: PeerAutoInstall
    private let runner: Runner
    private let pushUpdates: Bool
    private let fleetHome: URL?
    private var actions: [ObjectIdentifier: () -> Void] = [:]
    private var permanent: Set<ObjectIdentifier> = []

    static func section(env: FleetEnv, language: String) -> NSView {
        section(fleetHome: env.fleetHome, scriptsDir: env.scriptsDir, language: language)
    }

    /// The scripts that ship with the App (or the folder named by FLEET_SCRIPTS_DIR when running from source).
    static func bundledScripts() -> URL? {
        if let named = ProcessInfo.processInfo.environment["FLEET_SCRIPTS_DIR"]?.trimmingCharacters(in: .whitespaces), !named.isEmpty {
            return URL(fileURLWithPath: named)
        }
        return Bundle.main.resourceURL?.appendingPathComponent("scripts")
    }

    static func section(fleetHome home: URL, scriptsDir: URL, language: String,
                        pushUpdates: Bool = PeerFeatures.pushUpdate, hostKeyFiles: [URL] = HostKeyFingerprint.systemFiles,
                        showsTitle: Bool = true) -> NSView {
        let script = scriptsDir.appendingPathComponent("fleet-board/host_send.py")
        let settings = PeerHostSettings(language: language, autoInstall: PeerAutoInstall(home: home), fleetHome: home,
                                        pushUpdates: pushUpdates, hostKeyFiles: hostKeyFiles, showsTitle: showsTitle) { command in
            let arguments = command.arguments + ["--home", home.path]
            guard case .finished(let data) = await PeerCommand.output(script: script, arguments: arguments, input: nil,
                                                                       fleetHome: home, timeout: 15) else { return nil }
            return HostSendStatus.parse(data)
        }
        Task { await settings.run(.status) }
        return settings.view
    }

    /// The sheet-less confirmation used in the product.
    static func ask(_ message: String, _ action: String) -> Bool {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: action)
        alert.addButton(withTitle: FormCopy.language == "en" ? "Cancel" : "取消")
        return alert.runModal() == .alertFirstButtonReturn
    }

    init(language: String, autoInstall: PeerAutoInstall, fleetHome: URL? = nil,
         computerName: @MainActor () -> String? = PeerSelfAlias.computerName, pushUpdates: Bool = PeerFeatures.pushUpdate,
         hostKeyFiles: [URL] = HostKeyFingerprint.systemFiles, showsTitle: Bool = true, runner: @escaping Runner) {
        self.pushUpdates = pushUpdates
        self.fleetHome = fleetHome
        self.language = language
        self.autoInstall = autoInstall
        self.runner = runner
        view.controller = self
        view.orientation = .vertical
        view.alignment = .leading
        view.spacing = 8
        let title = NSTextField(labelWithString: copy("title"))
        title.font = .boldSystemFont(ofSize: 13)
        title.isHidden = !showsTitle
        let switchLabel = NSTextField(labelWithString: copy("switch"))
        toggle.setAccessibilityLabel(copy("switch"))
        bind(toggle) { [weak self] in self?.toggled() }
        let switchRow = NSStackView(views: [switchLabel, toggle])
        switchRow.spacing = 10
        keysWarning.textColor = Self.warningYellow
        keysWarning.isHidden = true
        if let fp8 = HostKeyFingerprint.fp8(files: hostKeyFiles) {
            hostKeyLabel.stringValue = String(format: copy("hostKey"), fp8)
        } else {
            hostKeyLabel.isHidden = true
        }
        let savedAlias = fleetHome.flatMap { PeerSelfAlias.read(home: $0) }
        aliasField.stringValue = savedAlias ?? ""
        aliasField.placeholderString = computerName() ?? copy("required")
        aliasWarning.stringValue = copy("selfAliasUnset")
        aliasWarning.textColor = Self.warningYellow
        aliasWarning.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        aliasWarning.isHidden = savedAlias != nil
        aliasField.setAccessibilityLabel(copy("selfAlias"))
        aliasField.widthAnchor.constraint(greaterThanOrEqualToConstant: 200).isActive = true
        aliasSave.title = copy("save")
        bind(aliasSave) { [weak self] in self?.saveAlias() }
        bind(aliasField) { [weak self] in self?.saveAlias() }
        for item in [NSTextField(labelWithString: copy("selfAlias")), aliasField, aliasSave] as [NSView] { aliasRow.addArrangedSubview(item) }
        aliasRow.spacing = 8
        let aliasHint = caption(copy("selfAliasHint"))
        aliasStatus.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        aliasStatus.isHidden = true
        let aliasBlock = NSStackView(views: [aliasRow, aliasWarning, aliasHint, aliasStatus])
        aliasBlock.orientation = .vertical
        aliasBlock.alignment = .leading
        aliasBlock.spacing = 4
        aliasBlock.isHidden = fleetHome == nil
        let hint = caption(copy(pushUpdates ? "hint" : "hintMessages"))
        let explain = caption(copy("explain"))
        let sentence = NSTextField(wrappingLabelWithString: copy("confirm"))
        confirmButton.title = copy("confirmYes")
        cancelButton.title = copy("cancel")
        bind(confirmButton) { [weak self] in Task { await self?.run(.enable) } }
        bind(cancelButton) { [weak self] in self?.confirmBox.isHidden = true; self?.toggle.state = .off }
        let confirmActions = NSStackView(views: [cancelButton, confirmButton])
        confirmBox.orientation = .vertical
        confirmBox.alignment = .leading
        confirmBox.addArrangedSubview(sentence)
        confirmBox.addArrangedSubview(confirmActions)
        confirmBox.isHidden = true
        errorLabel.textColor = .systemRed
        errorLabel.isHidden = true
        list.orientation = .vertical
        list.alignment = .leading
        list.spacing = 6
        for item in [title, switchRow, keysWarning, hostKeyLabel, aliasBlock, hint, explain, confirmBox, errorLabel, list] as [NSView] {
            view.addArrangedSubview(item)
        }
        for item in [keysWarning, hint, explain, sentence, errorLabel, list] as [NSView] {
            item.widthAnchor.constraint(equalTo: view.widthAnchor).isActive = true
        }
        permanent = Set(actions.keys)
        render()
    }

    /// A darker yellow on light backgrounds so the warning stays readable.
    private static let warningYellow = NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? .systemYellow : NSColor(srgbRed: 0.60, green: 0.45, blue: 0, alpha: 1)
    }

    private func copy(_ key: String) -> String { PeerHostCopy.text(key, language) }

    private func caption(_ text: String) -> NSTextField {
        let label = NSTextField(wrappingLabelWithString: text)
        label.textColor = .secondaryLabelColor
        label.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        return label
    }

    private func bind(_ control: NSControl, _ action: @escaping () -> Void) {
        actions[ObjectIdentifier(control)] = action
        control.target = self
        control.action = #selector(fire(_:))
    }

    @objc private func fire(_ sender: NSControl) { actions[ObjectIdentifier(sender)]?() }

    /// Checks the name and writes `peers/self.json`; a name that cannot be used is not written.
    func saveAlias() {
        guard let fleetHome else { return }
        let problem: String
        switch PeerSelfAlias.check(aliasField.stringValue) {
        case .success(let name):
            do {
                try PeerSelfAlias.write(name, home: fleetHome)
                aliasField.stringValue = name
                aliasWarning.isHidden = true
                aliasStatus.stringValue = copy("alias.saved")
                aliasStatus.textColor = .secondaryLabelColor
                aliasStatus.isHidden = false
                return
            } catch {
                problem = "alias.failed"
            }
        case .failure(.empty): problem = "alias.empty"
        case .failure(.tooLong): problem = "alias.tooLong"
        case .failure(.control): problem = "alias.control"
        case .failure(.brackets): problem = "alias.brackets"
        }
        aliasStatus.stringValue = copy(problem)
        aliasStatus.textColor = .systemRed
        aliasStatus.isHidden = false
    }

    private func toggled() {
        if toggle.state == .on {
            // Turning on goes through the original confirmation sentence before anything is written.
            confirmBox.isHidden = false
        } else {
            confirmBox.isHidden = true
            Task { await run(.disable) }
        }
    }

    func run(_ command: HostSendCommand) async {
        view.alphaValue = 0.6
        let answer = await runner(command)
        view.alphaValue = 1
        if let answer {
            status = answer
            errorLabel.isHidden = true
            if case .revoke(let fingerprint) = command { autoInstall.set(fingerprint, allowed: false) }
        } else {
            errorLabel.stringValue = copy("unavailable")
            errorLabel.isHidden = false
        }
        confirmBox.isHidden = true
        render()
    }

    private func render() {
        toggle.state = status?.enabled == true ? .on : .off
        toggle.isEnabled = status != nil
        let warning = status?.authorizedKeys.flatMap { ["missing", "unsafe", "unreadable"].contains($0) ? copy("keys." + $0) : nil }
        keysWarning.stringValue = warning ?? ""
        keysWarning.isHidden = warning == nil
        for child in list.arrangedSubviews { child.removeFromSuperview() }
        actions = actions.filter { permanent.contains($0.key) }
        pairedButtons = []
        revokedButtons = []
        guard let status else { return }
        list.addArrangedSubview(header(copy("paired")))
        if status.paired.isEmpty { list.addArrangedSubview(caption(copy("nonePaired"))) }
        for peer in status.paired {
            let auto = NSButton(checkboxWithTitle: copy("auto"), target: nil, action: nil)
            auto.state = autoInstall.allows(peer.fingerprint) ? .on : .off
            bind(auto) { [weak self, weak auto] in self?.autoInstall.set(peer.fingerprint, allowed: auto?.state == .on) }
            let revoke = NSButton(title: copy("revoke"), target: nil, action: nil)
            bind(revoke) { [weak self] in
                guard let self, confirm(copy("revokeConfirm"), copy("revoke")) else { return }
                Task { await self.run(.revoke(peer.fingerprint)) }
            }
            let time = PeerHostCopy.when(peer.at).map { String(format: copy("pairedAt"), $0) } ?? copy("pairedUnknown")
            // The automatic install choice belongs to pushed updates; hidden while this build does not offer them.
            row(peer, name: peer.alias.isEmpty ? copy("unnamed") : peer.alias, detail: time,
                note: peer.authorized ? nil : copy("notAuthorized"), controls: pushUpdates ? [auto, revoke] : [revoke])
            pairedButtons.append((peer.fingerprint, auto, revoke))
        }
        guard !status.revoked.isEmpty else { return }
        list.addArrangedSubview(header(copy("revoked")))
        for peer in status.revoked {
            let unblock = NSButton(title: copy("unblock"), target: nil, action: nil)
            bind(unblock) { [weak self] in
                guard let self, confirm(copy("unblockConfirm"), copy("unblock")) else { return }
                Task { await self.run(.unblock(peer.fingerprint)) }
            }
            let time = PeerHostCopy.when(peer.at).map { String(format: copy("revokedAt"), $0) }
            row(peer, name: peer.alias.isEmpty ? copy("unknown") : peer.alias, detail: time, note: nil, controls: [unblock])
            revokedButtons.append((peer.fingerprint, unblock))
        }
    }

    private func header(_ text: String) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.font = .systemFont(ofSize: NSFont.systemFontSize, weight: .semibold)
        return label
    }

    @discardableResult
    private func row(_ peer: HostSendStatus.Peer, name title: String, detail: String?, note: String?, controls: [NSView]) -> NSView {
        let name = NSTextField(labelWithString: title)
        name.lineBreakMode = .byTruncatingTail
        name.toolTip = peer.alias
        name.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        let facts = [String(format: copy("fp"), HostSendStatus.fp8(peer.fingerprint)), detail].compactMap { $0 }
        // One line: as a wrapping label it shrank to the width of a short name and broke after every word.
        let info = NSTextField(labelWithString: facts.joined(separator: " · "))
        info.textColor = .secondaryLabelColor
        info.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        info.lineBreakMode = .byTruncatingTail
        let text = NSStackView(views: [name, info] + (note.map { [caption($0)] } ?? []))
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 2
        text.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        text.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let buttons = NSStackView(views: controls)
        buttons.spacing = 6
        buttons.setContentHuggingPriority(.required, for: .horizontal)
        // The spacer takes the slack so the buttons stay at the trailing edge however wide the row is.
        let spacer = NSView()
        spacer.setContentHuggingPriority(NSLayoutConstraint.Priority(1), for: .horizontal)
        spacer.setContentCompressionResistancePriority(NSLayoutConstraint.Priority(1), for: .horizontal)
        let line = NSStackView(views: [text, spacer, buttons])
        line.distribution = .fill
        line.alignment = .centerY
        line.spacing = 12
        // Rows span the whole list so the text column takes the slack and long names truncate.
        list.addArrangedSubview(line)
        line.widthAnchor.constraint(equalTo: list.widthAnchor).isActive = true
        return line
    }

    /// Every visible string in the section, for tests that check what reaches the screen.
    func visibleText() -> [String] {
        func walk(_ node: NSView) -> [String] {
            if node.isHidden { return [] }
            var out: [String] = []
            if let field = node as? NSTextField { out.append(field.stringValue) }
            if let button = node as? NSButton { out.append(button.title) }
            return out + node.subviews.flatMap(walk)
        }
        return walk(view)
    }
}
