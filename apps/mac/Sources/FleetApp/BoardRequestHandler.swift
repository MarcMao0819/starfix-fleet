import WebKit

/// WebKit resolves the promise only in the originating page.
@MainActor
final class BoardRequestHandler: NSObject, WKScriptMessageHandlerWithReply {
    private weak var bridge: WebBridge?

    init(_ bridge: WebBridge) { self.bridge = bridge }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard let bridge else { replyHandler(nil, "Board unavailable"); return }
        bridge.handleBoardRequest(message, reply: replyHandler)
    }
}

struct OwnerRoomBoardPage: Decodable {
    struct Row: Decodable {
        let id: String
        let from: String
        let from_key: String?
        let files: [Attachment]
    }

    struct Attachment: Decodable {
        let i: Int
        let kind: String
        let path: String
        let ok: Bool
    }

    let member_key: String
    let enabled: Bool
    let reply_template: String?
    let rows: [Row]

    static func authorized(_ data: Data, member: String) -> Self? {
        guard let page = try? JSONDecoder().decode(Self.self, from: data),
              page.enabled, page.member_key == member else { return nil }
        return page
    }

    var replyTemplate: String? {
        guard let command = reply_template?.trimmingCharacters(in: .whitespacesAndNewlines),
              command.hasSuffix(" --re {re}") else { return nil }
        return command
    }

    func attachment(row: String, index: Int) -> Attachment? {
        rows.first { $0.id == row && $0.from == "member" && $0.from_key == member_key }?
            .files.first { $0.i == index }
    }

    static func validMember(_ key: String) -> Bool {
        key.range(of: #"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\z"#, options: .regularExpression) != nil
    }
}
