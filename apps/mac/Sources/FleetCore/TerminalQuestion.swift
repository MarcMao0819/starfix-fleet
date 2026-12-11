import Foundation

extension PendingQuestion {
    static func terminal(_ row: [String: Any], lang: String) -> PendingQuestion? {
        guard row["source"] as? String == "terminal", let id = row["qid"] as? String,
              let member = row["asker_key"] as? String, let title = row["question"] as? String,
              let labels = row["options"] as? [String] else { return nil }
        let en = lang == "en"
        let plan = row["tool"] as? String == "request_user_input"
        let batch = row["tool"] as? String != "request_user_input_async" &&
            (row["multi"] as? Bool == true || row["grouped"] as? Bool == true)
        var options = labels.enumerated().map { index, title in
            Option(value: batch ? "open" : String(index + 1), label: String(index + 1), title: title,
                   note: batch ? (en ? "Submit together in terminal" : "到终端一起提交") : "", recommended: false)
        }
        let manual = row["terminal_only"] as? Bool == true
        let open = manual || plan || batch
        let action = open ? (en ? "Open terminal" : "看终端") : (en ? "Other…" : "其他…")
        options.append(.init(value: open ? "open" : "other", label: "…", title: action,
                             note: "", recommended: false))
        return PendingQuestion(qid: id, stem: manual ? title : (en ? "From terminal · " : "终端里问的 · ") + title,
                               options: options, askerKey: member, fromTerminal: true)
    }

    public func deliver(to env: FleetEnv, option: Option, text: String? = nil) async -> Bool {
        guard fromTerminal, options.contains(option) else { return false }
        let data = try? await OnboardingCommand(env: env).run(
            "sessions/answer_question.py", [askerKey, qid, option.value], input: text.map { Data($0.utf8) })
        return data == Data("answered\n".utf8)
    }
}
