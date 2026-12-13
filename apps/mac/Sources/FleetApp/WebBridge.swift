import AppKit
import CoreFoundation
import Foundation
import WebKit
import FleetCore

enum WebResources {
    static func locateWebDirectory() -> URL? {
        let fm = FileManager.default
        if let appRes = Bundle.main.resourceURL?.appendingPathComponent("web"),
           fm.fileExists(atPath: appRes.appendingPathComponent("client.html").path) {
            return appRes
        }
        if let modRes = Bundle.module.url(forResource: "web", withExtension: nil),
           fm.fileExists(atPath: modRes.appendingPathComponent("client.html").path) {
            return modRes
        }
        let srcFallback = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .appendingPathComponent("Resources/web")
        if fm.fileExists(atPath: srcFallback.appendingPathComponent("client.html").path) {
            return srcFallback
        }
        return nil
    }
}

/// 浮在别的程序上面的窗口（抽屉、灵动岛）不当前台，第一下点击也要算数。
class FirstClickWebView: WKWebView {
    override var needsPanelToBecomeKey: Bool { (window as? ModulePanel)?.canBecomeKey ?? super.needsPanelToBecomeKey }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

private final class WeakMessageProxy: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?

    init(_ target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

@MainActor
final class WebBridge: NSObject, WKScriptMessageHandler, WKNavigationDelegate {
    let env: FleetEnv
    private struct QueuedMessage {
        let id: String
        let recipient: Member
        let local: Bool
        let text: String
    }
    private var queuedMessages: [QueuedMessage] = []
    private(set) var liveVendors: [String: String] = [:]
    weak var webView: WKWebView?

    weak var managementServer: BoardServer?
    var onDocumentReplaced: (() -> Void)?
    var onModuleMessage: (([String: Any], WKWebView) -> Void)?
    var onOpenTerminal: ((String, String) -> Void)?
    var onTerminalWindow: ((String, Bool) -> Void)?
    var onRevealReportSurface: (() -> Void)?
    var onOpenChat: ((String, String) -> Void)?
    /// 客户端里打开了某个成员的聊天（回到总览是 nil）。
    var onMemberOpened: ((String?) -> Void)?
    var onOpenItem: ((String, String, String) -> Void)?
    var onSetLang: ((String) -> Void)?
    var onReady: ((Int, Int) -> Void)?
    /// 页面加载完、成员和看板地址都推过去以后调用。
    var onPageLoaded: (() -> Void)?
    /// 各窗口自己的消息（抽屉开合、尺寸等），桥不认识的类型都交给它。
    var onRemoteMessage: ((String, [String: Any]) -> Void)?
    /// Outbound FleetRemote list and update messages also drive the screen-edge connection state.
    var onRemoteBoardEvent: ((String, Any?) -> Void)?
    /// The page's「来话设置」on an upstream row: open Settings at Connections & updates → Peer secretary.
    var onOpenPeerSettings: (() -> Void)?
    var supplementQuestion: ((String, String) -> PendingQuestion?)?
    /// 测试桩：替掉系统选文件夹框。给了就用它，没给就弹真的。
    var presentFolderPicker: (@MainActor (@escaping @MainActor (URL?) -> Void) -> Void)?
    /// 冒烟驱动开着时由 SmokeDriver.mount 设置：会开原生框、外部程序或新窗口的消息（选文件夹、导入事项、打开终端、打开文件、
    /// 添加／连接远程主机、终端单独窗口、导入舰队、新建舰长／书记）只交给它记一行日志、不执行。nil＝原行为不变。
    var blockNativeExits: (@MainActor (String) -> Void)?
    var drivesPrivateTmux = false
    var onSupplementAnswered: ((String) -> Void)?
    var onMatterSettled: ((String) -> Void)?
    var onMessage: ((String, [String: Any]) -> Void)?

    let openDeliveredFile: (URL) -> Bool
    private(set) var pageLoaded = false
    private var pageName: String?
    private var boardURL: URL?
    private var watchTimer: Timer?
    /// 停止轮询以后取数消息一律不处理：会话已经作废，在它上面建任务会抛 ObjC 异常，Swift 接不住。
    private var fetchStopped = false
    private lazy var fetchSession: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: cfg)
    }()

    init(env: FleetEnv, openDeliveredFile: @escaping (URL) -> Bool = { NSWorkspace.shared.open($0) }) {
        self.env = env
        self.openDeliveredFile = openDeliveredFile
        super.init()
        UsageStore.shared.observe { [weak self] in
            self?.pushRailUsage()
        }
    }

