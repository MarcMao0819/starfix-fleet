import Foundation
import FleetCore

/// Advertised to the remote host card and used by the receiving Mac’s settings.
enum PeerFeatures {
    static let pushUpdate = true
}

/// The peer secretary chosen on a remote host's roster. Only the member key and display name are kept.
struct PeerSecretary: Codable, Equatable, Sendable {
    let key: String
    let name: String

    var bridgeValue: [String: String] { ["key": key, "name": name] }
}

/// One remote host as the command line reads it from `$FLEET_HOME/peers.json`.
/// It names the private key file but never carries the key's contents.
struct PeerMirrorEntry: Encodable, Equatable {
    let id: String
    let alias: String
    let address: String
    let port: Int
    var sshPort: Int = 22
    let keyPath: String
    let peerSecretary: PeerSecretary?
    let registeredAt: String?

    private enum CodingKeys: String, CodingKey {
        case id, alias, address, port
        case sshPort = "ssh_port"
        case keyPath = "key_path"
        case peerSecretary = "peer_secretary"
        case registeredAt = "registered_at"
    }

    func encode(to encoder: Encoder) throws {
        var box = encoder.container(keyedBy: CodingKeys.self)
        try box.encode(id, forKey: .id)
        try box.encode(alias, forKey: .alias)
        try box.encode(address, forKey: .address)
        try box.encode(port, forKey: .port)
        try box.encode(sshPort, forKey: .sshPort)
        try box.encode(keyPath, forKey: .keyPath)
        if let peerSecretary { try box.encode(peerSecretary, forKey: .peerSecretary) } else { try box.encodeNil(forKey: .peerSecretary) }
        if let registeredAt { try box.encode(registeredAt, forKey: .registeredAt) } else { try box.encodeNil(forKey: .registeredAt) }
    }
}

/// Writes the command-line mirror of the remote host list: temporary file, owner-only permissions, then rename.
enum PeersMirror {
    static func url(fleetHome: URL) -> URL { fleetHome.appendingPathComponent("peers.json") }

    static func timestamp(_ date: Date) -> String {
        let format = ISO8601DateFormatter()
        format.formatOptions = [.withInternetDateTime]
        format.timeZone = .current
        return format.string(from: date)
    }

    static func write(_ entries: [PeerMirrorEntry], fleetHome: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try FileManager.default.createDirectory(at: fleetHome, withIntermediateDirectories: true)
        try OwnerOnlyFile.write(try encoder.encode(entries), to: url(fleetHome: fleetHome))
    }
}

/// Replaces a file in one step: a sibling temporary file created owner-only (0600), then rename.
enum OwnerOnlyFile {
    static func write(_ data: Data, to target: URL) throws {
        let temporary = target.deletingLastPathComponent()
            .appendingPathComponent("." + target.lastPathComponent + "." + UUID().uuidString + ".tmp")
        let descriptor = open(temporary.path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0o600)
        guard descriptor >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        do {
            try handle.write(contentsOf: data)
            try handle.synchronize()
            try handle.close()
            guard rename(temporary.path, target.path) == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        } catch {
            try? FileManager.default.removeItem(at: temporary)
            throw error
        }
    }
}

/// Reconnect delays for one host: 15 seconds, doubling each failure, capped at five minutes.
struct ReconnectBackoff: Equatable {
    static let first: TimeInterval = 15
    static let cap: TimeInterval = 300
    private(set) var failures = 0

    mutating func nextDelay() -> TimeInterval {
        let delay = min(Self.first * pow(2, Double(min(failures, 16))), Self.cap)
        failures += 1
        return delay
    }

    mutating func reset() { failures = 0 }
}

/// Schedules automatic reconnects. The clock and the timer are injected so tests never wait.
@MainActor
final class PeerReconnector {
    typealias Schedule = @MainActor (TimeInterval, @escaping @MainActor () -> Void) -> (@MainActor () -> Void)
    struct Pending {
        let at: Date
        let attempt: Int
        let cancel: @MainActor () -> Void
    }

    private let now: () -> Date
    private let schedule: Schedule
    private var backoffs: [String: ReconnectBackoff] = [:]
    private var pending: [String: Pending] = [:]

    init(now: @escaping () -> Date = Date.init, schedule: @escaping Schedule = PeerReconnector.sleep) {
        self.now = now
        self.schedule = schedule
    }

    /// Records a lost connection and schedules `retry` after the next delay. Returns that delay.
    @discardableResult
    func failed(_ id: String, retry: @escaping @MainActor () -> Void) -> TimeInterval {
        cancel(id)
        var backoff = backoffs[id] ?? ReconnectBackoff()
        let delay = backoff.nextDelay()
        backoffs[id] = backoff
        let cancelTimer = schedule(delay) { [weak self] in
            self?.pending[id] = nil
            retry()
        }
        pending[id] = Pending(at: now().addingTimeInterval(delay), attempt: backoff.failures, cancel: cancelTimer)
        return delay
    }

