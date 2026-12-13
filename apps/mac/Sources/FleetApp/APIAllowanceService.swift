import Darwin
import FleetCore
import Foundation

struct APIAllowanceSnapshot: Decodable, Sendable {
    struct Profile: Decodable, Sendable {
        let key: String
        let enabled, manual, stopped, recovery, connected, legacy: Bool
        let stage_error: String?
        let start, reset, valid_until, limit_usd, opening_usd: String
        let used, held, remaining: String?
    }

    let profiles: [String: Profile]?
    let ultra: Bool?
    let error: String?
    let applied: Bool?
    let refresh_error: String?
}

struct APIAllowanceClient: Sendable {
    enum Action: String, Sendable {
        case status, put, clear, save, enable, disable
    }

    let home: String
    let fleet: URL
    let scripts: URL

    // 只传递本机路径和运行环境。凭据不进入参数、环境、看板及日志。
    var environment: [String: String] {
        var env = ["HOME": home, "FLEET_HOME": fleet.path, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                   "LANG": "en_US.UTF-8", "TZ": "Asia/Singapore"]
        for name in ["TMPDIR", "FLEET_TEST_ISOLATED", "TMUX_TMPDIR", "FLEET_TMUX_SOCKET"] {
            env[name] = ProcessInfo.processInfo.environment[name]
        }
        return env
    }

    func process(_ script: String, _ arguments: [String], input: Pipe, output: Pipe) -> Process {
        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        child.arguments = ["-I", "-B", scripts.appendingPathComponent("usage/" + script).path] + arguments
        child.environment = environment
        child.standardInput = input
        child.standardOutput = output
        child.standardError = FileHandle.nullDevice
        let writer = input.fileHandleForWriting.fileDescriptor
        _ = fcntl(writer, F_SETFD, FD_CLOEXEC)
        _ = fcntl(writer, F_SETNOSIGPIPE, 1)
        return child
    }

    func execute(_ action: Action, profile: String?, payload: Data) throws -> APIAllowanceSnapshot {
        let input = Pipe(), output = Pipe()
        let arguments = [action.rawValue] + (profile.map { [$0] } ?? [])
        let child = process("api_settings.py", arguments, input: input, output: output)
        try child.run()
        let writer = input.fileHandleForWriting
        do {
            defer { try? writer.close() }
            try writer.write(contentsOf: payload)
        }
        let response = try output.fileHandleForReading.readToEnd() ?? Data()
        child.waitUntilExit()
        guard child.terminationStatus == 0 else { throw CocoaError(.fileReadUnknown) }
        return try JSONDecoder().decode(APIAllowanceSnapshot.self, from: response)
    }
}

/// 生命周期跟随真实舰队。只有自己启动的子进程持有控制管道，不按端口或进程名停服务。
@MainActor
final class APIAllowanceService {
    enum Gateway { case off, starting, running, retrying, portBusy, invalidConfiguration }
    let client: APIAllowanceClient
    private(set) var snapshot: APIAllowanceSnapshot?
    private(set) var busy = false
    private(set) var gateway = Gateway.off
    private(set) var process: Process?
    private var control: FileHandle?
    private var awaitingStatus: Process?
    private var retry: Task<Void, Never>?
    private var refreshRetry: Task<Void, Never>?
    private var refreshDelay = 1
    var refreshPending: Bool { refreshRetry != nil }
    private var failures = 0
    private var closed = false
    var changed: (() -> Void)?

    init(client: APIAllowanceClient) {
        self.client = client
    }

    func start() {
        let file = URL(fileURLWithPath: client.home).appendingPathComponent(".config/starfix/api-allowance.json")
        if FileManager.default.fileExists(atPath: file.path) { refresh() }
    }

    func refresh() {
        guard !busy, !closed else { return }
        Task { await request(.status) }
    }

