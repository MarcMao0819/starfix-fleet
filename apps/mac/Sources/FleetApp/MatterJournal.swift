import CryptoKit
import Darwin
import Foundation
import FleetCore

/// One owner journal for all client windows. Reserve the answer before sending and
/// persist each recipient's native outcome even when the initiating view has closed.
@MainActor
enum MatterJournal {
    enum Outcome { case answered, unconfirmed, saveFailed }
    static let dismissedText = "负责人关掉了"
    private enum JournalError: Error { case stale, invalid }
    private static var inFlight: Set<URL> = []

    private static func update(_ env: FleetEnv, _ make: ([[String: Any]]) throws -> [String: Any]?) throws {
        let directory = env.fleetHome.appendingPathComponent("matters")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let path = directory.appendingPathComponent("owner.jsonl").path
        let fd = open(path, O_RDWR | O_CREAT | O_APPEND | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? file.close() }
        guard flock(fd, LOCK_EX) == 0 else { throw CocoaError(.fileLocking) }
        defer { flock(fd, LOCK_UN) }
        let data = try file.readToEnd() ?? Data()
        guard data.isEmpty || data.last == 10 else { throw JournalError.invalid }
        let rows = try data.split(separator: 10).map { line -> [String: Any] in
            guard let row = try JSONSerialization.jsonObject(with: Data(line)) as? [String: Any] else { throw JournalError.invalid }
            return row
        }
        guard var row = try make(rows) else { return }
        row["at"] = ISO8601DateFormatter().string(from: Date())
        var line = try JSONSerialization.data(withJSONObject: row)
        line.append(10)
        try file.write(contentsOf: line)
        try file.synchronize()
    }

    private static func gate(_ id: String, _ env: FleetEnv) -> URL {
        env.fleetHome.appendingPathComponent(Data(id.utf8).base64EncodedString())
    }

    private static func accepted(_ status: String?) -> Bool {
        status == "delivered" || status == "queued" || status == "queued-wait" || status == "filed"
    }

    private static func recordedStatus(_ status: String) -> String {
        status == "queued-wait" ? "queued" : status
    }

    /// A nil recipient leaves the decision in the journal without a pending delivery.
    private static func recipient(for asker: String, table: FleetTable, env: FleetEnv) throws -> String? {
        guard let member = table.members.first(where: { $0.key == asker }), member.role == .crew else { return asker }
        // FleetTable also displays legacy rows with absent or unknown roles as crew.
        let roster = try JSONSerialization.jsonObject(with: Data(contentsOf: env.fleetTable)) as? [String: Any]
        guard let row = roster?[asker] as? [String: Any] else { throw JournalError.stale }
        guard row["role"] as? String == "crew" else { return asker }
        return table.leads.first { $0.key == member.captain }?.key
    }

    private static func isDecisionRow(_ row: [String: Any], id: String) -> Bool {
        guard row["id"] as? String == id, let kind = row["kind"] as? String else { return false }
        return kind == "answer" || kind == "dismiss"
    }

    static func sending(_ id: String, in env: FleetEnv) -> Bool { inFlight.contains(gate(id, env)) }

