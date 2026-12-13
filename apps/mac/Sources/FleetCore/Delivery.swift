import CoreFoundation
import Darwin
import Foundation

public enum DeliveryResult: Equatable, Sendable {
    case delivered
    case busy
    case queued
    case locallyQueued
    case targetStateUnknown
    case targetInteractive
    case pasteNotVerified
    case foldedDraftPresent
    case messageTooLarge
    case draftPresent
    case slashRejected
    case sessionGone
    case sessionMismatch
    case cursorTurn
    case unconfirmed
    case failed(String)

    public var isQueued: Bool { self == .queued || self == .locallyQueued }
}

public struct SessionSwitch: Sendable {
    private enum Change: Sendable {
        case setting(Delivery.SessionSetting)
        case handoff(Bool)
        case percent(Int?)
        case teamPercent(Int?)
        case secretary
    }

    private let key: String
    private let change: Change

    public init?(type: String, body: [String: Any]) {
        if type == "setTeamHandoffPercent" {
            if let key = body["key"] as? String, !key.isEmpty { return nil }
            guard case let percent? = Self.handoffPercent(body["percent"]) else { return nil }
            self.key = ""
            change = .teamPercent(percent)
            return
        }
        guard let key = body["key"] as? String, !key.isEmpty else { return nil }
        self.key = key
        switch type {
        case "setModel", "setEffort":
            let setting: Delivery.SessionSetting = type == "setModel" ? .model : .effort
            guard let value = body[setting.rawValue] as? String, !value.isEmpty else { return nil }
            // Claude's interactive commands save model and effort as defaults for new sessions.
            change = .setting(setting)
        case "setAutoHandoff":
            guard let value = body["on"] as? NSNumber, CFGetTypeID(value) == CFBooleanGetTypeID() else { return nil }
            change = .handoff(value.boolValue)
        case "setHandoffPercent":
            guard case let percent? = Self.handoffPercent(body["percent"]) else { return nil }
            change = .percent(percent)
        case "setRole":
            guard body["role"] as? String == "secretary" else { return nil }
            change = .secretary
        default:
            return nil
        }
    }

    /// Outer `nil` means the field is invalid. `.some(nil)` clears it. Only integers from 10 to 95 are kept.
    private static func handoffPercent(_ value: Any?) -> Int?? {
        if value is NSNull {
            let clear: Int? = nil
            return Optional(clear)
        }
        guard let value else { return nil }
        let kind = type(of: value)
        if kind == Bool.self || kind == String.self || kind == Double.self || kind == Float.self {
            return nil
        }
        let int: Int
        if kind == Int.self, let exact = value as? Int {
            int = exact
        } else if let number = value as? NSNumber {
            if CFGetTypeID(number) == CFBooleanGetTypeID() { return nil }
            switch CFNumberGetType(number) {
            case .float32Type, .float64Type, .floatType, .doubleType, .cgFloatType:
                guard let exact = Int(exactly: number.doubleValue) else { return nil }
                int = exact
            default:
                int = number.intValue
            }
        } else {
            return nil
        }
        guard (10...95).contains(int) else { return nil }
        return Optional(Optional(int))
    }

    public func apply(_ env: FleetEnv) async -> DeliveryResult {
        switch change {
        case .setting(let setting):
            return Delivery.changeSessionSetting(env, key: key, setting: setting)
        case .handoff(let on):
            do {
                try await FleetMembers(env).setAutoHandoff(key, on: on)
                return .delivered
            } catch {
                return .failed(error.localizedDescription)
            }
        case .percent(let percent):
            do {
                try await FleetMembers(env).setHandoffPercent(key, percent: percent)
                return .delivered
            } catch {
                return .failed(error.localizedDescription)
            }
        case .teamPercent(let percent):
            do {
                try await FleetMembers(env).setTeamHandoffPercent(percent)
                return .delivered
            } catch {
                return .failed(error.localizedDescription)
            }
        case .secretary:
            do {
                try await FleetMembers(env).setRole(key, role: .secretary)
                return .delivered
            } catch {
                return .failed(error.localizedDescription)
            }
        }
    }
}