    @discardableResult
    func request(_ action: APIAllowanceClient.Action, profile: String? = nil, payload: Data = Data()) async -> String? {
        guard !busy, !closed else { return "busy" }
        guard payload.count <= 4096 else { return action == .put ? "key" : "config" }
        let verifying = action == .status ? awaitingStatus : nil
        if verifying != nil { awaitingStatus = nil }
        busy = true
        changed?()
        defer {
            busy = false
            changed?()
            if awaitingStatus != nil && !refreshPending { refresh() }
        }
        let reply = await Task.detached(priority: .userInitiated) { [client] in
            try? client.execute(action, profile: profile, payload: payload)
        }.value
        guard !closed else { return "unavailable" }
        if let reply, let profiles = reply.profiles {
            cancelRefreshRetry()
            snapshot = reply
            if profiles.values.contains(where: { $0.enabled }) {
                if let verifying, process === verifying, verifying.isRunning {
                    gateway = .running
                    failures = 0
                }
                if process == nil && retry == nil { launch() }
            } else {
                stopGateway()
            }
            return nil
        }
        // 写入已完成时，只补读状态。锁忙不能当成停用，也不能重放写操作。
        if reply?.error == "busy" || (reply?.applied == true && reply?.refresh_error != nil) {
            if let verifying, process === verifying { awaitingStatus = verifying }
            scheduleRefreshRetry()
            return reply?.error
        }
        if action == .status {
            snapshot = reply
            stopGateway()
        }
        return reply?.error ?? "unavailable"
    }

    private func scheduleRefreshRetry() {
        guard !closed, refreshRetry == nil else { return }
        let delay = refreshDelay
        refreshDelay = min(60, delay * 4)
        refreshRetry = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            guard let self, !self.closed, !Task.isCancelled else { return }
            self.refreshRetry = nil
            if self.busy { self.scheduleRefreshRetry() } else { await self.request(.status) }
        }
    }

    private func cancelRefreshRetry() {
        refreshRetry?.cancel()
        refreshRetry = nil
        refreshDelay = 1
    }

    private func launch() {
        guard !closed, process == nil else { return }
        let input = Pipe(), output = Pipe()
        let child = client.process("api_proxy.py", ["--managed"], input: input, output: output)
        child.terminationHandler = { [weak self] job in
            Task { @MainActor in
                guard let self, self.process === job else { return }
                self.process = nil
                self.awaitingStatus = nil
                try? self.control?.close()
                self.control = nil
                let status = job.terminationReason == .exit ? job.terminationStatus : -1
                switch status {
                case 2: self.scheduleRetry(.portBusy)
                case 3: self.scheduleRetry(.invalidConfiguration)
                default: self.scheduleRetry()
                }
            }
        }
        do {
            try child.run()
        } catch {
            scheduleRetry()
            return
        }
        process = child
        control = input.fileHandleForWriting
        gateway = .starting
        changed?()
        Task { [weak self] in
            let result = await Task.detached {
                try? output.fileHandleForReading.read(upToCount: 6)
            }.value
            guard let self, self.process === child, result == Data("READY\n".utf8), child.isRunning else { return }
            // 开账时的状态早于端口绑定。收到就绪信号后再读一次真实派单状态。
            self.awaitingStatus = child
            self.refresh()
        }
    }

    private func scheduleRetry(_ reason: Gateway = .retrying) {
        guard !closed else { return }
        gateway = reason
        let delay = min(60, 3 << failures)
        failures = min(failures + 1, 5)
        retry = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            guard let self, !self.closed else { return }
            self.retry = nil
            // 重拉前重新核对开关，避免停用后复活。
            if self.busy { self.scheduleRetry(reason) } else { await self.request(.status) }
        }
        changed?()
    }

    private func stopGateway() {
        cancelRefreshRetry()
        retry?.cancel()
        retry = nil
        failures = 0
        process = nil
        awaitingStatus = nil
        try? control?.close()
        control = nil
        gateway = .off
    }

    func shutdown() {
        closed = true
        stopGateway()
        changed = nil
    }
}