    func makeWebView(frame: NSRect, moduleWindows: Bool = false) -> WKWebView {
        let config = WKWebViewConfiguration()
        if DisplayEnvironment.suite != nil { config.websiteDataStore = .nonPersistent() }
        config.preferences.javaScriptCanOpenWindowsAutomatically = moduleWindows
        if moduleWindows {
            config.preferences.inactiveSchedulingPolicy = .none
            if let data = ModuleAppearance.resource, let json = String(data:data,encoding:.utf8) {
                config.userContentController.addUserScript(WKUserScript(source:"window.FleetModuleTokens = " + json,
                                                                        injectionTime:.atDocumentStart,forMainFrameOnly:true))
            }
        }
        // Cancel only WebKit's default menu. The event still reaches our own menu handlers.
        config.userContentController.addUserScript(WKUserScript(
            source: "window.addEventListener('contextmenu', event => event.preventDefault(), true)",
            injectionTime: .atDocumentStart, forMainFrameOnly: false))
        prepareLogging(on: config, sharing: nil)
        if ProcessInfo.processInfo.environment["STARFIX_WEB_LOG_PROBE"] == "1" {
            WebLogScript.installProbe(on: config.userContentController)
        }
        config.preferences.setValue(true, forKey: "allowFileAccessFromFileURLs")
        config.setValue(true, forKey: "allowUniversalAccessFromFileURLs")

        let view = FirstClickWebView(frame: frame, configuration: config)
        view.navigationDelegate = self
        view.setValue(false, forKey: "drawsBackground")
        self.webView = view
        return view
    }

    /// 主窗口、拆出去的模块和单独窗口共用这一份。控制器若是从已有网页拷来的，钩子已经在上面。
    func prepareLogging(on configuration: WKWebViewConfiguration, sharing existing: WKUserContentController?) {
        let controller = configuration.userContentController
        if let existing, controller === existing { return }
        WebLogScript.install(on: controller)
        controller.add(WeakMessageProxy(self), name: "fleet")
        controller.addScriptMessageHandler(BoardRequestHandler(self), contentWorld: .page, name: "boardRequest")
    }

    func loadPage(named fileName: String) {
        guard let webDir = WebResources.locateWebDirectory() else { return }
        pageName = fileName
        let fileURL = webDir.appendingPathComponent(fileName)
        webView?.loadFileURL(fileURL, allowingReadAccessTo: webDir)
    }

