import AppKit
import FleetCore

/// Each SSH reader owns one read-only board and a private local socket.
@MainActor
final class RemoteBoards {
    private struct Profile: Codable {
        let id: String
        var address: String
        let key: String
        var port: Int
        var sshPort: Int = 22
        var alias: String
        var peerSecretary: PeerSecretary?
        var registeredAt: String?

        private enum CodingKeys: String, CodingKey {
            case id, address, key, port, alias
            case sshPort = "ssh_port"
            case peerSecretary = "peer_secretary"
            case registeredAt = "registered_at"
        }

        init(id: String, address: String, key: String, port: Int, alias: String) {
            self.id = id
            self.address = address
            self.key = key
            self.port = port
            self.alias = alias
        }

        var name: String { alias.isEmpty ? address : alias }

        var mirror: PeerMirrorEntry {
            PeerMirrorEntry(id: id, alias: name, address: address, port: port, sshPort: sshPort, keyPath: key,
                            peerSecretary: peerSecretary, registeredAt: peerSecretary == nil ? nil : registeredAt)
        }

        init(from decoder: Decoder) throws {
            let box = try decoder.container(keyedBy: CodingKeys.self)
            id = try box.decode(String.self, forKey: .id)
            address = try box.decode(String.self, forKey: .address)
            key = try box.decode(String.self, forKey: .key)
            port = try box.decode(Int.self, forKey: .port)
            sshPort = try box.decodeIfPresent(Int.self, forKey: .sshPort) ?? 22
            alias = try box.decodeIfPresent(String.self, forKey: .alias) ?? ""
            peerSecretary = try? box.decodeIfPresent(PeerSecretary.self, forKey: .peerSecretary)
            registeredAt = try? box.decodeIfPresent(String.self, forKey: .registeredAt)
        }

        func encode(to encoder: Encoder) throws {
            var box = encoder.container(keyedBy: CodingKeys.self)
            try box.encode(id, forKey: .id)
            try box.encode(address, forKey: .address)
            try box.encode(key, forKey: .key)
            try box.encode(port, forKey: .port)
            try box.encode(sshPort, forKey: .sshPort)
            try box.encode(alias, forKey: .alias)
            try box.encodeIfPresent(peerSecretary, forKey: .peerSecretary)
            try box.encodeIfPresent(registeredAt, forKey: .registeredAt)
        }
    }
    private struct Connection {
        let process: Process
        let input: FileHandle
    }

    private weak var bridge: WebBridge?
    private let env: FleetEnv
    private let defaults: UserDefaults
    private let preference: String
    private var hosts: [Profile] = []
    private var hostForm: RemoteHostForm?
    private var unreachableHosts: Set<String> = []
    private var readers: [String: Connection] = [:]
    /// Last roster each connected host reported; a peer secretary can only be registered from it.
    private var rosters: [String: [[String: Any]]] = [:]
    /// Hosts the user disconnected by hand: no automatic reconnect until they connect again.
    private var manualOff: Set<String> = []
    private var autoStarted = false
    private var running: [String: String] = [:]
    private var results: [String: [String: String]] = [:]
    private var pushedPeer: [String: String] = [:]
    private let reconnector: PeerReconnector
    private let releaseManifest: URL
    private let pushUpdates: Bool

    init(env: FleetEnv, bridge: WebBridge, defaults: UserDefaults? = nil,
         releaseManifest: URL? = nil, reconnector: PeerReconnector? = nil, pushUpdates: Bool = PeerFeatures.pushUpdate) {
        self.env = env
        self.pushUpdates = pushUpdates
        self.bridge = bridge
        self.defaults = defaults ?? DisplayEnvironment.suite.flatMap(UserDefaults.init(suiteName:)) ?? .standard
        self.releaseManifest = releaseManifest ?? env.fleetHome.appendingPathComponent("release/latest.json")
        self.reconnector = reconnector ?? PeerReconnector()
        preference = "remoteBoards:" + env.fleetHome.standardizedFileURL.path
        if let data = self.defaults.data(forKey: preference),
           let stored = try? JSONDecoder().decode([Profile].self, from: data) {
            hosts = stored
        }
    }

