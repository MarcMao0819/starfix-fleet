import Darwin
import Foundation
import CryptoKit
import Security

public enum BoardServerError: Error, Equatable, CustomStringConvertible, Sendable {
    case missingCaptain
    case noAvailablePort(Int)
    case startTimeout(Int)

    public var description: String {
        switch self {
        case .missingCaptain:
            return "舰队里没有舰长。"
        case .noAvailablePort(let base):
            return "从端口 \(base) 起连续 20 个端口都无法绑定，看板服务没能启动。"
        case .startTimeout(let port):
            return "看板服务在端口 \(port) 启动超时（10 秒内未返回有效看板数据）。"
        }
    }
}

public final class BoardServer: @unchecked Sendable {
    private let env: FleetEnv
    private let session: URLSession
    private let managementSession: URLSession
    private let openedAt = Date().timeIntervalSince1970
    private let lock = NSLock()
    private var ownedProcess: Process?
    /// Set and cleared together with `ownedProcess`. Memory only.
    private var boardOwner: BoardOwner?
    private var flight: Task<URL, Error>?
    private var generation = 0
    private var serving = false
    private var recentRestarts: [Date] = []
    private var errorPipe: Pipe?
    private var errorReader: FileHandle?
    private var errorSink: BoardErrorSink?

    private var verifiedInstance: BoardInstance?
    private var rejectedPort: Int?
    private var mayRediscover = false

    private struct Identity: Decodable {
        let service: String
        let home: String
        let instance: String
        let pid: Int32
    }

