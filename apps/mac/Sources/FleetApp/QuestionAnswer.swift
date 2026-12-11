import Foundation
import FleetCore

enum QuestionAnswer { case answered, cancelled, unconfirmed, saveFailed }

extension FleetFeed {
    /// 岛和成员栏用同一个答题入口。延迟确认时再对一次题号和选项。
    func answer(
        _ q: PendingQuestion,
        option: PendingQuestion.Option,
        readCustom: (String, String) -> String? = { TerminalAnswerInput.read($0, language: $1) }
    ) async -> QuestionAnswer {
        guard state.questions.contains(q), q.options.contains(option) else { return .unconfirmed }
        var custom: String?
        if option.value == "other" {
            custom = readCustom(q.stem, language)
            guard custom != nil else { return .cancelled }
        }
        if q.fromTerminal {
            return await q.deliver(to: env, option: option, text: custom) ? .answered : .unconfirmed
        }
        if q.qid.hasPrefix("matter:") {
            let text = custom ?? option.title
            let head = q.reportDay.map { "【负责人答 日报 \($0)】" } ?? "【负责人答】"
            let body: [String: Any] = ["type": "matterAnswer", "id": String(q.qid.dropFirst(7)),
                                       "question": q.stem, "member": q.askerKey, "text": text, "message": head + q.stem + " → " + text]
            return await withCheckedContinuation { continuation in
                MatterJournal.perform(body, env: env, onOutcome: { outcome in
                    switch outcome {
                    case .answered: continuation.resume(returning: .answered)
                    case .unconfirmed: continuation.resume(returning: .unconfirmed)
                    case .saveFailed: continuation.resume(returning: .saveFailed)
                    }
                }, refresh: { _ in })
            }
        }
        do {
            try AskInbox.append(qid: q.qid, answer: custom ?? option.value, at: Date(), to: env.askInbox)
            return .answered
        } catch { return .saveFailed }
    }

    func dismissMatter(_ q: PendingQuestion) async -> QuestionAnswer {
        guard q.qid.hasPrefix("matter:"), state.questions.contains(q) else { return .unconfirmed }
        let body: [String: Any] = ["type": "matterDismiss", "id": String(q.qid.dropFirst(7))]
        return await withCheckedContinuation { continuation in
            MatterJournal.perform(body, env: env, onOutcome: { outcome in
                switch outcome {
                case .answered: continuation.resume(returning: .answered)
                case .unconfirmed: continuation.resume(returning: .unconfirmed)
                case .saveFailed: continuation.resume(returning: .saveFailed)
                }
            }, refresh: { _ in })
        }
    }
}