public enum Delivery {
    fileprivate enum SessionSetting: String, Sendable {
        case model
        case effort
    }

    fileprivate static func changeSessionSetting(_ env: FleetEnv, key: String, setting: SessionSetting) -> DeliveryResult {
        guard let recipient = FleetTable.read(env).members.first(where: { $0.key == key }) else {
            return .failed("目标不是已登记的成员：\(key)")
        }
        switch (recipient.vendor, setting) {
        case ("Claude", .model):
            return .failed("Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开")
        case ("Claude", .effort):
            return .failed("Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开")
        case ("Codex", _), ("Cursor", _):
            return .failed("要在它自己的窗口里用 /model 选")
        default:
            return .failed("这个成员暂不支持在这里切换会话设置")
        }
    }

    // The terminal script owns the row once launched. Validation and exec
    // failures have no child writer, so append their result here instead.
    private static func unstarted(_ env: FleetEnv, target: String, status: String,
                                  result: DeliveryResult) -> DeliveryResult {
        let override = env.scriptEnvironment["DISPATCH_LOG"] ?? ""
        let log = override.isEmpty ? env.fleetHome.appendingPathComponent("dispatch.log") : URL(fileURLWithPath: override)
        do {
            try FileManager.default.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
            let fd = Darwin.open(log.path, O_WRONLY | O_APPEND | O_CREAT, 0o644)
            guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
            let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
            let window = target.components(separatedBy: CharacterSet(charactersIn: "\t\r\n")).joined(separator: " ")
            let time = ISO8601DateFormatter().string(from: Date())
            try handle.write(contentsOf: Data("\(time)\t\(window)\tclient\t\(status)\n".utf8))
        } catch {
            NSLog("Fleet dispatch log: %@", error.localizedDescription)
        }
        return result
    }

    public static func missingRecipient(_ env: FleetEnv, key: String?) -> DeliveryResult {
        unstarted(env, target: key ?? "", status: "session-not-found",
                  result: .failed(key.map { "目标不是已登记的成员：\($0)" } ?? "舰队里没有舰长"))
    }

    public static func send(_ env: FleetEnv, key: String? = nil, text: String) async -> DeliveryResult {
        guard let recipient = recipient(env, key: key) else {
            return missingRecipient(env, key: key)
        }
        return await send(env, to: recipient, text: text)
    }

    public static func recipient(_ env: FleetEnv, key: String?) -> Member? {
        let table = FleetTable.read(env)
        if let key { return table.members.first { $0.key == key } }
        return table.mainCaptain
    }

    public static let defaultProcessTimeout: TimeInterval = 120.0
    public static let terminateGraceSeconds: TimeInterval = 2.1

    public static func configuredTimeout(from environment: [String: String]) -> TimeInterval {
        if let raw = environment["FLEET_DELIVERY_TIMEOUT"], let parsed = Double(raw), parsed.isFinite, parsed >= 0.05 {
            return parsed
        }
        let sendWait = max(0, Double(environment["FLEET_SEND_WAIT"] ?? "") ?? 30.0)
        let codexWait = max(0, Double(environment["FLEET_CODEX_WAIT"] ?? "") ?? 10.0)
        let lockWait = max(0, Double(environment["FLEET_SEND_LOCK_WAIT"] ?? "") ?? 45.0)
        return max(defaultProcessTimeout, sendWait + codexWait + lockWait + 25.0)
    }

    static func configureProcessGroup(_ proc: Process, executable: String, arguments: [String]) {
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [
            "-B", "-c",
            "import os, sys; os.setpgrp(); os.execvp(sys.argv[1], sys.argv[1:])",
            executable,
        ] + arguments
    }