    func list() {
        bridge?.invoke("FleetRemote", "list", hosts.map { ["id": $0.id, "address": $0.address, "alias": $0.name] })
        pushedPeer.removeAll()
        for host in hosts { pushPeer(host.id) }
        if !autoStarted {
            autoStarted = true
            for host in hosts where host.peerSecretary != nil { connect(host) }
        }
    }

    private func save() {
        if let data = try? JSONEncoder().encode(hosts) { defaults.set(data, forKey: preference) }
        try? PeersMirror.write(hosts.map(\.mirror), fleetHome: env.fleetHome)
        list()
    }

    func handle(_ type: String, _ body: [String: Any]) {
        if type == "remoteAdd" { presentForm(nil); return }
        guard let id = body["host"] as? String, let host = hosts.first(where: { $0.id == id }) else { return }
        switch type {
        case "remoteEdit": presentForm(id)
        case "remoteConnect":
            manualOff.remove(id)
            reconnector.cancel(id)
            connect(host)
        case "remoteDisconnect":
            manualOff.insert(id)
            reconnector.forget(id)
            stop(id)
            update(id, ["error": FormCopy.text("已断开")])
            pushPeer(id)
        case "remoteRemove":
            unreachableHosts.remove(id)
            reconnector.forget(id)
            stop(id)
            hosts.removeAll { $0.id == id }
            save()
        case "remotePeerRegister", "remotePeerUnregister", "remotePeerPush":
            handlePeer(type, host, body)
        case "remoteMember":
            guard let key = body["member"] as? String, key.utf8.count <= 512 else { return }
            write(id, ["member": key])
        case "remoteAnnounce":
            // The sender is named by this Mac's own name; what this Mac calls the other host stays on this Mac.
            write(id, ["announce": ["alias": PeerSelfAlias.outgoing(home: env.fleetHome)]])
        case "remoteSay":
            let member = (body["member"] as? String) ?? ""
            let text = (body["text"] as? String) ?? ""
            if let reason = Self.validateRemoteSay(member: member, text: text) {
                update(id, ["send_status": ["code": "invalid", "text": reason]])
                return
            }
            let request = (body["request"] as? String).flatMap { $0.utf8.count <= 64 && !$0.isEmpty ? $0 : nil } ?? UUID().uuidString
            write(id, ["send": [
                "alias": PeerSelfAlias.outgoing(home: env.fleetHome),
                "member": member, "text": text, "request_id": request,
            ]])
        default: break
        }
    }

    static func validateRemoteSay(member: String, text: String) -> String? {
        if member.isEmpty || member.utf8.count > 80 {
            return FormCopy.text("收件人无效，未发送")
        }
        if text.isEmpty {
            return FormCopy.text("没有要发的话")
        }
        if text.utf8.count > 4000 {
            return FormCopy.text("这句话太长（超过 4000 字节），未发送")
        }
        if text.unicodeScalars.contains(where: { $0.value < 32 && $0.value != 9 && $0.value != 10 && $0.value != 13 }) {
            return FormCopy.text("这句话里有不能发的控制符，未发送")
        }
        return nil
    }

    private func write(_ id: String, _ payload: [String: Any]) {
        guard readers[id] != nil, var data = try? JSONSerialization.data(withJSONObject: payload) else { return }
        data.append(10)
        try? readers[id]?.input.write(contentsOf: data)
    }

    private func presentForm(_ hostID: String?) {
        guard hostForm == nil, let parent = bridge?.webView?.window, let form = makeForm(hostID) else { return }
        hostForm = form
        form.onClose = { [weak self] in self?.hostForm = nil }
        form.present(on: parent)
    }

