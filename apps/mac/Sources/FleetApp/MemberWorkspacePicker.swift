import WebKit

@MainActor
final class MemberWorkspacePicker: NSObject, WKScriptMessageHandlerWithReply {
    private weak var client: WKWebView?
    init(_ client: WKWebView) { self.client = client }

    static func replyPath(for selected: URL?) -> String {
        selected?.resolvingSymlinksInPath().path ?? ""
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard message.webView === client, message.frameInfo.isMainFrame,
              let file = WebResources.locateWebDirectory()?.appendingPathComponent("client.html").standardizedFileURL,
              message.frameInfo.request.url?.standardizedFileURL == file, client?.url?.standardizedFileURL == file else {
            replyHandler(nil, "Unavailable")
            return
        }
        SheetBridge.chooseFolder { selected in replyHandler(Self.replyPath(for: selected), nil) }
    }
}