    static func runBounded(_ proc: Process, output: Pipe, timeout: TimeInterval) throws -> (data: Data, timedOut: Bool) {
        try proc.run()
        let childPid = proc.processIdentifier
        let ownPgrp = getpgrp()
        let fd = output.fileHandleForReading.fileDescriptor
        try? output.fileHandleForWriting.close()
        let flags = fcntl(fd, F_GETFL)
        if flags >= 0 { _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK) }

        let deadline = Date().addingTimeInterval(max(0.05, timeout))
        var collected = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        var timedOut = false
        var eof = false

        while !eof {
            let remainingMs = Int32((deadline.timeIntervalSinceNow * 1000).rounded(.up))
            if remainingMs <= 0 {
                timedOut = true
                break
            }
            var pfd = pollfd(fd: fd, events: Int16(POLLIN | POLLHUP), revents: 0)
            let ready = Darwin.poll(&pfd, 1, min(remainingMs, 250))
            if ready > 0 {
                while true {
                    let count = buffer.withUnsafeMutableBytes { ptr in
                        Darwin.read(fd, ptr.baseAddress!, ptr.count)
                    }
                    if count > 0 {
                        collected.append(buffer, count: count)
                    } else if count == 0 {
                        eof = true
                        break
                    } else {
                        if errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR { break }
                        eof = true
                        break
                    }
                }
            } else if ready < 0 && errno != EINTR {
                break
            } else if !proc.isRunning {
                // Drain any final bytes after process exit.
                while true {
                    let count = buffer.withUnsafeMutableBytes { ptr in
                        Darwin.read(fd, ptr.baseAddress!, ptr.count)
                    }
                    if count > 0 { collected.append(buffer, count: count) } else { break }
                }
                break
            }
        }
        try? output.fileHandleForReading.close()

        if !timedOut {
            while proc.isRunning {
                if deadline.timeIntervalSinceNow <= 0 {
                    timedOut = true
                    break
                }
                Thread.sleep(forTimeInterval: 0.02)
            }
        }