    func makeForm(_ hostID: String?) -> RemoteHostForm? {
        let host = hosts.first { $0.id == hostID }
        guard hostID == nil || host != nil else { return nil }
        let id = host?.id ?? UUID().uuidString
        let form = RemoteHostForm(boardPort: host?.port ?? env.boardPort, alias: host?.alias ?? "",
                                  address: host?.address ?? "", sshPort: host?.sshPort ?? 22, editing: host != nil)
        let script = env.scriptsDir.appendingPathComponent("fleet-peer.py")
        let home = env.fleetHome
        var key = host?.key
        form.check = { [weak form] values in
            if key == nil, let form {
                let panel = NSOpenPanel()
                panel.title = FormCopy.text("选择本机 SSH 私钥")
                panel.showsHiddenFiles = true
                panel.canChooseDirectories = false
                guard await panel.beginSheetModal(for: form.alert.window) == .OK, let file = panel.url else { return nil }
                key = file.path
            }
            return await PeerCommand.run(script: script, arguments: ["check-address", id, values.address, String(values.sshPort)],
                                         input: nil, fleetHome: home,
                                         exitCodes: ["OK": 0, "INVALID": 1, "UNREACHABLE": 2,
                                                     "HOST_KEY_CHANGED": 3, "HOST_KEY_UNKNOWN": 4])
        }
        form.save = { [weak self] values, offline in
            guard let self, let key else { throw CocoaError(.fileNoSuchFile) }
            try self.saveHost(id: id, values: values, key: key, adding: host == nil, offline: offline)
        }
        return form
    }

    private func saveHost(id: String, values: RemoteHostForm.Values, key: String, adding: Bool, offline: Bool) throws {
        var next = hosts
        var row: Profile
        if adding {
            guard !hosts.contains(where: { $0.id == id }) else { throw CocoaError(.fileWriteFileExists) }
            row = Profile(id: id, address: values.address, key: key, port: values.boardPort, alias: values.alias)
        } else {
            guard let current = hosts.first(where: { $0.id == id }) else { throw CocoaError(.fileNoSuchFile) }
            row = current
            row.address = values.address
            row.port = values.boardPort
            row.alias = values.alias
        }
        row.sshPort = values.sshPort
        if let index = next.firstIndex(where: { $0.id == id }) { next[index] = row } else { next.append(row) }
        let data = try JSONEncoder().encode(next)
        try PeersMirror.write(next.map(\.mirror), fleetHome: env.fleetHome)
        defaults.set(data, forKey: preference)
        hosts = next
        reconnector.forget(id)
        manualOff.remove(id)
        if offline { unreachableHosts.insert(id) } else { unreachableHosts.remove(id) }
        stop(id)
        list()
        connect(row)
    }

    private func update(_ id: String, _ value: [String: Any]) {
        bridge?.invoke("FleetRemote", "update", ["host": id, "data": value])
    }

    private func connect(_ host: Profile) {
        guard readers[host.id] == nil else { return }
        reconnector.cancel(host.id)
        let process = Process(), input = Pipe(), output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = [env.scriptsDir.appendingPathComponent("remote-board.py").path,
                             host.address, host.key, String(host.port), "--ssh-port", String(host.sshPort)]
        process.environment = env.scriptEnvironment.merging(["FLEET_REMOTE_PEER_ID": host.id]) { _, id in id }
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch {
            update(host.id, ["error": FormCopy.text("读看板程序没有启动")])
            lost(host.id)
            return
        }
        readers[host.id] = Connection(process: process, input: input.fileHandleForWriting)
        update(host.id, ["connecting": true])
        Task { [weak self] in
            var reason = FormCopy.text("远程连接已结束")
            do {
                for try await line in output.fileHandleForReading.bytes.lines {
                    guard let self, self.readers[host.id]?.process === process else { break }
                    guard let value = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else { break }
                    if let message = value["error"] as? String { reason = message }
                    self.update(host.id, value)
                    if let members = value["members"] as? [[String: Any]] { self.snapshot(host.id, members) }
                }
            } catch { reason = FormCopy.text("无法读取主机回复") }
            if let self, self.readers[host.id]?.process === process {
                self.stop(host.id)
                self.update(host.id, ["error": reason])
                self.lost(host.id)
            }
        }
    }

    private func stop(_ id: String) {
        rosters[id] = nil
        guard let reader = readers.removeValue(forKey: id) else { return }
        try? reader.input.close()
        if reader.process.isRunning { reader.process.terminate() }
    }

    func stopAll() {
        for id in hosts.map(\.id) { reconnector.forget(id) }
        for id in Array(readers.keys) { stop(id) }
    }
}

