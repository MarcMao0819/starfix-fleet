import AppKit
import Foundation
import FleetCore

/// One pushed update waiting on this Mac: `$FLEET_HOME/update-push.json`, written by the board.
struct UpdatePushRequest: Equatable, Sendable {
    let requestID: String
    let alias: String
    let fingerprint: String
    let path: String
    let sha256: String
    let build: Int
    let requestedAt: Date
    var version: String? = nil

    /// A file with a usable `request_id` can be answered even if the request is invalid.
    enum Parsed: Equatable {
        case request(UpdatePushRequest)
        case invalid(String, reason: String)
        case unreadable
    }

    static func parse(_ data: Data) -> Parsed {
        guard let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = value["request_id"] as? String, !id.isEmpty, id.utf8.count <= 128 else { return .unreadable }
        guard !value.keys.contains("url") else { return .invalid(id, reason: "unsupported") }
        guard let alias = value["alias"] as? String, alias.utf8.count <= 400,
              let fingerprint = value["fingerprint"] as? String, !fingerprint.isEmpty,
              let path = value["path"] as? String, !path.isEmpty,
              let sha256 = value["sha256"] as? String, sha256.range(of: #"\A[0-9a-f]{64}\z"#, options: .regularExpression) != nil,
              let build = value["build"] as? Int, build > 0,
              let stamp = value["requested_at"] as? String, let requestedAt = stampDate(stamp) else { return .invalid(id, reason: "invalid") }
        return .request(UpdatePushRequest(requestID: id, alias: alias, fingerprint: fingerprint, path: path, sha256: sha256,
                                          build: build, requestedAt: requestedAt,
                                          version: UpdateVersion.publicVersion(value["version"] as? String)))
    }

    /// ISO 8601 with a zone; fractional seconds of any length are ignored.
    static func stampDate(_ text: String) -> Date? {
        let plain = text.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression)
        guard plain.range(of: #"(Z|[+-]\d{2}:?\d{2})$"#, options: .regularExpression) != nil else { return nil }
        return ISO8601DateFormatter().date(from: plain)
    }
}

/// The two private files the board and the App share for a pushed update.
enum UpdatePushFiles {
    static func request(home: URL) -> URL { home.appendingPathComponent("update-push.json") }
    static func result(home: URL) -> URL { home.appendingPathComponent("update-push-result.json") }

    static let sizeLimit = 64 * 1024

    private enum Raw {
        case missing
        case rejected
        case data(Data)
    }

    /// Opens the request without following a symbolic link, only as a regular file, and reads at most 64 KB.
    private static func readRaw(home: URL) -> Raw {
        let descriptor = open(request(home: home).path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard descriptor >= 0 else { return errno == ENOENT ? .missing : .rejected }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size <= off_t(sizeLimit),
              let data = try? handle.read(upToCount: sizeLimit + 1) ?? Data(), data.count <= sizeLimit else { return .rejected }
        return .data(data)
    }

    /// nil when there is no request. A link, an oversized or non-regular file reads as `.unreadable`.
    static func readRequest(home: URL) -> UpdatePushRequest.Parsed? {
        switch readRaw(home: home) {
        case .missing: return nil
        case .rejected: return .unreadable
        case .data(let data): return UpdatePushRequest.parse(data)
        }
    }

    /// Drops a request nobody can answer. Removes the directory entry itself, never what a link points to.
    static func discardRequest(home: URL) {
        unlink(request(home: home).path)
    }

    static func readResult(home: URL) -> [String: Any]? {
        guard let data = try? Data(contentsOf: result(home: home)) else { return nil }
        return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }

    static func writeResult(home: URL, requestID: String, code: String, reason: String?, at: Date) {
        let stamp = PeersMirror.timestamp(at)
        let value: [String: Any] = ["request_id": requestID, "code": code, "reason": reason ?? NSNull(), "at": stamp]
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { return }
        do { try OwnerOnlyFile.write(data, to: result(home: home)) } catch {
            FleetLog.error(FleetLog.update, "推送更新结果没写成")
        }
    }

    /// Deletes the request only while it still carries this request id.
    static func removeRequest(home: URL, requestID: String) {
        guard case .data(let data) = readRaw(home: home),
              let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              value["request_id"] as? String == requestID else { return }
        unlink(request(home: home).path)
    }
}

/// Upstreams whose pushed updates install after a 60-second countdown. Kept by full fingerprint, off by default.
@MainActor
struct PeerAutoInstall {
    let defaults: UserDefaults
    let key: String

