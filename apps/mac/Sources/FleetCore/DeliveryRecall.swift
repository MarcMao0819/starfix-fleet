import Foundation

/// 撤回一句还在对方那里排队的话的结果。只有真撤掉了才带回原文。
public enum RecallResult: Equatable, Sendable {
    case recalled(String)
    case delivered
    case failed(String)
}

extension Delivery {
    /// 跟书记手上那条命令是同一条：`fleet-member.py recall <投递号>`。
    public static func recall(_ env: FleetEnv, id: String) async -> RecallResult {
        let script = env.scriptsDir.appendingPathComponent("fleet-member.py")
        guard FileManager.default.isReadableFile(atPath: script.path) else {
            return .failed("找不到撤回脚本")
        }
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                // 跟投递脚本用同一个 python3（它装着 iTerm2 和桌面版要的模块），并放入独立进程组。
                Self.configureProcessGroup(proc, executable: "python3", arguments: ["-B", script.path, "recall", id])
                var environment = env.scriptEnvironment
                environment["PATH"] = AgentProgram.searchPaths(environment).joined(separator: ":")
                proc.environment = environment
                let output = Pipe()
                proc.standardOutput = output
                proc.standardError = FileHandle.nullDevice
                do {
                    let timeout = Self.configuredTimeout(from: environment)
                    let (data, timedOut) = try Self.runBounded(proc, output: output, timeout: timeout)
                    if timedOut {
                        let reconciled = Self.reconcileTimedOutRecall(env: env, id: id)
                        FleetLog.error(FleetLog.delivery, "撤回脚本超时 timeout=\(timeout)s")
                        continuation.resume(returning: reconciled)
                        return
                    }
                    continuation.resume(returning: recallOutcome(String(data: data, encoding: .utf8) ?? ""))
                } catch {
                    continuation.resume(returning: .failed(error.localizedDescription))
                }
            }
        }
    }

    static func reconcileTimedOutRecall(env: FleetEnv, id: String) -> RecallResult {
        guard !id.isEmpty,
              id.range(of: #"^[A-Za-z0-9._-]{1,80}$"#, options: .regularExpression) != nil else {
            return .failed("撤回结果未知，请先查看对方对话")
        }
        let queueFile = env.fleetHome.appendingPathComponent(".send-queue/\(id).json")
        if let raw = try? Data(contentsOf: queueFile),
           let row = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any],
           (row["id"] as? String) == id,
           let status = row["status"] as? String {
            if status == "recalled" {
                return .recalled((row["text"] as? String) ?? "")
            }
            if status == "delivered" {
                return .delivered
            }
        }
        for folder in [".codex-desktop-receipts", ".gemini-desktop-receipts"] {
            let dir = env.fleetHome.appendingPathComponent(folder)
            guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
                continue
            }
            for file in files where file.pathExtension == "json" {
                guard let raw = try? Data(contentsOf: file),
                      let rows = (try? JSONSerialization.jsonObject(with: raw)) as? [[String: Any]],
                      let entry = rows.last(where: { ($0["id"] as? String) == id }),
                      let status = entry["status"] as? String else { continue }
                if status == "delivered" { return .delivered }
            }
        }
        return .failed("撤回结果未知，请先查看对方对话")
    }

    /// 第一行是「结果 投递号 原因」；撤回成功时后面几行是原文。
    public static func recallOutcome(_ output: String) -> RecallResult {
        let parts = output.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false)
        let words = (parts.first ?? "").split(separator: " ", maxSplits: 2).map(String.init)
        switch words.first {
        case "RECALLED":
            var text = parts.count > 1 ? String(parts[1]) : ""
            if text.hasSuffix("\n") { text.removeLast() }
            return .recalled(text)
        case "DELIVERED":
            return .delivered
        case "FAILED", "UNSUPPORTED":
            let reason = words.count > 2 ? words[2] : ""
            return .failed(reason.isEmpty ? "没撤回来，这句还在排队" : reason)
        case "ERR":   // 命令自己没跑起来，这一行没有投递号
            return .failed(words.dropFirst().joined(separator: " "))
        default:
            return .failed("没撤回来，这句还在排队")
        }
    }
}