    private final class LocalOnly: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                        completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }

    public convenience init(_ env: FleetEnv) {
        self.init(env, configuration: .ephemeral)
    }

    init(_ env: FleetEnv, configuration: URLSessionConfiguration) {
        self.env = env
        configuration.connectionProxyDictionary = [:]
        configuration.timeoutIntervalForRequest = 2.0
        configuration.timeoutIntervalForResource = 3.0
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: configuration, delegate: LocalOnly(), delegateQueue: nil)
        let management = configuration.copy() as! URLSessionConfiguration
        management.timeoutIntervalForResource = 15
        management.urlCredentialStorage = nil
        management.httpShouldSetCookies = false
        management.urlCache = nil
        managementSession = URLSession(configuration: management, delegate: LocalOnly(), delegateQueue: nil)
    }

    deinit {
        managementSession.invalidateAndCancel()
        session.invalidateAndCancel()
        stop()
    }

    public func ensureRunning() async throws -> URL {
        let task = lock.withLock {
            if let flight { return flight }
            let ticket = generation
            let task = Task {
                defer { lock.withLock { if generation == ticket { flight = nil } } }
                return try await startOrAttach()
            }
            flight = task
            return task
        }
        return try await task.value
    }

    private func startOrAttach() async throws -> URL {
        try Task.checkCancellation()
        let table = FleetTable.read(env)
        guard !table.leads.isEmpty else {
            FleetLog.error(FleetLog.board, "看板服务没能启动：舰队里没有舰长。")
            throw BoardServerError.missingCaptain
        }
        // Coordinate distinct Fleet instances that point at the same directory.
        let lockPath = env.fleetHome.appendingPathComponent(".fleet-board-start.lock").path
        let fd = open(lockPath, O_RDWR | O_CREAT | O_CLOEXEC, 0o600)
        guard fd >= 0 else {
            FleetLog.error(FleetLog.board, "看板服务没能启动：启动锁打不开")
            throw POSIXError(.EIO)
        }
        defer { close(fd) }
        while flock(fd, LOCK_EX | LOCK_NB) != 0 {
            guard errno == EWOULDBLOCK else {
                FleetLog.error(FleetLog.board, "看板服务没能启动：启动锁打不开")
                throw POSIXError(.EIO)
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        try Task.checkCancellation()
        let owner = lock.withLock { ownedProcess }
        if let url = await verifiedURL(ownerPID: owner?.isRunning == true ? owner?.processIdentifier : nil) {
            try Task.checkCancellation()
            return url
        }
        if let owner, owner.isRunning {
            throw BoardServerError.startTimeout(env.boardPort)
        }

        let serverScript = env.scriptsDir.appendingPathComponent("fleet-board/server.py").path
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        var args = ["python3", serverScript, "--parent-pid", "\(getpid())"]
        if env.boardDemo { args.append("--demo") }
        proc.arguments = args
        var childEnv = env.scriptEnvironment
        childEnv["FLEET_BOARD_PORT"] = String(env.boardPort)
        childEnv["FLEET_OPENED_AT"] = String(openedAt)
        childEnv["PYTHONUNBUFFERED"] = "1"
        // Only a switch. The owner token itself travels on standard input (contract SEC-TOKEN-A).
        childEnv["FLEET_OWNER_STDIN"] = "1"
        proc.environment = childEnv
        let ownerInput = Pipe()
        proc.standardInput = ownerInput
        _ = fcntl(ownerInput.fileHandleForWriting.fileDescriptor, F_SETFD, FD_CLOEXEC)
        attachErrorLog(to: proc)
        proc.terminationHandler = { [weak self] proc in
            self?.noteExit(proc)
        }
        let token = try Self.makeOwnerToken()
        try lock.withLock {
            try Task.checkCancellation()
            try proc.run()
            ownedProcess = proc
            boardOwner = BoardOwner(pid: proc.processIdentifier, token: token)
        }
        do {
            try Self.handOver(token, to: ownerInput.fileHandleForWriting)
        } catch {
            lock.withLock {
                guard ownedProcess === proc else { return }
                invalidateLocked()
                ownedProcess = nil
                boardOwner = nil
            }
            Self.terminate(proc)
            FleetLog.error(FleetLog.board, "看板服务没能启动：令牌没交到看板")
            throw error
        }

        // The same Python process tries each bind and publishes the port it actually owns.
        let deadline = ContinuousClock.now.advanced(by: .seconds(10))
        while proc.isRunning && ContinuousClock.now < deadline {
            try Task.checkCancellation()
            if let url = await verifiedURL(ownerPID: proc.processIdentifier) {
                try Task.checkCancellation()
                let ready = lock.withLock {
                    guard ownedProcess === proc, proc.isRunning else { return false }
                    serving = true
                    recentRestarts.removeAll()
                    return true
                }
                if ready { return url }
                break
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        try Task.checkCancellation()
        let timedOut = lock.withLock { () -> Bool in
            guard ownedProcess === proc, proc.isRunning else { return false }
            invalidateLocked()
            ownedProcess = nil
            boardOwner = nil
            return true
        }
        if timedOut {
            Self.terminate(proc)
            FleetLog.error(FleetLog.board, "看板服务没能启动：超时")
            throw BoardServerError.startTimeout(env.boardPort)
        }
        let code = proc.isRunning ? -1 : Int(proc.terminationStatus)
        FleetLog.error(FleetLog.board, code < 0
            ? "看板服务没能启动：没有可用端口"
            : "看板服务没能启动：进程退出 code=\(code)")
        throw BoardServerError.noAvailablePort(env.boardPort)
    }

    public func stop() {
        let proc: Process? = lock.withLock {
            invalidateLocked()
            generation += 1
            flight?.cancel()
            flight = nil
            serving = false
            let proc = ownedProcess
            ownedProcess = nil
            boardOwner = nil
            return proc
        }
        if let proc { Self.terminate(proc) }
        detachErrorLog()
    }

    private func noteExit(_ proc: Process) {
        let code = proc.terminationStatus
        let decision = lock.withLock { () -> (restart: Bool, ticket: Int)? in
            guard ownedProcess === proc else { return nil }
            ownedProcess = nil
            boardOwner = nil
            invalidateLocked()
            guard serving else { return nil }
            serving = false
            let now = Date()
            recentRestarts.removeAll { now.timeIntervalSince($0) >= 60 }
            let restart = recentRestarts.count < 3
            if restart { recentRestarts.append(now) }
            return (restart, generation)
        }
        guard let decision else { return }
        if decision.restart {
            FleetLog.error(FleetLog.board, "看板进程退出 code=\(code)，正在重新拉起")
            let ticket = decision.ticket
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(1))
                guard let self else { return }
                let current = self.lock.withLock { self.generation }
                guard current == ticket else { return }
                _ = try? await self.ensureRunning()
            }
        } else {
            FleetLog.error(FleetLog.board, "看板进程退出 code=\(code)")
        }
    }

    /// stdout 照旧丢掉。stderr 进管道，整段 traceback 落盘；直接把文件描述符交给子进程的话，轮转后它还是写着旧文件。
    private func attachErrorLog(to proc: Process) {
        detachErrorLog()
        proc.standardOutput = FileHandle.nullDevice
        let sink = BoardErrorSink(directory: BoardErrorLog.directory())
        guard sink.open() else {
            proc.standardError = FileHandle.nullDevice
            return
        }
        let pipe = Pipe()
        proc.standardError = pipe
        let reader = pipe.fileHandleForReading
        _ = fcntl(reader.fileDescriptor, F_SETFD, FD_CLOEXEC)
        reader.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                sink.close()
                return
            }
            sink.write(data)
        }
        errorPipe = pipe
        errorReader = reader
        errorSink = sink
    }

    private func detachErrorLog() {
        errorReader?.readabilityHandler = nil
        errorSink?.close()
        errorReader = nil
        errorSink = nil
        errorPipe = nil
    }

    /// 256 random bits as exactly 64 lowercase hexadecimal digits.
    static func makeOwnerToken() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw POSIXError(.EIO)
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    /// Writes the token and one newline (65 bytes), then closes the write end. A board that already
    /// exited makes this throw instead of raising SIGPIPE.
    static func handOver(_ token: String, to input: FileHandle) throws {
        defer { try? input.close() }
        _ = fcntl(input.fileDescriptor, F_SETNOSIGPIPE, 1)
        try input.write(contentsOf: Data((token + "\n").utf8))
    }

    private static func terminate(_ proc: Process) {
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(1.0)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
            proc.waitUntilExit()
        }
    }

    private func verifiedURL(ownerPID: Int32?, expectedPort: Int? = nil) async -> URL? {
        let file = env.fleetHome.appendingPathComponent(".fleet-board.json")
        let ticket = lock.withLock { generation }
        var accepted = false
        defer {
            if !accepted, expectedPort == nil { lock.withLock { if generation == ticket { invalidateLocked() } } }
        }
        guard let data = BoardInstance.read(file, diagnose: Self.recordDiagnostic),
              let record = try? JSONDecoder().decode(BoardInstance.self, from: data),
              expectedPort == nil || record.port == expectedPort,
              (1...65535).contains(record.port), !DemoPorts.protectedRange.contains(record.port),
              env.boardPort == 0 || (record.port >= env.boardPort && record.port - env.boardPort < 20),
              ownerPID == nil || record.pid == ownerPID,
              let url = URL(string: "http://127.0.0.1:\(record.port)") else { return nil }
        guard await liveIdentity(record, base: url) else { return nil }
        accepted = lock.withLock {
            guard generation == ticket, !Task.isCancelled else { return false }
            if let ownerPID {
                guard let proc = ownedProcess, proc.isRunning, proc.processIdentifier == ownerPID else { return false }
            }
            if let expectedPort {
                guard (mayRediscover && rejectedPort == expectedPort) || verifiedInstance == record else { return false }
            }
            verifiedInstance = record
            mayRediscover = false
            rejectedPort = nil
            return true
        }
        return accepted ? url : nil
    }

    // Call under lock. Keep refusing this port until discovery authenticates it again.
    private func invalidateLocked(retry: Bool = false) {
        mayRediscover = retry
        if let verifiedInstance { rejectedPort = verifiedInstance.port }
        verifiedInstance = nil
    }

    private func liveIdentity(_ record: BoardInstance, base: URL) async -> Bool {
        guard record.pid > 0, kill(record.pid, 0) == 0,
              let origin = URLComponents(url: base, resolvingAgainstBaseURL: false),
              let path = realpath(env.fleetHome.path, nil) else { return false }
        defer { free(path) }
        let home = SHA256.hash(data: Data(bytes: path, count: strlen(path))).map { String(format: "%02x", $0) }.joined()
        var probe = origin
        probe.path = "/api/identity"
        probe.query = nil
        guard let url = probe.url,
              let (body, response) = try? await Self.readLimited(URLRequest(url: url), using: session, limit: 16 * 1024),
              response.statusCode == 200,
              let reply = try? JSONDecoder().decode(Identity.self, from: body) else { return false }
        return reply.service == "fleet-board-v1" && reply.home == home && reply.instance == record.instance &&
            reply.pid == record.pid && kill(record.pid, 0) == 0
    }

    private static func readLimited(_ request: URLRequest, using session: URLSession, limit: Int) async throws -> (Data, HTTPURLResponse) {
        let (bytes, response) = try await session.bytes(for: request)
        guard let http = response as? HTTPURLResponse, response.expectedContentLength <= Int64(limit) else {
            bytes.task.cancel()
            throw URLError(.badServerResponse)
        }
        var data = Data()
        for try await byte in bytes {
            guard data.count < limit else {
                bytes.task.cancel()
                throw URLError(.dataLengthExceedsMaximum)
            }
            data.append(byte)
        }
        return (data, http)
    }

    private static func recordDiagnostic(_ text: String) {
        FleetLog.error(FleetLog.board, text)
    }

    /// Shared transport for locally managed board operations. Never follows redirects.
    public func managementRequest(method: String, url: URL, body: Data?) async throws -> BoardManagementReply {
        guard BoardManagement.allowed(method, url: url), (method == "POST") == (body != nil) else {
            return BoardManagementReply(status: 403)
        }
        let demoMarker = env.fleetHome.appendingPathComponent(DemoMarker.fileName)
        let readOnly = env.boardDemo || FileManager.default.fileExists(atPath: demoMarker.path)
        let isDismissal = url.path == "/api/delivery-dismiss"
        let isRoomImage = url.path == "/api/owner-room/file"
        let isRoom = isRoomImage || url.path == "/api/owner-room/log"
        if readOnly && isDismissal {
            return BoardManagementReply(status: 403, data: Data(#"{"error":"demo_read_only"}"#.utf8))
        }
        var request = URLRequest(url: url)
        // The board can wait twelve seconds for the sender lock before replying with 503.
        request.timeoutInterval = isDismissal ? managementSession.configuration.timeoutIntervalForResource : 12
        request.httpMethod = method
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (current, rejected, retry, ownerPID, owner) = lock.withLock {
            (verifiedInstance, rejectedPort, mayRediscover, ownedProcess?.processIdentifier, boardOwner)
        }
        var identity = current
        if let rejected, url.port == rejected {
            guard retry, url.host == "127.0.0.1",
                  await verifiedURL(ownerPID: ownerPID, expectedPort: rejected) != nil,
                  let restored = lock.withLock({ verifiedInstance }), restored.isOrigin(of: url) else {
                return BoardManagementReply(status: 403)
            }
            identity = restored
        }
        var proof: String?
        let local = identity.flatMap { $0.isOrigin(of: url) && !readOnly ? $0 : nil }
        do {
            if let local {
                guard await liveIdentity(local, base: url) else { throw URLError(.userAuthenticationRequired) }
                proof = try local.proof(for: url, file: env.fleetHome.appendingPathComponent(".fleet-board.json"),
                                        demo: readOnly, owner: owner, diagnose: Self.recordDiagnostic)
                guard lock.withLock({ verifiedInstance == local }), kill(local.pid, 0) == 0 else {
                    throw URLError(.userAuthenticationRequired)
                }
                if let proof { request.setValue(proof, forHTTPHeaderField: "X-Starfix-Owner") }
            }
            // A verified board that another window started: this app holds no token for it.
            let foreign = local != nil && proof == nil
            // Only a verified local owner response may create a dismissal receipt.
            if isDismissal && proof == nil { return foreign ? .notBoardOwner : BoardManagementReply(status: 403) }
            if isRoom && proof == nil { return foreign ? .notBoardOwner : BoardManagementReply(status: 403) }
            let limit = isRoomImage ? BoardManagementReply.maximumImageBytes : BoardManagementReply.maximumBytes
            let (data, response) = try await Self.readLimited(request, using: managementSession, limit: limit)
            if isRoomImage {
                return BoardManagementReply(imageStatus: response.statusCode, data: data, contentType: response.value(forHTTPHeaderField: "Content-Type"))
            }
            if foreign && response.statusCode == 403 { return .notBoardOwner }
            return BoardManagementReply(status: response.statusCode, data: data, proof: proof)
        } catch {
            if let local {
                lock.withLock { if verifiedInstance == local { invalidateLocked(retry: true) } }
            }
            throw error
        }
    }

    public static func isLoopbackFree(_ port: Int) -> Bool {
        canBindLoopback(port: port)
    }

    static func canBindLoopback(port: Int) -> Bool {
        guard (0...65535).contains(port), !DemoPorts.protectedRange.contains(port) else { return false }
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = UInt16(port).bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")

        let res = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockPtr in
                Darwin.bind(fd, sockPtr, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return res == 0
    }
}