    init(home: URL, defaults: UserDefaults? = nil) {
        self.defaults = defaults ?? DisplayEnvironment.suite.flatMap(UserDefaults.init(suiteName:)) ?? .standard
        key = "peerAutoInstall:" + home.standardizedFileURL.path
    }

    func allows(_ fingerprint: String) -> Bool { (defaults.stringArray(forKey: key) ?? []).contains(fingerprint) }

    func set(_ fingerprint: String, allowed: Bool) {
        var list = (defaults.stringArray(forKey: key) ?? []).filter { $0 != fingerprint }
        if allowed { list.append(fingerprint) }
        defaults.set(list, forKey: key)
    }
}

enum UpdatePushChoice: Equatable {
    case install
    case later
}

/// Decides what to do with a pushed update and writes the answer back. Everything outside is injected.
@MainActor
final class UpdatePushCoordinator {
    static let countdown: TimeInterval = 60
    static let lifetime: TimeInterval = 24 * 60 * 60
    static let terminal: Set<String> = ["installing", "up_to_date", "failed"]

    struct Prompt: Equatable {
        let alias: String
        /// The pushing upstream's full signing fingerprint; only its first 8 characters are shown.
        let fingerprint: String
        let build: Int
        let local: Int?
        let automatic: Bool
        let deadline: Date?
        var version: String? = nil
        var localVersion: String? = nil
    }

    struct Dependencies {
        var now: @MainActor () -> Date = Date.init
        var localBuild: @MainActor () -> Int? = { UpdateVersion.parse(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String) }
        var localVersion: @MainActor () -> String? = { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String }
        var autoInstall: @MainActor (String) -> Bool
        /// Shows the prompt and returns a function that closes it. The prompt is on screen when this returns.
        var present: @MainActor (Prompt, @escaping @MainActor (UpdatePushChoice) -> Void) -> (@MainActor () -> Void)
        var after: @MainActor (TimeInterval, @escaping @MainActor () -> Void) -> (@MainActor () -> Void) = PeerReconnector.sleep
        /// Installs the App's checked copy. Calls `verified` right before handing off.
        var install: @MainActor (UpdatePushRequest, UpdatePushPackage, @escaping @MainActor () -> Void) async -> String
    }

    let home: URL
    private var dependencies: Dependencies
    private(set) var handling: String?
    private var prepared: UpdatePushPackage?
    private var dismiss: (@MainActor () -> Void)?
    private var cancelDeadline: (@MainActor () -> Void)?

    init(home: URL, dependencies: Dependencies) {
        self.home = home
        self.dependencies = dependencies
    }

    func check() {
        guard handling == nil, (try? UpdatePushPackage.storage(for: home)) != nil,
              let parsed = UpdatePushFiles.readRequest(home: home) else { return }
        let now = dependencies.now()
        let request: UpdatePushRequest
        switch parsed {
        case .unreadable:
            // No request id to answer to: only clear the slot.
            UpdatePushFiles.discardRequest(home: home)
            return
        case .invalid(let id, let reason):
            finish(id, code: "failed", reason: reason)
            return
        case .request(let value):
            request = value
        }
        if let earlier = UpdatePushFiles.readResult(home: home), earlier["request_id"] as? String == request.requestID,
           let code = earlier["code"] as? String,
           Self.terminal.contains(code) || (code == "prompted" && earlier["reason"] as? String == "later") {
            // Already answered (the App stopped before tidying up): leave the answer as it is.
            UpdatePushFiles.removeRequest(home: home, requestID: request.requestID)
            return
        }
        if now.timeIntervalSince(request.requestedAt) > Self.lifetime {
            finish(request.requestID, code: "failed", reason: "expired")
            return
        }
        handling = request.requestID
        let home = self.home
        Task { [weak self] in
            let package = await Task.detached(priority: .utility) { try? UpdatePushPackage.prepare(request, home: home) }.value
            self?.presentIfCurrent(request, package: package)
        }
    }