/// Peer secretary: registration, automatic reconnect, and the `fleet-peer.py` say / push-update calls.
extension RemoteBoards {
    private func handlePeer(_ type: String, _ host: Profile, _ body: [String: Any]) {
        let id = host.id
        switch type {
        case "remotePeerRegister":
            guard let key = body["member"] as? String, !key.isEmpty, key.utf8.count <= 512,
                  let row = rosters[id]?.first(where: { $0["key"] as? String == key }) else { return }
            // Only a member the remote roster marks as secretary can be registered; a row without a role is refused too.
            guard row["role"] as? String == "secretary" else {
                results[id] = ["action": "register", "code": "NOT_SECRETARY", "text": ""]
                pushPeer(id)
                return
            }
            let name = String(((row["name"] as? String) ?? key).prefix(200))
            if results[id]?["action"] == "register" { results[id] = nil }
            edit(id) {
                $0.peerSecretary = PeerSecretary(key: key, name: name)
                $0.registeredAt = PeersMirror.timestamp(Date())
            }
        case "remotePeerUnregister":
            reconnector.forget(id)
            edit(id) {
                $0.peerSecretary = nil
                $0.registeredAt = nil
            }
        case "remotePeerPush":
            guard pushUpdates, host.peerSecretary != nil, running[id] == nil, ReleaseBuild.read(releaseManifest) != nil else { return }
            runPeer(id, action: "push", arguments: ["push-update", id], input: nil)
        default: break
        }
    }

    private func edit(_ id: String, _ change: (inout Profile) -> Void) {
        guard let index = hosts.firstIndex(where: { $0.id == id }) else { return }
        change(&hosts[index])
        save()
    }

    private func runPeer(_ id: String, action: String, arguments: [String], input: String?) {
        running[id] = action
        results[id] = nil
        pushPeer(id)
        let script = env.scriptsDir.appendingPathComponent("fleet-peer.py"), home = env.fleetHome
        Task { [weak self] in
            let result = await PeerCommand.run(script: script, arguments: arguments, input: input, fleetHome: home)
            guard let self else { return }
            self.running[id] = nil
            self.results[id] = result.bridgeValue.merging(["action": action]) { $1 }
            self.pushPeer(id)
        }
    }

    /// A roster arrived from this host: remember it for registration and restart the backoff.
    func snapshot(_ id: String, _ members: [[String: Any]]) {
        unreachableHosts.remove(id)
        rosters[id] = members
        reconnector.connected(id)
        pushPeer(id)
    }

    /// The reader ended without the user asking. A host with a peer secretary tries again later.
    private func lost(_ id: String) {
        rosters[id] = nil
        guard !manualOff.contains(id), hosts.first(where: { $0.id == id })?.peerSecretary != nil else {
            pushPeer(id)
            return
        }
        reconnector.failed(id) { [weak self] in
            guard let self, !self.manualOff.contains(id),
                  let host = self.hosts.first(where: { $0.id == id }), host.peerSecretary != nil else { return }
            self.connect(host)
        }
        pushPeer(id)
    }

    /// Everything the card needs beyond the board snapshot. Sent only when it changed.
    private func pushPeer(_ id: String) {
        guard let host = hosts.first(where: { $0.id == id }) else { return }
        let release = ReleaseBuild.read(releaseManifest)
        var state: [String: Any] = [
            "secretary": host.peerSecretary?.bridgeValue ?? NSNull(),
            "release": release?.build ?? NSNull(),
            "release_version": release?.version ?? NSNull(),
            "log": host.peerSecretary == nil ? [] : PeerLog.recent(peerID: id, fleetHome: env.fleetHome),
            "running": running[id] ?? NSNull(),
            "result": results[id] ?? NSNull(),
            "online": rosters[id] != nil,
            "manual_off": manualOff.contains(id),
            "address_unreachable": unreachableHosts.contains(id),
            "push": pushUpdates,
            "fp8": HostKeyFingerprint.remote(id: id, fleetHome: env.fleetHome) ?? "",
        ]
        if let retry = reconnector.retry(id) { state["retry"] = ["seconds": retry.seconds, "attempt": retry.attempt] }
        let signature = (try? JSONSerialization.data(withJSONObject: state, options: .sortedKeys))
            .map { String(decoding: $0, as: UTF8.self) } ?? ""
        guard pushedPeer[id] != signature else { return }
        pushedPeer[id] = signature
        update(id, ["peer": state])
    }
}