    /// A fresh snapshot arrived: the next failure starts again at 15 seconds.
    func connected(_ id: String) {
        cancel(id)
        backoffs[id] = nil
    }

    /// Stops automatic reconnects for this host until the next failure is recorded.
    func forget(_ id: String) {
        cancel(id)
        backoffs[id] = nil
    }

    func cancel(_ id: String) { pending.removeValue(forKey: id)?.cancel() }

    func isWaiting(_ id: String) -> Bool { pending[id] != nil }

    /// Seconds until the scheduled reconnect, and which attempt it will be.
    func retry(_ id: String) -> (seconds: Int, attempt: Int)? {
        guard let entry = pending[id] else { return nil }
        return (max(0, Int(entry.at.timeIntervalSince(now()).rounded(.up))), entry.attempt)
    }

    static func sleep(_ delay: TimeInterval, _ action: @escaping @MainActor () -> Void) -> (@MainActor () -> Void) {
        let task = Task { @MainActor in
            try? await Task.sleep(for: .seconds(delay))
            if !Task.isCancelled { action() }
        }
        return { task.cancel() }
    }
}

/// One answer from `fleet-peer.py`: the first word of the last output line, then the plain-language reason.
struct PeerCommandResult: Equatable, Sendable {
    let code: String
    let reason: String

    static let unconfirmed = PeerCommandResult(code: "UNCONFIRMED", reason: "")
    static let notInstalled = PeerCommandResult(code: "NOT_INSTALLED", reason: "")

    static func parse(_ output: String) -> PeerCommandResult {
        guard let line = output.split(whereSeparator: \.isNewline).last(where: {
            !$0.trimmingCharacters(in: .whitespaces).isEmpty
        }) else { return .unconfirmed }
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        let parts = trimmed.split(separator: " ", maxSplits: 1)
        let code = String(parts[0])
        // Say codes are upper case (DELIVERED); push-update codes are lower case (prompted, failed:<reason>).
        guard code.range(of: #"^(?:[A-Z][A-Z_]+|[a-z][a-z_]+(?::[A-Za-z0-9_.-]{1,64})?)$"#, options: .regularExpression) != nil else {
            return .unconfirmed
        }
        let reason = parts.count > 1 ? String(parts[1].prefix(300)) : ""
        return PeerCommandResult(code: code, reason: reason)
    }

    var bridgeValue: [String: String] { ["code": code, "text": reason] }
}

/// Runs `fleet-peer.py` with the text on stdin. No answer within the time limit counts as UNCONFIRMED.
enum PeerCommand {
    static let timeout: TimeInterval = 60

    static func timeLimit(for arguments: [String]) -> TimeInterval {
        arguments.first == "push-update" ? 190 : timeout
    }

    /// One child process and its collected stdout. Process and pipes are touched only through this box.
    private final class Job: @unchecked Sendable {
        let process = Process()
        let stdout = Pipe()
        let stdin = Pipe()
        private let lock = NSLock()
        private var data = Data()
        private var finished = false

        func append(_ chunk: Data) { lock.withLock { data.append(chunk) } }
        /// The first caller wins; later callers get nil.
        func finish() -> Data? {
            lock.withLock {
                guard !finished else { return nil }
                finished = true
                stdout.fileHandleForReading.readabilityHandler = nil
                return data
            }
        }
    }

    static func run(script: URL, arguments: [String], input: String?, fleetHome: URL,
                    python: URL = URL(fileURLWithPath: "/usr/bin/python3"),
                    timeout: TimeInterval? = nil,
                    exitCodes: [String: Int32]? = nil) async -> PeerCommandResult {
        let reply = await exchange(script: script, arguments: arguments, input: input, fleetHome: fleetHome,
                                   python: python, timeout: timeout ?? timeLimit(for: arguments))
        switch reply.output {
        case .notInstalled: return .notInstalled
        case .timedOut: return .unconfirmed
        case .finished(let data):
            let result = PeerCommandResult.parse(String(decoding: data, as: UTF8.self))
            if let exitCodes, exitCodes[result.code] != reply.status { return .unconfirmed }
            return result
        }
    }

    enum Output: Equatable, Sendable {
        case notInstalled
        case timedOut
        case finished(Data)
    }