    func startApplyWatchPolling() {
        watchTimer?.invalidate()
        watchTimer = Timer.scheduledTimer(withTimeInterval: 65.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.pushApplyWatchStatus()
            }
        }
    }

    func stopPolling() {
        watchTimer?.invalidate()
        watchTimer = nil
        fetchStopped = true
        fetchSession.invalidateAndCancel()
    }

    func setBoardURL(_ url: URL) {
        self.boardURL = url
        if pageLoaded {
            pushBoardURL()
        }
    }

    func handleBoardRequest(_ message: WKScriptMessage, reply: @escaping (Any?, String?) -> Void) {
        guard message.webView === webView, message.frameInfo.isMainFrame,
              let file = WebResources.locateWebDirectory()?.appendingPathComponent("client.html").standardizedFileURL,
              message.frameInfo.request.url?.standardizedFileURL == file,
              webView?.url?.standardizedFileURL == file,
              let fields = message.body as? [String: Any], let raw = fields["url"] as? String,
              let url = URL(string: raw), let method = fields["method"] as? String,
              let base = boardURL, url.scheme == base.scheme, url.host == base.host, url.port == base.port,
              let server = managementServer else {
            reply(["status": 403, "body": [:]], nil)
            return
        }
        // 驱动只允许在私有 tmux 上新建 crew；其余写操作仍由入口拦下并登记。
        if let blockNativeExits, method != "GET" {
            guard drivesPrivateTmux, method == "POST", url.path(percentEncoded: true) == "/api/member-create",
                  url.query == nil, url.fragment == nil, let body = fields["body"] as? [String: Any],
                  body["role"] as? String == "crew", JSONSerialization.isValidJSONObject(body) else {
                blockNativeExits("boardRequest/" + url.lastPathComponent)
                reply(["status": 403, "body": [:]], nil)
                return
            }
        }
        let dismiss = method == "POST" && url.path == "/api/delivery-dismiss"
        let dismissal = dismiss ? DeliveryDismiss(body: fields["body"]) : nil
        if dismiss && dismissal == nil {
            reply(["status": 400, "body": ["error": "invalid_request"]], nil)
            return
        }
        var data: Data?
        if let obj = dismissal?.boardBody ?? fields["body"] {
            guard obj is [String: Any], JSONSerialization.isValidJSONObject(obj),
                  let bytes = try? JSONSerialization.data(withJSONObject: obj) else {
                reply(["status": 400, "body": [:]], nil)
                return
            }
            data = bytes
        }
        Task {
            do {
                let result = try await server.managementRequest(method: method, url: url, body: data)
                if let dismissal, result.status == 200 {
                    guard try dismissal.record(result, in: env) else {
                        reply(["status": 502, "body": ["error": "invalid_receipt"]], nil)
                        return
                    }
                    queuedMessages.removeAll { $0.id == dismissal.id && $0.recipient.key == dismissal.key }
                }
                if let image = result.image, let type = result.imageType {
                    reply(["status": result.status, "imageBase64": image.base64EncodedString(), "contentType": type], nil)
                } else {
                    reply(["status": result.status, "bodyJSON": result.bodyJSON], nil)
                }
            } catch {
                reply(nil, "Board request unavailable")
            }
        }
    }

    func pushFeatures() {
        guard pageLoaded else { return }
        var payload: [String: Any] = Dictionary(uniqueKeysWithValues:
            FleetFeature.allCases.map { ($0.rawValue, $0.enabled) })
        payload["sessionFlagSide"] = DisplayEnvironment.preferences.sessionFlagSide.rawValue
        invoke("Fleet", "setFeatures", payload)
    }

    func refreshMembers() {
        guard pageLoaded else { return }
        pushMembers()
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.scheme == "fleet-delivery" {
            if navigationAction.navigationType == .linkActivated, navigationAction.sourceFrame.isMainFrame,
               let path = String(url.absoluteString.dropFirst("fleet-delivery:".count)).removingPercentEncoding {
                DeliveredFile.open(path, using: openDeliveredFile)
            }
            decisionHandler(.cancel)
            return
        }
        let decision = WebNavigation.decide(
            url: url,
            webDirectory: WebResources.locateWebDirectory(),
            userActivatedLink: navigationAction.navigationType == .linkActivated
        )
        switch decision {
        case .allow:
            decisionHandler(.allow)
        case .openExternally:
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
        case .cancel:
            decisionHandler(.cancel)
        }
    }

    private func invalidateDocument() {
        guard pageLoaded else { return }
        pageLoaded = false
        onDocumentReplaced?()
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        invalidateDocument()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        FleetLog.error(FleetLog.webContent, "网页进程退出 页面 \(WebErrorLog.pageName(url: webView.url, fallback: pageName))")
        invalidateDocument()
        // A fresh process also needs read access to the sibling scripts and stylesheets.
        if let pageName { loadPage(named: pageName) }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        pageLoaded = true
        pushFeatures()
        pushMembers()
        pushRailUsage()
        pushApplyWatchStatus()
        if boardURL != nil {
            pushBoardURL()
        }
        onPageLoaded?()
    }

    /// 调网页里 `window.<object>.<method>(arg)`；参数走 JSON 序列化，不拼原文。
    func invoke(_ object: String, _ method: String, _ arg: Any?) {
        if object == "FleetRemote" { onRemoteBoardEvent?(method, arg) }
        var argLiteral = ""
        if let arg {
            guard let data = try? JSONSerialization.data(withJSONObject: arg, options: [.fragmentsAllowed]),
                  let str = String(data: data, encoding: .utf8) else { return }
            argLiteral = str
        }
        webView?.evaluateJavaScript("window.\(object) && window.\(object).\(method)(\(argLiteral));", completionHandler: nil)
    }

    /// 冒烟驱动开着就拦下这条会开原生框或外部程序的消息（回 true）；没开回 false，照常执行。
    private func nativeExitBlocked(_ name: String) -> Bool {
        guard let blockNativeExits else { return false }
        blockNativeExits(name)
        return true
    }

    /// 冒烟驱动开着时的入口闸门（默认拒绝）：type 在放行表里回 false 照常往下走；不在就让 record 记一次、回 true。
    /// moduleLayout 按子命令放行（moduleLayoutAllowedWhileDriving），拦下的记成 "moduleLayout/<子命令>"。
    private func blockedWhileDriving(_ type: String, body: [String: Any], record: @MainActor (String) -> Void) -> Bool {
        if type == "moduleLayout" {
            let command = (body["command"] as? String) ?? ""
            if command == "dockRail", let field = Self.dockRailBlockedFieldsWhileDriving.first(where: { body[$0] != nil }) {
                record("moduleLayout/dockRail." + field)
                return true
            }
            if Self.moduleLayoutAllowedWhileDriving.contains(command) { return false }
            record("moduleLayout/" + command)
            return true
        }
        if Self.allowedWhileDriving.contains(type) { return false }
        record(type)
        return true
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "fleet",
              let body = message.body as? [String: Any],
              let type = body["type"] as? String else {
            return
        }
        // 驱动开着时默认拒绝：只放行 allowedWhileDriving（moduleLayout 看子命令），其余交 blockNativeExits 记一次就回。
        // 驱动没开（nil）时沿用常规路径。
        if let blockNativeExits, blockedWhileDriving(type, body: body, record: blockNativeExits) { return }

        if type == "webError" {
            recordWebError(body, from: message.webView)
            return
        }

        if type == "moduleLayout", message.frameInfo.isMainFrame, let source = message.webView {
            onModuleMessage?(body, source)
            return
        }
        guard message.webView === webView else { return }
        switch type {
        case "remoteAdd", "remoteEdit", "remoteConnect", "remoteDisconnect", "remoteRemove", "remoteMember",
             "remoteAnnounce", "remoteSay", "remotePeerRegister", "remotePeerUnregister", "remotePeerPush":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            // 添加远程主机弹模态框和选私钥框；连接远程主机、同事书记发话和推送更新都会起 ssh。冒烟驱动开着时只记日志。
            if type == "remoteAdd", nativeExitBlocked("remoteAdd") { return }
            if type == "remoteEdit", nativeExitBlocked("remoteEdit") { return }
            if type == "remoteConnect", nativeExitBlocked("remoteConnect") { return }
            if type == "remotePeerPush", nativeExitBlocked("remotePeerPush") { return }
            onRemoteMessage?(type, body)
        case "peerSay":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            // 外舰书记发话会起 ssh：冒烟驱动开着时只记日志（第二层，同原来的 remotePeerSay）。
            if nativeExitBlocked("peerSay") { return }
            PeerChatBridge.handle(body, env: env) { [weak self] reply in self?.webView?.evaluateJavaScript(reply.script, completionHandler: nil) }
        case "openPeerSettings":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            onOpenPeerSettings?()
        case "importMatters":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            if nativeExitBlocked("importMatters") { return }
            MatterImport.pick(env: env, window: webView?.window) { [weak self] note in
                self?.invoke("FleetClient", "matterChanged", note)
            }
        case "dockQuestions", "dockAnswer", "dockDismiss":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            onMessage?(type, body)
        case "matterAck", "matterAnswer", "matterDismiss":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html" else { return }
            let matterID = body["id"] as? String ?? ""
            MatterJournal.perform(body, env: env, onOutcome: { [weak self] outcome in
                guard let self, outcome == .answered, type == "matterAnswer" || type == "matterDismiss" else { return }
                self.onMatterSettled?("matter:" + matterID)
            }) { [weak self] note in
                guard let self else { return }
                invoke("FleetClient", "matterChanged", ["id":matterID, "note":note, "busy":MatterJournal.sending(matterID, in: env)])
            }

        case "answer":
            guard let qid = body["qid"] as? String,
                  let answer = body["answer"] as? String,
                  !qid.isEmpty else { return }
            do {
                try AskInbox.append(qid: qid, answer: answer, at: Date(), to: env.askInbox)
            } catch {
                FleetLog.error(FleetLog.board, "答复落盘失败 qid=\(qid): \(error.localizedDescription)")
            }
            pushApplyWatchStatus()

        case "say":
            let msgId = (body["id"] as? String) ?? ""
            if let room = body["room"] as? NSNumber, CFGetTypeID(room) == CFBooleanGetTypeID(), room.boolValue {
                guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html",
                      let key = body["to"] as? String, OwnerRoomBoardPage.validMember(key),
                      msgId.range(of: #"\A[A-Za-z0-9._-]{1,80}\z"#, options: .regularExpression) != nil else {
                    pushDeliveryResult(id: msgId, status: "owner-room-disabled")
                    return
                }
                guard let text = body["text"] as? String,
                      !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                    pushDeliveryResult(id: msgId, status: "failed")
                    return
                }
                guard text.utf8.count <= Delivery.roomMessageMaximumBytes else {
                    pushDeliveryResult(id: msgId, status: "message-too-large")
                    return
                }
                handleSay(id: msgId, text: text, plainText: text, to: key, room: true)
                return
            }
            guard let text = body["text"] as? String, !text.isEmpty else { return }
            if body["to"] != nil {
                guard let to = body["to"] as? String, !to.isEmpty else {
                    pushDeliveryResult(id: msgId, status: "failed")
                    return
                }
                UsageStore.shared.record(to)
                if body["questionID"] != nil {
                    guard fleetFeatures.supplement.enabled, let qid = body["questionID"] as? String,
                          let question = supplementQuestion?(qid, to), let raw = body["answerText"] as? String,
                          !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                        pushDeliveryResult(id: msgId, status: "failed"); return
                    }
                    let quoted = "关于你提的『" + question.stem + "』（" + qid + "）：" + raw
                    guard body["plainText"] as? String == quoted, text.hasPrefix(quoted.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                        pushDeliveryResult(id: msgId, status: "failed"); return
                    }
                    handleSupplement(id: msgId, question: question, raw: raw, text: text, plainText: quoted, to: to)
                } else {
                    handleSay(id: msgId, text: text, plainText: body["plainText"] as? String, to: to)
                }
                return
            }
            handleSay(id: msgId, text: text, plainText: body["plainText"] as? String)

        case "openOwnerRoomFile":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html",
                  let id = body["id"] as? String, let key = body["member"] as? String, OwnerRoomBoardPage.validMember(key),
                  let row = body["row"] as? String, let index = body["index"] as? Int, index >= 0,
                  let rev = body["rev"] as? Int, rev > 0 else { return }
            if nativeExitBlocked("openOwnerRoomFile") { return }
            Task {
                guard let page = await ownerRoomPage(key: key, since: rev - 1) else {
                    invoke("FleetClient", "ownerRoomFileResult", ["id": id, "missing": false])
                    return
                }
                let attachment = page.attachment(row: row, index: index)
                if let attachment, attachment.ok {
                    if attachment.kind == "image" {
                        DeliveredFile.openRoomImage(attachment.path, using: openDeliveredFile)
                    } else {
                        DeliveredFile.open(attachment.path, using: openDeliveredFile)
                    }
                }
                let missing = attachment.map { !$0.ok || !FileManager.default.fileExists(atPath: $0.path) } ?? true
                invoke("FleetClient", "ownerRoomFileResult", ["id": id, "missing": missing])
            }

        case "sendQueuedNow":
            guard let id = body["id"] as? String else { return }
            guard let index = queuedMessages.firstIndex(where: { $0.id == id && !$0.local }) else {
                invoke("FleetClient", "queueResult", ["id": id, "status": "queue-changed"])
                return
            }
            let queued = queuedMessages.remove(at: index)
            let sameQueue = Set(queuedMessages.filter {
                !$0.local && $0.recipient.key == queued.recipient.key && $0.recipient.iterm == queued.recipient.iterm
                    && $0.recipient.backend == queued.recipient.backend && $0.recipient.tmuxSession == queued.recipient.tmuxSession
            }.map(\.id))
            Task {
                let result = await Delivery.send(env, to: queued.recipient, text: queued.text, sendQueuedNow: true, liveVendor: liveVendors[queued.recipient.key])
                let status: String
                switch result {
                case .delivered:
                    status = "send-now-requested"
                    queuedMessages.removeAll { sameQueue.contains($0.id) }
                    for other in sameQueue {
                        invoke("FleetClient", "queueResult", ["id": other, "status": "queue-updated"])
                    }
                case .unconfirmed: status = "send-now-unconfirmed"
                default: status = "queue-changed"
                }
                invoke("FleetClient", "queueResult", ["id": id, "status": status])
            }

        // 把排队的纸飞机拽回输入框：真从对方那里撤掉，撤掉了才把原文还给网页。
        case "recallQueued":
            guard message.frameInfo.isMainFrame, let id = body["id"] as? String else { return }
            guard let queued = queuedMessages.first(where: { $0.id == id }) else {
                invoke("FleetClient", "recallResult", ["id": id, "status": "failed", "reason": "这句不是这次打开后从这里发的，撤不了"])
                return
            }
            Task {
                var reply: [String: Any] = ["id": id]
                switch await Delivery.recall(env, id: id) {
                case .recalled(let text):
                    queuedMessages.removeAll { $0.id == id }
                    try? OwnerChat.append(from: "负责人", to: queued.recipient.name, text: "（已撤回，没发出去）\(queued.text)",
                                          at: Date(), file: env.ownerChat)
                    reply["status"] = "recalled"
                    reply["text"] = text
                case .delivered:
                    queuedMessages.removeAll { $0.id == id }
                    reply["status"] = "delivered"
                case .failed(let reason):
                    reply["status"] = "failed"
                    reply["reason"] = reason
                }
                invoke("FleetClient", "recallResult", reply)
            }

        case "openTerminal":
            guard let key = body["key"] as? String, !key.isEmpty else { return }
            let name = (body["name"] as? String) ?? key
            if nativeExitBlocked("openTerminal") { return }
            onOpenTerminal?(key, name)

        case "terminalWindow":
            guard let key = body["key"] as? String else { return }
            if nativeExitBlocked("terminalWindow") { return }
            onTerminalWindow?(key, body["besideChat"] as? Bool == true)

        case "revealReportSurface":
            if nativeExitBlocked("revealReportSurface") { return }
            onRevealReportSurface?()

        case "openChat":
            guard let key = body["key"] as? String, !key.isEmpty else { return }
            let name = (body["name"] as? String) ?? key
            onOpenChat?(key, name)

        case "memberOpened":
            let key = (body["key"] as? String) ?? ""
            if !key.isEmpty { UsageStore.shared.record(key) }
            onMemberOpened?(key.isEmpty ? nil : key)

        case "setLang":
            let lang = (body["lang"] as? String) == "en" ? "en" : "zh"
            onSetLang?(lang)

        case "openItem":
            let kind = (body["kind"] as? String) ?? ""
            guard !kind.isEmpty else { return }
            let id = (body["id"] as? String) ?? ""
            let name = (body["name"] as? String) ?? ""
            if nativeExitBlocked("openItem") { return }
            onOpenItem?(kind, id, name)

        case "fetchBoard":
            guard let raw = body["url"] as? String, let url = URL(string: raw) else { return }
            handleFetch(url: url, receive: "receiveBoard")

        // 网页直接取不到额度（文件页跨源）时，由原生代取一次再推回网页。
        case "fetchUsage":
            guard fleetFeatures.quota.enabled || fleetFeatures.tokens.enabled else { return }
            guard let raw = body["url"] as? String, let url = URL(string: raw) else { return }
            handleFetch(url: url, receive: "receiveUsage")

        case "fetchTranscript":
            guard let raw = body["url"] as? String, let url = URL(string: raw) else { return }
            let requestId = body["id"] as? String
            handleFetch(url: url, receive: "receiveTranscript", id: requestId)

        case "setModel", "setEffort", "setAutoHandoff", "setRole", "setHandoffPercent", "setTeamHandoffPercent":
            let id = (body["id"] as? String) ?? ""
            guard let request = SessionSwitch(type: type, body: body) else {
                pushSwitchResult(id: id, result: .failed("切换参数不完整或无效"))
                return
            }
            let environment = env
            let refreshRoster = type == "setRole"
            Task { [weak self] in
                let result = await request.apply(environment)
                self?.pushSwitchResult(id: id, result: result)
                if refreshRoster, case .delivered = result {
                    self?.refreshMembers()
                }
            }

        // Gemini 桌面版成员改工作文件夹：弹系统选文件夹框，选完跑 fleet-member set --cwd。
        case "pickFolder":
            guard message.frameInfo.isMainFrame, webView?.url?.lastPathComponent == "client.html",
                  let id = body["id"] as? String, !id.isEmpty,
                  let key = body["key"] as? String, !key.isEmpty else { return }
            if nativeExitBlocked("pickFolder") { return }
            let pick = presentFolderPicker ?? SheetBridge.chooseFolder
            pick { [weak self] url in
                guard let self else { return }
                guard let url else {
                    self.invoke("FleetClient", "cwdResult", ["id": id, "cancelled": true])
                    return
                }
                let environment = self.env
                Task { [weak self] in
                    do {
                        try await FleetMembers(environment).setCwd(key, cwd: url.path)
                        self?.invoke("FleetClient", "cwdResult", ["id": id, "ok": true])
                        self?.refreshMembers()
                    } catch {
                        let reason = (error as? FleetMemberError)?.message ?? error.localizedDescription
                        self?.invoke("FleetClient", "cwdResult", ["id": id, "ok": false, "error": reason])
                    }
                }
            }

        // 粘贴或拖进来的图片、文件：存到舰队文件夹下，把路径交回网页，随话一起发（终端里的代理按路径读）。
        case "saveAttachment":
            let id = (body["id"] as? String) ?? ""
            let name = (body["name"] as? String) ?? ""
            let mime = (body["mime"] as? String) ?? ""
            var reply: [String: Any] = ["id": id, "path": ""]
            if let raw = body["data"] as? String, let data = Data(base64Encoded: raw) {
                do {
                    reply["path"] = try Attachments.save(data, name: name, mime: mime, env: env).path
                } catch Attachments.SaveError.tooLarge {
                    reply["error"] = "tooLarge"
                } catch {
                    reply["error"] = "failed"
                }
            } else {
                reply["error"] = "failed"
            }
            invoke("FleetClient", "attachmentSaved", reply)

        case "ready":
            let members = (body["members"] as? Int) ?? ((body["members"] as? NSNumber)?.intValue ?? 0)
            let questions = (body["questions"] as? Int) ?? ((body["questions"] as? NSNumber)?.intValue ?? 0)
            onReady?(members, questions)

        // 导入舰队、新建舰长／书记：开表单窗（选文件夹框、把程序叫到前台）。冒烟驱动开着时只记日志。
        case "importFleet", "newCaptain", "newSecretary":
            if type == "importFleet", nativeExitBlocked("importFleet") { return }
            if type == "newCaptain", nativeExitBlocked("newCaptain") { return }
            if type == "newSecretary", nativeExitBlocked("newSecretary") { return }
            onMessage?(type, body)

        default:
            onMessage?(type, body)
        }
    }

    private func recordWebError(_ body: [String: Any], from view: WKWebView?) {
        guard let message = body["message"] as? String else { return }
        let file = body["file"] as? String ?? ""
        let line = Self.scriptInt(body["line"])
        let page = WebErrorLog.pageName(url: view?.url, fallback: pageName)
        guard let text = WebErrorGate.shared.accept(message: message, page: page, file: file, line: line) else { return }
        FleetLog.error(FleetLog.web, text)
    }

    static func sayStatus(_ result: DeliveryResult, backend: String?, effectiveFamily: String) -> String {
        if backend?.hasSuffix("-desktop") == true {
            switch result {
            case .delivered: return "desktop-delivered"
            case .queued: return "desktop-queued"
            case .unconfirmed: return Self.sayStatus(result)
            default: return "desktop-failed"
            }
        }
        if result == .queued && effectiveFamily == "codex" {
            return "queued-wait"
        }
        return Self.sayStatus(result)
    }

    private func handleSay(id: String, text: String, plainText: String?, to key: String? = nil, room: Bool = false) {
        Task {
            let reply = await sendWithReceipt(id: id, text: text, plainText: plainText, to: key, room: room)
            pushDeliveryResult(id: id, status: reply.status, queuedFor: reply.queuedFor, deliveredKey: reply.deliveredKey)
        }
    }

    private func handleSupplement(id: String, question: PendingQuestion, raw: String, text: String, plainText: String, to key: String) {
        let qid = question.qid
        let journalID = qid.hasPrefix("matter:") ? String(qid.dropFirst(7)) : qid
        let body: [String: Any] = ["id":journalID, "member":key, "text":raw, "question":question.stem,
                                  "message":"【负责人答】" + question.stem + " → " + raw]
        var result = (status: "failed", queuedFor: Optional<String>.none)
        var deliveryAttempted = false
        MatterJournal.perform(body, env: env, terminalQuestion: question.fromTerminal, deliverSupplement: { recipient in
            guard self.supplementQuestion?(qid, key) == question else { return "failed" }
            deliveryAttempted = true
            if question.fromTerminal, let option = question.options.first(where: { $0.value == "other" }) {
                let ok = await question.deliver(to: self.env, option: option, text: text)
                result = (ok ? "delivered" : "failed", nil)
            } else {
                result = await self.send(id: id, text: text, plainText: plainText, to: recipient)
            }
            return result.status.replacingOccurrences(of: "desktop-", with: "")
        }, onOutcome: { outcome in
            if outcome == .answered { self.onSupplementAnswered?(qid) }
            let accepted = ["delivered", "queued", "queued-wait", "desktop-delivered", "desktop-queued"].contains(result.status)
            let finalStatus: String
            if outcome == .saveFailed {
                finalStatus = "answer-save-failed"
            } else if outcome == .answered && !deliveryAttempted {
                finalStatus = "answer-saved"
            } else if outcome != .answered && (accepted || !deliveryAttempted) {
                finalStatus = !deliveryAttempted ? "answer-save-failed" : "unconfirmed"
            } else {
                finalStatus = result.status
            }
            self.pushDeliveryResult(id: id, status: finalStatus, queuedFor: result.queuedFor)
        }, refresh: { _ in })
    }

    func send(id: String, text: String, plainText: String?, to key: String?) async -> (String, String?) {
        let reply = await sendWithReceipt(id: id, text: text, plainText: plainText, to: key)
        return (reply.status, reply.queuedFor)
    }

    private func ownerRoomPage(key: String, since: Int? = nil) async -> OwnerRoomBoardPage? {
        guard let boardURL, let server = managementServer,
              var components = URLComponents(url: boardURL, resolvingAgainstBaseURL: false) else { return nil }
        components.path = "/api/owner-room/log"
        components.queryItems = [URLQueryItem(name: "member", value: key)]
        if let since { components.queryItems?.append(URLQueryItem(name: "since", value: String(since))) }
        guard let url = components.url,
              let response = try? await server.managementRequest(method: "GET", url: url, body: nil),
              response.status == 200, self.boardURL == boardURL else { return nil }
        return OwnerRoomBoardPage.authorized(response.json, member: key)
    }

    private func sendWithReceipt(id: String, text: String, plainText: String?, to key: String?, room: Bool = false) async -> (status: String, queuedFor: String?, deliveredKey: String?) {
        guard let recipient = Delivery.recipient(env, key: key) else {
            if room { return ("owner-room-disabled", nil, nil) }
            return (Self.sayStatus(Delivery.missingRecipient(env, key: key)), nil, nil)
        }
        guard recipient.backend != "cursor-desktop" else { return ("desktop-readonly", nil, nil) }
        var message = text
        let cloud = recipient.executionLocation == .cloud
        if cloud {
            guard let typed = plainText, !typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  let webView else {
                return ("desktop-failed", nil, nil)
            }
            if fleetFeatures.cloudConfirm.enabled {
                let confirmed = try? await webView.callAsyncJavaScript(
                    "return await window.MemberChat.confirmCloud(document.getElementById('cloudSendDialog'), recipient, text, window.FleetModules?.activeComposerAnchor?.() || window.FleetModules?.find('memberInput'))",
                    arguments: ["recipient": recipient.name, "text": typed], in: nil, contentWorld: .page)
                guard confirmed as? Bool == true else {
                    return ("desktop-failed", nil, nil)
                }
            }
            guard Delivery.recipient(env, key: key) == recipient else {
                return ("desktop-failed", nil, nil)
            }
            message = typed
        }
        var template: String?
        if room {
            guard let page = await ownerRoomPage(key: recipient.key), let authorized = page.replyTemplate,
                  Delivery.recipient(env, key: key) == recipient else {
                return ("owner-room-disabled", nil, nil)
            }
            template = authorized
            UsageStore.shared.record(recipient.key)
        }
        let outcome = await Delivery.sendWithOutcome(
            env, to: recipient, text: message, cloudConfirmed: cloud, requestID: id,
            liveVendor: liveVendors[recipient.key], roomTemplate: template
        )
        let result = outcome.result
        let effectiveFamily = outcome.effectiveFamily
        if result.isQueued && !room {
            // The page can refer only to a receipt issued by this bridge.
            // Keep the resolved terminal even if the main captain changes.
            queuedMessages.removeAll { $0.id == id }
            if queuedMessages.count >= 100 { queuedMessages.removeFirst() }
            queuedMessages.append(QueuedMessage(id: id, recipient: recipient, local: result == .locallyQueued, text: text))
        }
        let status = Self.sayStatus(result, backend: recipient.backend, effectiveFamily: effectiveFamily)
        let queuedFor = result == .queued && ["claude", "agy"].contains(effectiveFamily) ? recipient.name : nil
        let direct = Delivery.hasDirectReceipt(result, recipient: recipient, effectiveFamily: effectiveFamily)
            && Delivery.canTrackDirectText(message)
        return (status, room ? nil : queuedFor, !room && direct ? recipient.key : nil)
    }

    private func handleFetch(url: URL, receive: String, id: String? = nil) {
        guard !fetchStopped,
              BoardFetch.isAllowed(url),
              ["receiveBoard", "receiveUsage", "receiveTranscript"].contains(receive) else {
            if receive == "receiveTranscript",
               let script = Self.fetchCallbackScript(receive: receive, id: id, literal: nil) {
                webView?.evaluateJavaScript(script, completionHandler: nil)
            }
            return
        }
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = url.path.hasSuffix("/transcripts") ? 8.0 : 2.0
        let session = fetchSession
        let requestId = id

        Task { [weak self] in
            // stopPolling() 之后会话已作废，这里再判一次，堵住「消息已到、Task 还没跑」的缝。
            guard let self, !self.fetchStopped else { return }
            var literal: String?
            var boardVendors: [String: String]?
            do {
                // 任务就在这段同步代码里建：换掉 `data(for:)` 是因为它先跳线程再建任务，
                // 那半步里 stopPolling() 能把会话作废掉，抛出的 ObjC 异常 Swift 接不住。
                let (data, response) = try await withCheckedThrowingContinuation {
                    (continuation: CheckedContinuation<(Data, URLResponse), Error>) in
                    let task = session.dataTask(with: request) { data, response, error in
                        if let error {
                            continuation.resume(throwing: error)
                        } else if let data, let response {
                            continuation.resume(returning: (data, response))
                        } else {
                            continuation.resume(throwing: URLError(.badServerResponse))
                        }
                    }
                    task.resume()
                }
                if let http = response as? HTTPURLResponse,
                   http.statusCode == 200 || (receive == "receiveTranscript" && [400, 500, 504].contains(http.statusCode)) {
                    literal = BoardFetch.scriptLiteral(from: data)
                    if receive == "receiveBoard" && http.statusCode == 200 {
                        boardVendors = Self.extractLiveVendors(from: data)
                    }
                }
            } catch let error as URLError where error.code == .timedOut && receive == "receiveTranscript" {
                literal = #"{"reason":"读取聊天记录超时，稍后会重试"}"#
            } catch {
                literal = nil
            }
            guard let script = Self.fetchCallbackScript(receive: receive, id: requestId, literal: literal) else {
                return
            }
            let nextVendors = boardVendors
            await MainActor.run { [weak self] in
                if let nextVendors { self?.liveVendors = nextVendors }
                self?.webView?.evaluateJavaScript(script, completionHandler: nil)
            }
        }
    }

    private func pushApplyWatchStatus() {
        Task { [weak self] in
            let running = await ApplyWatch.isRunningAsync()
            let literal = running ? "true" : "false"
            self?.webView?.evaluateJavaScript("window.Fleet && window.Fleet.setApplyWatch(\(literal));", completionHandler: nil)
        }
    }

    private func pushBoardURL() {
        guard let url = boardURL else { return }
        let escaped = Self.jsStringLiteral(url.absoluteString)
        webView?.evaluateJavaScript("window.Fleet && window.Fleet.setBoard(\(escaped));", completionHandler: nil)
    }

    private func pushDeliveryResult(id: String, status: String, queuedFor: String? = nil, deliveredKey: String? = nil) {
        let idLit = Self.jsStringLiteral(id)
        let locallyQueued = status == "queued" && queuedMessages.contains { $0.id == id && $0.local }
        let stLit = Self.jsStringLiteral(locallyQueued ? "queued-local" : status)
        let target = queuedFor.map(Self.jsStringLiteral) ?? "null"
        let keyArgument = deliveredKey.map { ", " + Self.jsStringLiteral($0) } ?? ""
        webView?.evaluateJavaScript("window.Fleet && window.Fleet.deliveryResult(\(idLit), \(stLit), \(target)\(keyArgument));", completionHandler: nil)
    }
}