    static func perform(_ body: [String: Any], env: FleetEnv, copyToSecretary: Bool = fleetFeatures.secretaryCopy.enabled,
                        terminalQuestion: Bool = false, deliverSupplement: ((String) async -> String)? = nil,
                        completed: ((Bool) -> Void)? = nil,
                        onOutcome: ((Outcome) -> Void)? = nil,
                        refresh: @escaping @MainActor (String) -> Void) {
        func finish(_ outcome: Outcome) {
            onOutcome?(outcome)
            completed?(outcome == .answered)
        }
        let type = body["type"] as? String ?? "matterAnswer"
        let saveFailureNote = type == "matterDismiss" ? "没关上，请再试" : "没答上，请再试"
        guard let id = body["id"] as? String, !id.isEmpty, id.count <= 512 else {
            refresh(saveFailureNote)
            finish(.saveFailed)
            return
        }
        if type == "matterAck" {
            do { try update(env) { _ in ["kind":"ack", "id":id] }; refresh(""); finish(.answered) }
            catch { refresh("提醒未能保存，请再试一次"); finish(.saveFailed) }
            return
        }
        let gate = gate(id, env)
        if type == "matterDismiss" {
            guard inFlight.insert(gate).inserted else { finish(.unconfirmed); return }
            let folder = env.fleetHome.appendingPathComponent("matters/.answer-locks")
            let digest = SHA256.hash(data: Data(id.utf8)).map { String(format: "%02x", $0) }.joined()
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let fd = open(folder.appendingPathComponent(digest).path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
            guard fd >= 0, flock(fd, LOCK_EX | LOCK_NB) == 0 else {
                if fd >= 0 { close(fd) }
                inFlight.remove(gate)
                refresh(saveFailureNote)
                finish(.saveFailed)
                return
            }
            Task {
                var finalNotice = ""
                var outcome: Outcome = .saveFailed
                defer { close(fd); inFlight.remove(gate); refresh(finalNotice); finish(outcome) }
                let expected = body["previous"] as? String ?? ""
                do {
                    try update(env) { rows in
                        let last = rows.last { isDecisionRow($0, id: id) }
                        if last?["kind"] as? String == "dismiss" { return nil }
                        if let last {
                            let savedToken = last["token"] as? String ?? ""
                            if !expected.isEmpty, savedToken != expected { throw JournalError.stale }
                            var old = last["targets"] as? [String: String] ?? [:]
                            for r in rows where r["token"] as? String == savedToken && r["kind"] as? String == "receipt" {
                                if let key = r["target"] as? String { old[key] = r["status"] as? String }
                            }
                            if old.isEmpty || !old.values.contains(where: { !accepted($0) }) { throw JournalError.stale }
                        } else if !expected.isEmpty {
                            throw JournalError.stale
                        }
                        return ["kind": "dismiss", "id": id, "token": UUID().uuidString, "text": dismissedText]
                    }
                    outcome = .answered
                } catch JournalError.stale {
                    finalNotice = "答复已更新，请刷新事项"
                    outcome = .unconfirmed
                } catch {
                    finalNotice = saveFailureNote
                    outcome = .saveFailed
                }
            }
            return
        }
        guard let text = body["text"] as? String, !text.isEmpty, text.count <= 2000,
              let message = body["message"] as? String, !message.isEmpty else {
            refresh(saveFailureNote)
            finish(.saveFailed)
            return
        }
        guard inFlight.insert(gate).inserted else { finish(.unconfirmed); return }
        // Serialize a question across windows and processes while an external delivery is pending.
        let folder = env.fleetHome.appendingPathComponent("matters/.answer-locks")
        let digest = SHA256.hash(data: Data(id.utf8)).map { String(format: "%02x", $0) }.joined()
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let fd = open(folder.appendingPathComponent(digest).path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0, flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            if fd >= 0 { close(fd) }
            inFlight.remove(gate)
            refresh(saveFailureNote)
            finish(.saveFailed)
            return
        }
        Task {
            var finalNotice = ""
            var outcome: Outcome = .saveFailed
            defer { close(fd); inFlight.remove(gate); refresh(finalNotice); finish(outcome) }
            let table = FleetTable.read(env)
            let requested = body["member"] as? String ?? ""
            let asker = requested.isEmpty ? "@asker" : requested
            let target: String?
            var delivered: String?
            do {
                target = terminalQuestion ? asker : try recipient(for: asker, table: table, env: env)
                if let deliverSupplement, let target {
                    try update(env) { rows in
                        guard !rows.contains(where: { isDecisionRow($0, id: id) }) else { throw JournalError.stale }
                        return nil
                    }
                    let status = await deliverSupplement(target)
                    guard accepted(status) else {
                        outcome = .unconfirmed
                        return
                    }
                    delivered = recordedStatus(status)
                }
            } catch JournalError.stale {
                finalNotice = "答复已更新，请刷新事项"
                outcome = .unconfirmed
                return
            } catch {
                finalNotice = saveFailureNote
                outcome = .saveFailed
                return
            }
            let result = await writeAnswer(body, id: id, text: text, message: message, env: env, table: table, asker: asker,
                                           target: target, copyToSecretary: copyToSecretary,
                                           delivered: delivered, refresh: refresh)
            finalNotice = result.notice
            outcome = result.outcome
        }
    }

    private static func writeAnswer(_ body: [String: Any], id: String, text: String, message: String, env: FleetEnv,
                                    table: FleetTable, asker requested: String, target initialTarget: String?,
                                    copyToSecretary: Bool, delivered: String?,
                                    refresh: @escaping @MainActor (String) -> Void) async -> (outcome: Outcome, notice: String) {
        let token = UUID().uuidString
        let expected = body["previous"] as? String ?? ""
        let retry = body["retry"] as? Bool == true
        var asker = requested
        var target = initialTarget
        var secretary = table.secretaries.count == 1 ? table.secretaries[0].key : "@secretary"
        if table.secretaries.contains(where: { $0.key == asker }) { secretary = asker }
        var copyRequested = copyToSecretary
        var targets: [String: String] = [:]
        var deliveryText = message
        // Older web clients pass the rendered message. Strip only its known framing,
        // since both the question and the answer may themselves contain an arrow.
        let suffix = " → " + text
        var question = body["question"] as? String ?? message
        if body["question"] == nil, message.hasPrefix("【负责人"), message.hasSuffix(suffix),
           let end = message.dropLast(suffix.count).firstIndex(of: "】") {
            question = String(message.dropLast(suffix.count)[message.index(after: end)...])
        }
        var copyID = UUID()
        var date = Date()
        do {
            try update(env) { rows in
                let last = rows.last { isDecisionRow($0, id: id) }
                guard (last?["token"] as? String ?? "") == expected else { throw JournalError.stale }
                var old: [String: String] = [:]
                if retry, let last {
                    guard last["kind"] as? String == "answer", last["text"] as? String == text else { throw JournalError.invalid }
                    deliveryText = last["message"] as? String ?? message
                    question = last["question"] as? String ?? question
                    old = last["targets"] as? [String: String] ?? [:]
                    for r in rows where r["token"] as? String == expected && r["kind"] as? String == "receipt" {
                        if let key = r["target"] as? String { old[key] = r["status"] as? String }
                    }
                    guard old.values.contains(where: { !accepted($0) }) else { throw JournalError.stale }
                    if let saved = last["asker"] as? String {
                        if saved != "@asker" { asker = saved }
                        if let sec = last["secretary"] as? String, sec != "@secretary" { secretary = sec }
                    } else {
                        // Older reservations only stored target keys. Use the known side to
                        // identify the other, keeping a previously bound recipient on retry.
                        if old.count == 1, let only = old.keys.first {
                            asker = only
                            secretary = only
                        } else if old[asker] == nil, old["@asker"] == nil {
                            guard old[secretary] != nil || old["@secretary"] != nil else { throw JournalError.invalid }
                            asker = old.keys.first { $0 != secretary && $0 != "@secretary" } ?? secretary
                        }
                        secretary = old.keys.first { $0 != asker && $0 != "@asker" && $0 != "@secretary" } ?? secretary
                    }
                    copyRequested = copyRequested && (last["copyRequested"] as? Bool != false)
                    if let saved = last["copyID"] as? String, let uuid = UUID(uuidString: saved) { copyID = uuid }
                    if let stamp = last["copyTime"] as? Double { date = Date(timeIntervalSince1970: stamp) }
                }
                // Older reservations may have restored a different asker on retry.
                if asker != requested { target = try recipient(for: asker, table: table, env: env) }
                if target != asker {
                    copyRequested = false
                    if let target { targets[target] = old[target] ?? delivered ?? "unconfirmed" }
                } else if retry, last != nil {
                    targets[asker] = old[asker] ?? old["@asker"] ?? "unconfirmed"
                    if asker != secretary {
                        let window = old[secretary] ?? old["@secretary"]
                        if accepted(window) { targets[secretary] = window }
                        if copyRequested || accepted(old[AnswerCopy.target]) {
                            targets[AnswerCopy.target] = old[AnswerCopy.target] ?? "unconfirmed"
                        }
                    }
                } else {
                    targets[asker] = delivered ?? "unconfirmed"
                    if copyRequested && asker != secretary { targets[AnswerCopy.target] = "unconfirmed" }
                }
                // A retry can clear the only outstanding copy after the owner turns it off.
                guard delivered != nil || !copyRequested || targets.values.contains(where: { !accepted($0) }) else { throw JournalError.stale }
                targets = targets.mapValues { accepted($0) ? recordedStatus($0) : "unconfirmed" }
                var entry: [String: Any] = ["kind":"answer", "id":id, "text":text, "token":token, "targets":targets,
                                            "message":deliveryText, "question":question, "asker":asker, "secretary":secretary,
                                            "copyRequested":copyRequested, "copyID":copyID.uuidString, "copyTime":date.timeIntervalSince1970]
                if retry { entry["answeredAt"] = last?["answeredAt"] ?? last?["at"] }
                return entry
            }
        } catch JournalError.stale {
            return (.unconfirmed, "答案未重新发送，请核对当前记录")
        } catch {
            return (.saveFailed, "没答上，请再试")
        }
        refresh("")
        var receiptsSaved = true
        var receiptNotice = ""
        @MainActor func record(_ key: String, _ status: String) {
            targets[key] = status
            do {
                try update(env) { _ in ["kind":"receipt","id":id,"token":token,"target":key,"status":status] }
                if receiptNotice.isEmpty { refresh("") }
            } catch {
                receiptsSaved = false
                receiptNotice = "投递回执未能保存，请先核对收件会话"
                refresh(receiptNotice)
            }
        }
        @MainActor func send(_ key: String) async -> String {
            guard !key.hasPrefix("@") else { return "failed" }
            switch await Delivery.send(env, key: key, text: deliveryText) {
            case .delivered: return "delivered"
            case .queued, .locallyQueued: return "queued"
            case .unconfirmed: return "unconfirmed"
            default: return "failed"
            }
        }

        if let target, !accepted(targets[target]) { record(target, await send(target)) }
        if copyRequested, asker != secretary, let outcome = targets[asker] {
            if !accepted(targets[AnswerCopy.target]) {
                let name = table.members.first { $0.key == asker }?.name ?? body["who"] as? String ?? asker
                do {
                    try AnswerCopy.append(home: env.fleetHome, at: date, copyID: copyID, retry: retry,
                                          name: name, key: asker, question: question, answer: text, outcome: outcome)
                    record(AnswerCopy.target, "filed")
                } catch { record(AnswerCopy.target, "failed") }
            }
            if outcome == "failed", !accepted(targets[secretary]) { record(secretary, await send(secretary)) }
        }
        let ok = delivered != nil || (receiptsSaved && targets.values.allSatisfy { accepted($0) })
        return (ok ? .answered : .unconfirmed, receiptNotice)
    }
}