    private func presentIfCurrent(_ request: UpdatePushRequest, package: UpdatePushPackage?) {
        guard UpdatePushFiles.readRequest(home: home) == .request(request) else {
            handling = nil
            check()
            return
        }
        guard let package else {
            finish(request.requestID, code: "failed", reason: "bad_package")
            handling = nil
            return
        }
        let local = dependencies.localBuild()
        if let local, local >= request.build {
            finish(request.requestID, code: "up_to_date", reason: nil)
            handling = nil
            return
        }
        prepared = package
        let automatic = dependencies.autoInstall(request.fingerprint)
        let deadline = automatic ? dependencies.now().addingTimeInterval(Self.countdown) : nil
        let prompt = Prompt(alias: request.alias, fingerprint: request.fingerprint, build: request.build, local: local,
                            automatic: automatic, deadline: deadline, version: request.version,
                            localVersion: dependencies.localVersion())
        dismiss = dependencies.present(prompt) { [weak self] choice in self?.choose(choice, request) }
        UpdatePushFiles.writeResult(home: home, requestID: request.requestID, code: "prompted", reason: nil, at: dependencies.now())
        if automatic {
            cancelDeadline = dependencies.after(Self.countdown) { [weak self] in self?.choose(.install, request) }
        }
    }

    private func choose(_ choice: UpdatePushChoice, _ request: UpdatePushRequest) {
        guard handling == request.requestID, let package = prepared else { return }
        prepared = nil
        cancelDeadline?()
        cancelDeadline = nil
        dismiss?()
        dismiss = nil
        switch choice {
        case .later:
            finish(request.requestID, code: "prompted", reason: "later")
            handling = nil
            check()
        case .install:
            let home = self.home
            Task { [weak self] in
                guard let self else { return }
                let outcome = await self.dependencies.install(request, package) {
                    UpdatePushFiles.writeResult(home: home, requestID: request.requestID, code: "installing", reason: nil, at: Date())
                    UpdatePushFiles.removeRequest(home: home, requestID: request.requestID)
                }
                guard outcome != "installing" else { return }
                self.finish(request.requestID, code: "failed", reason: outcome)
                self.handling = nil
            }
        }
    }

    private func finish(_ id: String, code: String, reason: String?) {
        UpdatePushFiles.writeResult(home: home, requestID: id, code: code, reason: reason, at: dependencies.now())
        UpdatePushFiles.removeRequest(home: home, requestID: id)
    }
}

/// Watches `$FLEET_HOME` for a pushed update while the App runs, and checks once at start.
@MainActor
final class UpdatePushWatch {
    let coordinator: UpdatePushCoordinator
    private var source: DispatchSourceFileSystemObject?

    init(coordinator: UpdatePushCoordinator) {
        self.coordinator = coordinator
    }

    static func start(home: URL, updates: UpdateController, language: @escaping () -> String) -> UpdatePushWatch {
        let auto = PeerAutoInstall(home: home)
        let presenter = UpdatePushPanel(language: language)
        let coordinator = UpdatePushCoordinator(home: home, dependencies: .init(
            autoInstall: { auto.allows($0) },
            present: { prompt, choose in presenter.show(prompt, choose: choose) },
            install: { [weak updates] request, package, verified in
                await updates?.installPushed(package, build: request.build, verified: verified) ?? "failed"
            }))
        let watch = UpdatePushWatch(coordinator: coordinator)
        guard (try? UpdatePushPackage.storage(for: home)) != nil else { return watch }
        watch.listen()
        coordinator.check()
        return watch
    }

    private func listen() {
        let descriptor = open(coordinator.home.path, O_EVTONLY)
        guard descriptor >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(fileDescriptor: descriptor, eventMask: [.write, .rename], queue: .main)
        source.setEventHandler { [weak self] in
            MainActor.assumeIsolated { self?.coordinator.check() }
        }
        source.setCancelHandler { close(descriptor) }
        source.resume()
        self.source = source
    }

    var isListening: Bool { source != nil }

    func stop() {
        source?.cancel()
        source = nil
    }
}