    /// Runs a helper script and returns everything it printed on stdout.
    static func output(script: URL, arguments: [String], input: String?, fleetHome: URL,
                       python: URL = URL(fileURLWithPath: "/usr/bin/python3"),
                       timeout: TimeInterval = PeerCommand.timeout) async -> Output {
        await exchange(script: script, arguments: arguments, input: input, fleetHome: fleetHome,
                       python: python, timeout: timeout).output
    }

    /// Like `output`, plus the exit status when the helper finished on its own (nil otherwise).
    static func exchange(script: URL, arguments: [String], input: String?, fleetHome: URL,
                         python: URL = URL(fileURLWithPath: "/usr/bin/python3"),
                         timeout: TimeInterval = PeerCommand.timeout) async -> (output: Output, status: Int32?) {
        guard FileManager.default.isReadableFile(atPath: script.path) else { return (.notInstalled, nil) }
        return await withCheckedContinuation { (continuation: CheckedContinuation<(output: Output, status: Int32?), Never>) in
            let job = Job()
            job.process.executableURL = python
            job.process.arguments = [script.path] + arguments
            var environment = FleetEnv.childEnvironment
            environment["FLEET_HOME"] = fleetHome.path
            job.process.environment = environment
            job.process.standardInput = job.stdin
            job.process.standardOutput = job.stdout
            job.process.standardError = FileHandle.nullDevice
            job.stdout.fileHandleForReading.readabilityHandler = { handle in
                let chunk = handle.availableData
                if !chunk.isEmpty { job.append(chunk) }
            }
            job.process.terminationHandler = { process in
                let status = process.terminationStatus
                // Let the last buffered bytes arrive; a helper that keeps stdout open must not hold the answer.
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.2) {
                    if let data = job.finish() { continuation.resume(returning: (.finished(data), status)) }
                }
            }
            do { try job.process.run() } catch {
                _ = job.finish()
                continuation.resume(returning: (.notInstalled, nil))
                return
            }
            if let input { try? job.stdin.fileHandleForWriting.write(contentsOf: Data(input.utf8)) }
            try? job.stdin.fileHandleForWriting.close()
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
                guard job.finish() != nil else { return }
                if job.process.isRunning { job.process.terminate() }
                continuation.resume(returning: (.timedOut, nil))
            }
        }
    }
}

/// Reads the newest exchange rows for one host from `$FLEET_HOME/peers/log.jsonl`.
/// Only the fields the card shows leave this reader: no request ids and no fingerprints.
enum PeerLog {
    static let limit = 20
    static let directions: Set<String> = ["out", "in", "report_in", "report_out", "push"]
    private static let tailBytes = 512 * 1024

    static func url(fleetHome: URL) -> URL { fleetHome.appendingPathComponent("peers/log.jsonl") }

    static func recent(peerID: String, fleetHome: URL, limit: Int = PeerLog.limit) -> [[String: String]] {
        guard let handle = try? FileHandle(forReadingFrom: url(fleetHome: fleetHome)) else { return [] }
        defer { try? handle.close() }
        guard let size = try? handle.seekToEnd() else { return [] }
        let start = size > UInt64(tailBytes) ? size - UInt64(tailBytes) : 0
        guard (try? handle.seek(toOffset: start)) != nil, let data = try? handle.readToEnd() else { return [] }
        var lines = data.split(separator: 10, omittingEmptySubsequences: true)
        if start > 0, !lines.isEmpty { lines.removeFirst() }
        var rows: [[String: String]] = []
        for line in lines.reversed() {
            guard rows.count < limit,
                  let value = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                  value["peer_id"] as? String == peerID,
                  let direction = value["dir"] as? String, directions.contains(direction) else { continue }
            let code = (value["code"] as? String).map { String($0.prefix(80)) } ?? ""
            var row = [
                "ts": (value["ts"] as? String).map { String($0.prefix(40)) } ?? "",
                "dir": direction,
                "code": code,
                "preview": (value["preview"] as? String).map { String($0.prefix(80)) } ?? "",
            ]
            if direction == "push" { row["app_version"] = UpdateVersion.publicVersion(value["app_version"] as? String) }
            rows.append(row)
        }
        return rows
    }
}

/// 本机发布清单中的构建号及可选的对外版本。
struct ReleaseBuild {
    let build: String
    let version: String?

    static func read(_ manifest: URL) -> ReleaseBuild? {
        guard let data = try? Data(contentsOf: manifest),
              let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        let version = UpdateVersion.publicVersion(value["version"] as? String)
        if let number = value["build"] as? Int, number > 0 { return Self(build: String(number), version: version) }
        if let text = value["build"] as? String, text.range(of: #"^[0-9]{1,9}$"#, options: .regularExpression) != nil {
            return Self(build: text, version: version)
        }
        return nil
    }
}