        let targetPgid = childPid > 0 ? getpgid(childPid) : -1
        let isolatedGroup = targetPgid > 0 && targetPgid != ownPgrp
        if timedOut && proc.isRunning {
            if isolatedGroup {
                _ = Darwin.kill(-targetPgid, SIGTERM)
            } else {
                proc.terminate()
            }
            let grace = Date().addingTimeInterval(Self.terminateGraceSeconds)
            while proc.isRunning && grace.timeIntervalSinceNow > 0 {
                Thread.sleep(forTimeInterval: 0.02)
            }
            if proc.isRunning {
                if isolatedGroup {
                    _ = Darwin.kill(-targetPgid, SIGKILL)
                } else {
                    _ = Darwin.kill(childPid, SIGKILL)
                }
            }
        }
        proc.waitUntilExit()
        if timedOut && isolatedGroup {
            _ = Darwin.kill(-targetPgid, SIGKILL)
        }
        return (collected, timedOut)
    }

    static func reconcileTimedOutSend(env: FleetEnv, recipient: Member, desktop: Bool, requestID: String) -> DeliveryResult {
        guard !requestID.isEmpty,
              requestID.range(of: #"^[A-Za-z0-9._-]{1,80}$"#, options: .regularExpression) != nil else {
            return .unconfirmed
        }
        let queueFile = env.fleetHome.appendingPathComponent(".send-queue/\(requestID).json")
        if let raw = try? Data(contentsOf: queueFile),
           let row = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any],
           (row["id"] as? String) == requestID,
           let status = row["status"] as? String {
            switch status {
            case "delivered": return .delivered
            case "queued":
                return (row["local"] as? Bool) == true ? .locallyQueued : .queued
            case "deferred", "submitting":
                return .locallyQueued
            default:
                break
            }
        }
        if desktop, let sid = recipient.agentSession, !sid.isEmpty {
            for folder in [".codex-desktop-receipts", ".gemini-desktop-receipts"] {
                let ledger = env.fleetHome.appendingPathComponent("\(folder)/\(sid).json")
                guard let raw = try? Data(contentsOf: ledger),
                      let rows = (try? JSONSerialization.jsonObject(with: raw)) as? [[String: Any]],
                      let entry = rows.last(where: { ($0["id"] as? String) == requestID }),
                      let status = entry["status"] as? String else { continue }
                if status == "delivered" { return .delivered }
                if status == "queued" { return .queued }
            }
        }
        return .unconfirmed
    }

    public static func reportedCLIFamily(in firstLine: String) -> String? {
        for token in firstLine.split(whereSeparator: \.isWhitespace) where token.hasPrefix("cli=") {
            let raw = String(token.dropFirst(4)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !raw.isEmpty { return RailMember.vendorFamily(raw) }
        }
        return nil
    }

    public static func effectiveVendorFamily(recipientVendor: String, liveVendor: String? = nil, reportedCLI: String? = nil) -> String {
        if let reportedCLI, !reportedCLI.isEmpty { return RailMember.vendorFamily(reportedCLI) }
        if let live = liveVendor?.trimmingCharacters(in: .whitespacesAndNewlines), !live.isEmpty {
            return RailMember.vendorFamily(live)
        }
        return RailMember.vendorFamily(recipientVendor)
    }

    public static func send(_ env: FleetEnv, to recipient: Member, text: String,
                            sendQueuedNow: Bool = false, cloudConfirmed: Bool = false,
                            requestID: String = UUID().uuidString, liveVendor: String? = nil) async -> DeliveryResult {
        (await sendWithOutcome(env, to: recipient, text: text, sendQueuedNow: sendQueuedNow,
                               cloudConfirmed: cloudConfirmed, requestID: requestID, liveVendor: liveVendor)).result
    }

    // Reserved journal prefixes from the web receipt parser and the native status writer.
    private enum JournalPrefix: String, CaseIterable {
        case draft = "（没送到，对方框里有没发出的字）"
        case foldedDraft = "（没送到，对方框里有折叠草稿）"
        case slashRejected = "（对方不认这个斜杠命令，没发出去）"
        case sessionGone = "（对方已经退出（会话不在了））"
        case sessionMismatch = "（清单里的窗口号对不上，找不到会话）"
        case cursorTurn = "（对方这一轮还没跑完，跑完才读得到）"
        case pasteNotVerified = "（没送到，无法在对方输入框里核对完整原文）"
        case messageTooLarge = "（没送到，消息太长超出系统限制）"
        case unconfirmed = "（未确认送达）"
        case desktopQueued = "（已排队，这轮做完再给他）"
        case desktopDelivered = "（已送到会话）"
        case queueWriteFailed = "（没送到，排队失败）"
        case desktopFailed = "（送不进）"
        case failed = "（没送到）"
        case codexQueued = "（这家不支持插话，做完这一步才看到）"
        case queued = "（已排队，对方这一步做完就看到）"
        case unknown = "（看不出对方现在的状态，没敢发）"
        case interactive = "（对方正在确认或选择，未发送）"
        case busy = "（没送到，对方正忙）"
        case recalled = "（已撤回，没发出去）"
    }

    public static func canTrackDirectText(_ text: String) -> Bool {
        !JournalPrefix.allCases.contains { text.unicodeScalars.starts(with: $0.rawValue.unicodeScalars) }
    }

    public static func hasDirectReceipt(_ result: DeliveryResult, recipient: Member, effectiveFamily: String) -> Bool {
        result == .delivered && recipient.backend == "tmux" && effectiveFamily == "claude"
    }

    public static let roomMessageMaximumBytes = 16_000

    public static func roomMessage(text: String, replyTemplate: String, deliveryID: String) -> String {
        let command = replyTemplate.replacingOccurrences(of: "{re}", with: deliveryID)
        return "【负责人·聊天室】\n" + text
            + "\n回话（正文走标准输入；附本地文件加 --file <绝对路径>，可多个）：" + command
    }

    public static func sendWithOutcome(_ env: FleetEnv, to recipient: Member, text: String,
                                       sendQueuedNow: Bool = false, cloudConfirmed: Bool = false,
                                       requestID: String = UUID().uuidString, liveVendor: String? = nil,
                                       roomTemplate: String? = nil) async -> (result: DeliveryResult, effectiveFamily: String) {
        let message = roomTemplate.map { roomMessage(text: text, replyTemplate: $0, deliveryID: requestID) } ?? text
        let outcome = await performSend(env, to: recipient, text: message, sendQueuedNow: sendQueuedNow,
                                        cloudConfirmed: cloudConfirmed, requestID: requestID, liveVendor: liveVendor,
                                        isRoom: roomTemplate != nil)
        if roomTemplate != nil {
            let state: OwnerChat.RoomDeliveryState = switch outcome.result {
            case .delivered: .delivered
            case .queued, .locallyQueued: .queued
            case .unconfirmed: .unconfirmed
            default: .failed
            }
            try? OwnerChat.appendRoom(to: recipient.name, text: text, file: env.ownerChat, deliveryId: requestID,
                                      recipientKey: recipient.key, state: state)
        }
        return outcome
    }

    private static func performSend(_ env: FleetEnv, to recipient: Member, text: String, sendQueuedNow: Bool,
                                    cloudConfirmed: Bool, requestID: String, liveVendor: String?,
                                    isRoom: Bool) async -> (result: DeliveryResult, effectiveFamily: String) {
        let desktop = recipient.backend?.hasSuffix("-desktop") == true
        let target = desktop ? (recipient.agentSession ?? recipient.key) : recipient.backend == "iterm" ? (recipient.iterm ?? recipient.key) : recipient.tmuxSession
        let initialFamily = effectiveVendorFamily(recipientVendor: recipient.vendor, liveVendor: liveVendor)
        let targetVendorEnv: String = switch initialFamily {
        case "claude": "Claude"
        case "codex": "Codex"
        case "agy": "agy"
        default: (liveVendor?.trimmingCharacters(in: .whitespacesAndNewlines)).flatMap { $0.isEmpty ? nil : $0 } ?? recipient.vendor
        }
        @Sendable func failure(_ status: String, _ result: DeliveryResult) -> (DeliveryResult, String) {
            (unstarted(env, target: target, status: desktop ? "\(status) via=\(recipient.backend ?? "")" : status, result: result), initialFamily)
        }
        if recipient.backend == "cursor-desktop" {
            return failure("read-only", .failed("Cursor 桌面版只能看，不能从 Starfix 开对话或发话（会抢前台）"))
        }
        if recipient.executionLocation == .cloud && !cloudConfirmed {
            return failure("confirmation-required", .failed("这是云端对话，内容会发到厂商的云上，请先确认"))
        }
        if sendQueuedNow {
            guard let current = self.recipient(env, key: recipient.key),
                  ["claude", "agy"].contains(effectiveVendorFamily(recipientVendor: current.vendor, liveVendor: liveVendor)),
                  current.backend == recipient.backend,
                  current.iterm == recipient.iterm, current.tmuxSession == recipient.tmuxSession else {
                return failure("queue-changed", .failed("QUEUE_CHANGED"))
            }
        }
        guard !text.utf8.contains(where: { $0 < 32 && $0 != 9 && $0 != 10 && $0 != 13 }),
              !text.utf8.contains(127) else {
            return failure("invalid-control-character", .failed("正文含终端控制字符"))
        }
        guard let line = text.split(whereSeparator: \.isNewline).reversed()
                  .map({ $0.trimmingCharacters(in: .whitespaces) }).first(where: { !$0.isEmpty }) else {
            return failure("empty-message", .failed("正文没有可投递的文字"))
        }
        // Read back a literal substring without appending a marker to the user's text.
        let keyword = String(line.suffix(48))
        let queue: [String]
        if sendQueuedNow {
            queue = ["--send-now"]
        } else if initialFamily == "codex" {
            queue = ["--codex"]
        } else if ["claude", "agy"].contains(initialFamily) {
            queue = ["--queue-ok"]
        } else {
            queue = []
        }
        let arguments: [String]
        if desktop {
            guard let sid = recipient.agentSession, !sid.isEmpty else {
                return failure("session-not-found", .failed("桌面会话号无效"))
            }
            arguments = ["send-desktop.py", String((recipient.backend ?? "").dropLast("-desktop".count)), sid, text, requestID]
                + (recipient.executionLocation == .cloud && cloudConfirmed ? ["--confirm-cloud"] : [])
        } else if recipient.backend == "iterm" {
            guard let sid = recipient.iterm, ITermSession.isValid(sid) else {
                return failure("session-not-found",
                                 .failed("成员未配置有效的 iTerm2 会话：\(recipient.key)"))
            }
            arguments = ["send-to-session.sh", "--verbatim"] + queue + [sid, text, keyword]
        } else if recipient.backend == "tmux" {
            arguments = ["send-to-tmux.sh"] + queue + ["--", recipient.tmuxSession, text, keyword]
        } else {
            return failure("session-not-found", .failed("成员未配置终端会话：\(recipient.key)"))
        }

        let script = env.scriptsDir.appendingPathComponent(arguments[0])
        guard FileManager.default.isReadableFile(atPath: script.path) else {
            return failure("sender-unavailable", .failed("找不到投递脚本"))
        }
        let (result, reportedCLI): (DeliveryResult, String?) = await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                Self.configureProcessGroup(
                    proc,
                    executable: desktop ? "/usr/bin/python3" : "/bin/bash",
                    arguments: [script.path] + Array(arguments.dropFirst())
                )
                var environment = env.scriptEnvironment
                if desktop {
                    environment["PATH"] = AgentProgram.searchPaths(environment).joined(separator: ":")
                    environment["PYTHONDONTWRITEBYTECODE"] = "1"
                }
                environment["FLEET_DISPATCH_SOURCE"] = "client"
                environment["FLEET_DELIVERY_ID"] = requestID   // 排上队时记这一笔的投递号，撤回靠它
                // 抬头和来源标记都以本次获准的回话模板为准，直投清掉继承的标记。
                environment["FLEET_ROOM"] = isRoom ? "1" : nil
                environment["FLEET_TARGET_VENDOR"] = targetVendorEnv
                proc.environment = environment
                let output = Pipe()
                proc.standardOutput = output
                proc.standardError = output

                do {
                    let timeout = Self.configuredTimeout(from: environment)
                    let (data, timedOut) = try Self.runBounded(proc, output: output, timeout: timeout)
                    if timedOut {
                        let reconciled = Self.reconcileTimedOutSend(
                            env: env, recipient: recipient, desktop: desktop, requestID: requestID
                        )
                        FleetLog.error(FleetLog.delivery, "投递脚本超时 timeout=\(timeout)s reconciled=\(reconciled == .unconfirmed ? "unconfirmed" : "settled")")
                        continuation.resume(returning: (reconciled, nil))
                        return
                    }

                    let firstLine = (String(data: data, encoding: .utf8) ?? "")
                        .split(whereSeparator: \.isNewline)
                        .map { $0.trimmingCharacters(in: .whitespaces) }
                        .first(where: { !$0.isEmpty && $0 != "STEP1_OK" && $0 != "STEP2_OK" }) ?? ""
                    let firstWord = firstLine
                        .split(whereSeparator: \.isWhitespace)
                        .first
                        .map(String.init) ?? ""
                    if proc.terminationStatus != 0 {
                        FleetLog.error(FleetLog.delivery, "投递脚本退出 code=\(proc.terminationStatus) status=\(Self.deliveryLogStatus(firstWord))")
                    }

                    let mapped: DeliveryResult
                    switch firstWord {
                    case "SEND_NOW_REQUESTED" where sendQueuedNow && proc.terminationStatus == 0: mapped = .delivered
                    case "QUEUED" where proc.terminationStatus == 0:
                        mapped = firstLine.hasPrefix("QUEUED local ") ? .locallyQueued : .queued
                    case "TARGET_STATE_UNKNOWN": mapped = .targetStateUnknown
                    case "TARGET_INTERACTIVE": mapped = .targetInteractive
                    case "DELIVERED", "ALREADY_DELIVERED":
                        mapped = proc.terminationStatus == 0 ? .delivered : .unconfirmed
                    case "FOLDED_DRAFT_PRESENT": mapped = .foldedDraftPresent
                    case "KW_MISMATCH_ABORT", "PASTE_NOT_VERIFIED": mapped = .pasteNotVerified
                    case "DRAFT_PRESENT":
                        mapped = .draftPresent
                    case "COMPOSER_BUSY_ABORT" where firstLine.contains("state=DRAFT_PRESENT") || firstLine.hasSuffix(" reason=unsubmitted-text"):
                        mapped = .draftPresent
                    case "SLASH_REJECTED":
                        mapped = .slashRejected
                    case "SESSION_GONE", "NO_SESSION", "SESSION_NOT_FOUND":
                        mapped = .sessionGone
                    case "SESSION_MISMATCH":
                        mapped = .sessionMismatch
                    case "CURSOR_TURN":
                        mapped = .cursorTurn
                    case "COMPOSER_BUSY_ABORT", "TARGET_WORKING", "TARGET_RATE_LIMITED":
                        mapped = .busy
                    case "UNCONFIRMED", "UNCONFIRMED_NO_BLIND_CR", "QUEUED_UNCONFIRMED":
                        mapped = .unconfirmed
                    default:
                        mapped = .failed(firstLine.isEmpty ? "投递失败（退出码 \(proc.terminationStatus)）" : firstLine)
                    }
                    continuation.resume(returning: (mapped, Self.reportedCLIFamily(in: firstLine)))
                } catch {
                    let underlying = (error as NSError).userInfo[NSUnderlyingErrorKey] as? NSError
                    if [error as NSError, underlying].contains(where: { $0?.domain == NSPOSIXErrorDomain && $0?.code == Int(E2BIG) }) {
                        continuation.resume(returning: (failure("message-too-large", .messageTooLarge).0, nil))
                    } else {
                        continuation.resume(returning: (failure("launch-failed", .failed(error.localizedDescription)).0, nil))
                    }
                }
            }
        }

        let finalFamily = effectiveVendorFamily(recipientVendor: recipient.vendor, liveVendor: liveVendor, reportedCLI: reportedCLI)
        if sendQueuedNow || isRoom { return (result, finalFamily) }

        let recordedText: String
        switch result {
        case .draftPresent: recordedText = JournalPrefix.draft.rawValue + text
        case .foldedDraftPresent: recordedText = JournalPrefix.foldedDraft.rawValue + text
        case .slashRejected: recordedText = JournalPrefix.slashRejected.rawValue + text
        case .sessionGone: recordedText = JournalPrefix.sessionGone.rawValue + text
        case .sessionMismatch: recordedText = JournalPrefix.sessionMismatch.rawValue + text
        case .cursorTurn: recordedText = JournalPrefix.cursorTurn.rawValue + text
        case .pasteNotVerified: recordedText = JournalPrefix.pasteNotVerified.rawValue + text
        case .messageTooLarge: recordedText = JournalPrefix.messageTooLarge.rawValue + text
        case .unconfirmed: recordedText = JournalPrefix.unconfirmed.rawValue + text
        case .queued where desktop: recordedText = JournalPrefix.desktopQueued.rawValue + text
        case .delivered where desktop: recordedText = JournalPrefix.desktopDelivered.rawValue + text
        case .failed("QUEUE_WRITE_FAILED"): recordedText = JournalPrefix.queueWriteFailed.rawValue + text
        case .failed where desktop: recordedText = JournalPrefix.desktopFailed.rawValue + text
        case .failed: recordedText = JournalPrefix.failed.rawValue + text
        case .queued where finalFamily == "codex":
            recordedText = JournalPrefix.codexQueued.rawValue + text
        case .queued, .locallyQueued: recordedText = JournalPrefix.queued.rawValue + text
        case .targetStateUnknown: recordedText = JournalPrefix.unknown.rawValue + text
        case .targetInteractive: recordedText = JournalPrefix.interactive.rawValue + text
        case .busy: recordedText = JournalPrefix.busy.rawValue + text
        case .delivered: recordedText = text
        }
        let direct = hasDirectReceipt(result, recipient: recipient, effectiveFamily: finalFamily)
        if direct || !repeatedFailure(recordedText, recipientName: recipient.name, recipientKey: recipient.key, file: env.ownerChat) {
            let codexTmux = finalFamily == "codex" && recipient.backend == "tmux"
            let tracked = (direct && canTrackDirectText(text)) || result == .locallyQueued || result == .failed("QUEUE_WRITE_FAILED")
                || result == .unconfirmed
                || (desktop && (result == .queued || result == .delivered))
                || (codexTmux && (result == .queued || result == .delivered))
            try? OwnerChat.append(from: "负责人", to: recipient.name, text: recordedText, at: Date(), file: env.ownerChat,
                                  deliveryId: tracked ? requestID : nil, recipientKey: tracked ? recipient.key : nil)
        }
        return (result, finalFamily)
    }

    // 同一句没送到，连着记进同一位收件人的对话时只留一行；发给不同成员的相同失败照记不漏。送到的原句照旧每句都记。
    static func repeatedFailure(_ text: String, recipientName: String, recipientKey: String = "", file: URL) -> Bool {
        guard text.hasPrefix(JournalPrefix.draft.rawValue)
                || text.hasPrefix(JournalPrefix.foldedDraft.rawValue)
                || text.hasPrefix(JournalPrefix.pasteNotVerified.rawValue)
                || text.hasPrefix(JournalPrefix.messageTooLarge.rawValue)
                || text.hasPrefix(JournalPrefix.failed.rawValue)
                || text.hasPrefix(JournalPrefix.unconfirmed.rawValue)
                || text.hasPrefix(JournalPrefix.slashRejected.rawValue)
                || text.hasPrefix(JournalPrefix.sessionGone.rawValue)
                || text.hasPrefix(JournalPrefix.sessionMismatch.rawValue)
                || text.hasPrefix(JournalPrefix.cursorTurn.rawValue) else { return false }
        guard let handle = try? FileHandle(forReadingFrom: file) else { return false }
        defer { try? handle.close() }
        let size: UInt64
        let chunk: Data
        do {
            size = try handle.seekToEnd()
            if size == 0 { return false }
            try handle.seek(toOffset: size - min(size, UInt64(8192)))
            chunk = try handle.readToEnd() ?? Data()
        } catch {
            return false
        }
        guard let raw = String(data: chunk, encoding: .utf8),
              let last = raw.split(separator: "\n", omittingEmptySubsequences: true).last,
              let object = try? JSONSerialization.jsonObject(with: Data(String(last).utf8)) as? [String: Any],
              let previous = object["text"] as? String,
              previous == text else { return false }
        guard (object["to"] as? String) == recipientName else { return false }
        if let prevKey = object["recipientKey"] as? String, !prevKey.isEmpty, !recipientKey.isEmpty {
            return prevKey == recipientKey
        }
        return true
    }

    /// 只留状态词。自由文本可能是正文、路径或名字，不进日志。
    private static func deliveryLogStatus(_ word: String) -> String {
        guard word.range(of: #"^[A-Za-z0-9_.:-]{1,40}$"#, options: .regularExpression) != nil else {
            return "未知"
        }
        let redacted = LogRedaction.redact(word)
        return redacted == word ? word : "****"
    }
}
