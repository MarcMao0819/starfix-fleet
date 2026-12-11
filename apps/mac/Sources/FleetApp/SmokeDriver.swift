import AppKit
import Darwin
import Foundation
import FleetCore
import OSLog
import WebKit

/// 发版前冒烟用的驱动口子。四个条件同时满足才开：FLEET_PREFERENCES_SUITE 以 RSMOKE- 开头、
/// FLEET_RSMOKE_DRIVER=1、FLEET_HOME 和 HOME 都在系统临时目录下（页面上的语言按钮会写 $HOME，所以 HOME 也锁）。
/// 任一不满足，监听器连建都不建。只听 $FLEET_HOME/.rsmoke/driver.sock（目录 0700、套接字 0600），
/// 不开网络端口。动作是一张固定白名单：参数走 callAsyncJavaScript 的原生 arguments 绑定，
/// 模板是写死的常量，一个字不拼，跑在独立的 content world 里；不给任意 JS，不合成指针事件，链接一律不许点。
/// 口子开着时，主窗口网页上会开原生框或外部程序的出口全部关掉（见 blockNativeExits）。
/// 驱动开着时顶替 MemberWorkspacePicker 的消息口：经 WebBridge.blockNativeExits 记一次，回空串，页面当用户取消。
@MainActor
final class BlockedMemberWorkspace: NSObject, WKScriptMessageHandlerWithReply {
    private weak var bridge: WebBridge?

    init(bridge: WebBridge) { self.bridge = bridge }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        bridge?.blockNativeExits?("memberWorkspace")
        replyHandler("", nil)
    }
}

@MainActor
enum SmokeDriver {
    nonisolated static let flag = "FLEET_RSMOKE_DRIVER"
    nonisolated static let suiteKey = "FLEET_PREFERENCES_SUITE"
    nonisolated static let suitePrefix = "RSMOKE-"
    nonisolated static let directoryName = ".rsmoke"
    nonisolated static let socketName = "driver.sock"
    /// 一条连接从连上（或收到整行）起这么久还没办完就回 timeout，晚到的结果丢掉。
    nonisolated static let requestTimeout: TimeInterval = 10
    /// 一行请求的上限（text 16 KiB 经 JSON 转义最多约 96 KiB，留足余量）。
    nonisolated static let maxLineBytes = 128 * 1024
    private static let logger = Logger(subsystem: FleetLog.subsystem, category: "smokedriver")

    enum Activation: Equatable {
        case disabled(reason: String)
        case enabled(home: URL, socket: URL)
    }

    /// 系统临时目录：mktemp -d 落的 temporaryDirectory、/tmp（解成 /private/tmp）。不认 TMPDIR：
    /// 它能被设成任何绝对路径（/var/tmp、家目录），认了口径就失守。
    /// 两边都先解软链再比前缀；只认下级目录，等于根本身不算。不含 /var/tmp。
    static func temporaryRoots(environment: [String: String] = ProcessInfo.processInfo.environment) -> [URL] {
        let paths = [FileManager.default.temporaryDirectory.path, "/tmp"]
        var seen = Set<String>()
        return paths.map { URL(fileURLWithPath: $0).standardizedFileURL.resolvingSymlinksInPath() }
            .filter { seen.insert($0.path).inserted }
    }

    /// 两个变量都满足、FLEET_HOME 只认环境变量且在临时目录下、HOME 也在临时目录下，才回 enabled。
    /// 没给 FLEET_HOME 时程序会退回保存设置里的正式目录，这里当没给，拒绝。
    /// HOME 不在临时目录下整个口子不开：页面上的语言按钮走的是同一个写盘入口，会写正式 settings.json。
    static func activation(environment: [String: String], temporaryRoots roots: [URL]? = nil) -> Activation {
        let roots = roots ?? temporaryRoots(environment: environment)
        let suite = environment[suiteKey]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard suite.hasPrefix(suitePrefix) else { return .disabled(reason: "no_suite") }
        guard environment[flag] == "1" else { return .disabled(reason: "no_flag") }
        guard let home = temporaryPath(environment["FLEET_HOME"], roots: roots) else {
            return .disabled(reason: "home_missing_or_not_temporary")
        }
        guard temporaryPath(environment["HOME"], roots: roots) != nil else {
            return .disabled(reason: "user_home_not_temporary")
        }
        let socket = home.appendingPathComponent(directoryName).appendingPathComponent(socketName)
        guard socket.path.utf8.count < 104 else { return .disabled(reason: "path_too_long") }
        return .enabled(home: home, socket: socket)
    }

    private static func temporaryPath(_ raw: String?, roots: [URL]) -> URL? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), raw.hasPrefix("/") else { return nil }
        let url = URL(fileURLWithPath: raw).standardizedFileURL.resolvingSymlinksInPath()
        guard roots.contains(where: { url.path.hasPrefix($0.path + "/") }) else { return nil }
        return url
    }

    private static func privateTmuxSocket(_ raw: String?, roots: [URL]) -> Bool {
        guard let socket = temporaryPath(raw, roots: roots) else { return false }
        let liveDirectory = "tmux-\(getuid())"
        return !roots.contains { root in
            let livePath = root.appendingPathComponent(liveDirectory, isDirectory: true).path
            return socket.path == livePath || socket.path.hasPrefix(livePath + "/")
        }
    }

    /// AppDelegate 启动处唯一一行调的就是它。不满足条件回 nil，不建目录、不建套接字、不注册任何东西。
    /// 正式实例两个变量都没设，连日志都没有；有人设了专用变量却没开成才记一行，不带路径。
    static func mount(session: FleetSession, environment: [String: String] = ProcessInfo.processInfo.environment) -> SmokeDriverListener? {
        switch activation(environment: environment) {
        case .disabled(let reason):
            if environment[flag] == "1" { FleetLog.error(logger, "RSMOKE 驱动拒绝开启：\(reason)") }
            return nil
        case .enabled(let home, let socket):
            if let client = session.previewClient { blockNativeExits(on: client, environment: environment) }
            let perform: SmokeDriverListener.Perform = { request in
                // 主窗口若被重建，缝要跟到新窗口上：每次动作前再装一遍（装过的跳过）
                if let client = session.previewClient { blockNativeExits(on: client, environment: environment) }
                return try await SmokeDriver.perform(request, targets: session.smokeTargets())
            }
            do {
                let listener = try SmokeDriverListener(socketURL: socket, home: home, perform: perform)
                listener.start()
                FleetLog.error(logger, "RSMOKE 驱动已开启，只听本地套接字")
                return listener
            } catch let error as SmokeDriverListener.OpenError {
                FleetLog.error(logger, "RSMOKE 驱动没开起来：\(error.rawValue)")
                return nil
            } catch {
                FleetLog.error(logger, "RSMOKE 驱动没开起来：unknown")
                return nil
            }
        }
    }

    /// 口子开着时，主窗口网页上会开原生框或外部程序的出口全部关掉，只记一行日志：
    /// 文件框走 ModuleWindows 已有的测试缝，立刻 finish(nil)；选文件夹、导入事项、打开终端、打开文件
    /// 走 WebBridge 的 blockNativeExits，消息到了就拦下、不执行。装过的窗口不重装。
    static func blockNativeExits(on client: ClientWindow, environment: [String: String] = [:]) {
        guard client.bridge.blockNativeExits == nil else { return }
        let roots = temporaryRoots(environment: environment)
        client.bridge.drivesPrivateTmux = privateTmuxSocket(environment["FLEET_TMUX_SOCKET"], roots: roots)
        client.bridge.blockNativeExits = { name in FleetLog.error(logger, "RSMOKE 驱动拦下原生出口：\(name)") }
        client.modules.presentOpenPanel = { _, finish in
            FleetLog.error(logger, "RSMOKE 驱动拦下原生出口：openPanel")
            finish(nil)
            return {}
        }
        // 「新增成员」→「选择文件夹…」走 ClientWindow 另挂的消息口 memberWorkspace，不经 WebBridge：
        // 把这个口子换成只记拦截、回空的，页面照「用户取消选择」处理，不弹框、不激活程序。
        replaceMemberWorkspaceHandler(on: client)
    }

    /// 先 remove 再 add（API 规定同名不先删就加是错误）。换上的口子经 WebBridge.blockNativeExits 记一次、回空串，
    /// 等于 MemberWorkspacePicker 用户取消时的答复。只动这个口子，ClientWindow、MemberWorkspacePicker 都不改。
    static func replaceMemberWorkspaceHandler(on client: ClientWindow) {
        guard let web = client.bridge.webView else { return }
        let controller = web.configuration.userContentController
        controller.removeScriptMessageHandler(forName: "memberWorkspace", contentWorld: .page)
        controller.addScriptMessageHandler(BlockedMemberWorkspace(bridge: client.bridge), contentWorld: .page, name: "memberWorkspace")
    }

    // MARK: - 请求

    nonisolated enum SmokeError: String, Error, Sendable {
        case badJSON = "bad_json"
        case tooLarge = "too_large"
        case unknownAction = "unknown_action"
        case badParams = "bad_params"
        case badTarget = "bad_target"
        case timeout = "timeout"
        case jsError = "js_error"
        case linkClickForbidden = "link_click_forbidden"
        case notFound = "not_found"
        case ambiguous = "ambiguous"
        case notClickable = "not_clickable"
        case notEditable = "not_editable"
    }

    nonisolated enum Request: Equatable, Sendable {
        case query(target: String, selector: String)
        case click(target: String, selector: String)
        case setValue(target: String, selector: String, text: String)
        case key(target: String, selector: String, key: String)
        case windows
        case language(String)

        static let keys: Set<String> = ["Enter", "Escape", "Tab"]
        static let languages: Set<String> = ["zh", "en"]
        static let maxSelector = 512
        static let maxText = 16 * 1024

        /// 一行一个 JSON 对象；键名不认识、类型不对、值越界都回 bad_params，校验过了才碰网页。
        static func parse(_ line: Data) -> Result<Request, SmokeError> {
            let object: Any
            do { object = try JSONSerialization.jsonObject(with: line) } catch { return .failure(.badJSON) }
            guard let fields = object as? [String: Any], let action = fields["action"] as? String else {
                return .failure((object as? [String: Any]) == nil ? .badJSON : .badParams)
            }
            let allowed: Set<String>
            switch action {
            case "query", "click": allowed = ["action", "target", "selector"]
            case "setValue": allowed = ["action", "target", "selector", "text"]
            case "key": allowed = ["action", "target", "selector", "key"]
            case "windows": allowed = ["action"]
            case "language": allowed = ["action", "lang"]
            default: return .failure(.unknownAction)
            }
            guard Set(fields.keys).isSubset(of: allowed) else { return .failure(.badParams) }
            func target() -> String? {
                guard let value = fields["target"] as? String, value == "main" || isIdentifier(value) else { return nil }
                return value
            }
            func selector() -> String? {
                guard let value = fields["selector"] as? String, !value.isEmpty, value.count <= maxSelector,
                      !value.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7f }) else { return nil }
                return value
            }
            switch action {
            case "query":
                guard let target = target(), let selector = selector() else { return .failure(.badParams) }
                return .success(.query(target: target, selector: selector))
            case "click":
                guard let target = target(), let selector = selector() else { return .failure(.badParams) }
                return .success(.click(target: target, selector: selector))
            case "setValue":
                guard let target = target(), let selector = selector(), let text = fields["text"] as? String,
                      text.utf8.count <= maxText else { return .failure(.badParams) }
                return .success(.setValue(target: target, selector: selector, text: text))
            case "key":
                guard let target = target(), let selector = selector(), let key = fields["key"] as? String,
                      keys.contains(key) else { return .failure(.badParams) }
                return .success(.key(target: target, selector: selector, key: key))
            case "language":
                guard let lang = fields["lang"] as? String, languages.contains(lang) else { return .failure(.badParams) }
                return .success(.language(lang))
            default:
                return .success(.windows)
            }
        }

        private static func isIdentifier(_ value: String) -> Bool {
            (1...40).contains(value.count) && value.unicodeScalars.allSatisfy { scalar in
                ("a"..."z").contains(scalar) || ("A"..."Z").contains(scalar) || ("0"..."9").contains(scalar)
                    || scalar == "-" || scalar == "_"
            }
        }
    }

    // MARK: - 执行

    /// 动作落在哪：主窗口网页／浮窗网页怎么找、浮窗清单、切换语言走哪个入口。测试里换成自己的网页。
    struct Targets {
        var resolve: (_ target: String) throws -> WKWebView
        var windows: () -> [String: Any]
        var language: (_ lang: String) -> Void
        var currentLanguage: () -> String
    }

    static func perform(_ request: Request, targets: Targets) async throws -> Data {
        switch request {
        case .windows:
            return try ok(targets.windows())
        case .language(let lang):
            targets.language(lang)
            return try ok(["lang": targets.currentLanguage()])
        case .query(let target, let selector):
            return try ok(try await script(try targets.resolve(target), Script.query, ["selector": selector]) ?? NSNull())
        case .click(let target, let selector):
            let reply = try await script(try targets.resolve(target), Script.click, ["selector": selector])
            return try ok(try settled(reply, done: "clicked", link: .linkClickForbidden, dead: .notClickable))
        case .setValue(let target, let selector, let text):
            let reply = try await script(try targets.resolve(target), Script.setValue, ["selector": selector, "text": text])
            return try ok(try settled(reply, done: "set", link: .notEditable, dead: .notEditable))
        case .key(let target, let selector, let key):
            let reply = try await script(try targets.resolve(target), Script.key, ["selector": selector, "key": key])
            return try ok(try settled(reply, done: "sent", link: .notClickable, dead: .notClickable))
        }
    }

    /// 页面里的异常（多半是 selector 不合法）统一翻成 js_error，WebKit 的原始错误只进日志。
    private static func script(_ web: WKWebView, _ body: String, _ arguments: [String: Any]) async throws -> Any? {
        do {
            return try await web.callAsyncJavaScript(body, arguments: arguments, in: nil, contentWorld: scriptWorld)
        } catch let error as SmokeError {
            throw error
        } catch {
            FleetLog.error(logger, "RSMOKE 驱动页面脚本出错：\(String(describing: error).prefix(200))")
            throw SmokeError.jsError
        }
    }

    /// 模板跑在独立的 content world 里：页面脚本改写 Element.prototype.closest 之类架空不了链接判断。
    static let scriptWorld = WKContentWorld.world(name: "rsmoke")

    /// 模板回「做成了」就原样回；回原因的翻成专门错误码：链接是 link_click_forbidden，找不到、不唯一各归各。
    private static func settled(_ reply: Any?, done: String, link: SmokeError, dead: SmokeError) throws -> [String: Any] {
        guard let reply = reply as? [String: Any] else { throw SmokeError.jsError }
        if reply[done] as? Bool == true { return reply }
        switch reply["reason"] as? String {
        case "link": throw link
        case "not_found": throw SmokeError.notFound
        case "ambiguous": throw SmokeError.ambiguous
        default: throw dead
        }
    }

    /// 成功回复统一包成 {"ok":true,"result":…}，失败是 {"ok":false,"error":…}。
    nonisolated private static func ok(_ object: Any) throws -> Data {
        try encode(["ok": true, "result": object])
    }

    nonisolated private static func encode(_ object: Any) throws -> Data {
        guard JSONSerialization.isValidJSONObject(object) else { throw SmokeError.jsError }
        return try JSONSerialization.data(withJSONObject: object)
    }

    /// 解析加执行，错误一律翻成一行回复。超时由监听器按连接记死线，这里不管。
    nonisolated static func execute(_ line: Data, perform: @escaping SmokeDriverListener.Perform) async -> Data {
        let request: Request
        switch Request.parse(line) {
        case .success(let parsed): request = parsed
        case .failure(let error): return failure(error, detail: nil)
        }
        do {
            return try await perform(request)
        } catch let error as SmokeError {
            return failure(error, detail: nil)
        } catch {
            return failure(.jsError, detail: String(describing: error))
        }
    }

    nonisolated static func failure(_ error: SmokeError, detail: String?) -> Data {
        var reply: [String: Any] = ["ok": false, "error": error.rawValue]
        if let detail { reply["detail"] = String(detail.prefix(300)) }
        return (try? JSONSerialization.data(withJSONObject: reply)) ?? Data("{\"ok\":false,\"error\":\"js_error\"}".utf8)
    }

    // MARK: - 模板（写死的常量，参数只经 arguments 进）

    enum Script {
        /// 恰好一个匹配；多了少了都回原因，不猜。三处各写一遍，不拼。
        static let query = """
            const limit = 50;
            const all = Array.from(document.querySelectorAll(selector));
            function describe(el) {
              const r = el.getBoundingClientRect();
              const attrs = {};
              for (const a of el.attributes) {
                const n = a.name;
                if (n === 'id' || n === 'class' || n === 'href' || n === 'role' || n === 'type'
                    || n === 'disabled' || n === 'title' || n.startsWith('aria-') || n.startsWith('data-')) {
                  attrs[n] = a.value.slice(0, 500);
                }
              }
              const cs = getComputedStyle(el);
              const visible = Boolean(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
                && cs.display !== 'none' && cs.visibility !== 'hidden';
              const value = ('value' in el && typeof el.value === 'string') ? el.value.slice(0, 4000) : null;
              const text = (el.innerText || el.textContent || '').trim().slice(0, 2000);
              return {
                tag: el.tagName.toLowerCase(), text, value, attrs, visible,
                checked: typeof el.checked === 'boolean' ? el.checked : null,
                disabled: typeof el.disabled === 'boolean' ? el.disabled : null,
                rect: { x: r.x, y: r.y, w: r.width, h: r.height },
              };
            }
            return { total: all.length, truncated: all.length > limit, elements: all.slice(0, limit).map(describe) };
            """
        static let click = """
            const found = document.querySelectorAll(selector);
            if (found.length !== 1) return { clicked: false, reason: found.length ? 'ambiguous' : 'not_found', count: found.length };
            const el = found[0];
            if (el.closest('a[href], area[href]')) return { clicked: false, reason: 'link' };
            const cs = getComputedStyle(el);
            const visible = Boolean(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
              && cs.display !== 'none' && cs.visibility !== 'hidden';
            if (!visible || el.matches('input[type=file]')) return { clicked: false, reason: 'not_clickable' };
            if (el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true') return { clicked: false, reason: 'disabled' };
            el.click();
            return { clicked: true, tag: el.tagName.toLowerCase(), text: (el.innerText || el.textContent || '').trim().slice(0, 200) };
            """
        static let setValue = """
            const found = document.querySelectorAll(selector);
            if (found.length !== 1) return { set: false, reason: found.length ? 'ambiguous' : 'not_found', count: found.length };
            const el = found[0];
            if (!('value' in el) || typeof el.value !== 'string') return { set: false, reason: 'not_editable' };
            if (el.readOnly || el.matches(':disabled') || el.matches('input[type=hidden], input[type=file]')) return { set: false, reason: 'not_editable' };
            let option;
            if (el.tagName === 'SELECT') {
              option = Array.from(el.options).find(item => item.value === text && !item.matches(':disabled'));
              if (!option) return { set: false, reason: 'no_option' };
            }
            el.focus();
            if (option) el.selectedIndex = option.index;
            else el.value = text;
            el.dispatchEvent(new Event('input', { bubbles: true }));
            if (option) el.dispatchEvent(new Event('change', { bubbles: true }));
            return { set: true, value: el.value.slice(0, 4000) };
            """
        static let key = """
            const found = document.querySelectorAll(selector);
            if (found.length !== 1) return { sent: false, reason: found.length ? 'ambiguous' : 'not_found', count: found.length };
            const el = found[0];
            const codes = { Enter: 13, Escape: 27, Tab: 9 };
            const init = { key, code: key, keyCode: codes[key], which: codes[key], bubbles: true, cancelable: true };
            el.focus();
            const down = el.dispatchEvent(new KeyboardEvent('keydown', init));
            const up = el.dispatchEvent(new KeyboardEvent('keyup', init));
            return { sent: true, key, defaultPrevented: !down, keyupDefaultPrevented: !up, focused: document.activeElement === el };
            """
        static let bodies: [String] = [query, click, setValue, key]
    }
}

extension FleetSession {
    /// 驱动的 target："main" 是主窗口网页（页面没加载完不算）；其他是拆出去的模块浮窗，按模块 id 找。
    /// 切换语言走菜单同一个 setLanguage；浮窗清单是原生侧只读数据。
    func smokeTargets() -> SmokeDriver.Targets {
        SmokeDriver.Targets(
            resolve: { [self] id in
                guard let client = previewClient else { throw SmokeDriver.SmokeError.badTarget }
                if id == "main" {
                    guard client.bridge.pageLoaded, let web = client.bridge.webView else { throw SmokeDriver.SmokeError.badTarget }
                    return web
                }
                guard let web = client.modules.panels[id]?.moduleView as? WKWebView else { throw SmokeDriver.SmokeError.badTarget }
                return web
            },
            windows: { [self] in
                guard let client = previewClient else { return ["main": NSNull(), "panels": [[String: Any]]()] }
                let panels = client.modules.panels.sorted { $0.key < $1.key }.map { id, panel -> [String: Any] in
                    ["id": id, "visible": panel.isVisible, "isWeb": panel.moduleView is WKWebView,
                     "frame": ["x": panel.frame.minX, "y": panel.frame.minY, "w": panel.frame.width, "h": panel.frame.height]]
                }
                return ["main": ["visible": client.isVisible, "loaded": client.bridge.pageLoaded], "panels": panels]
            },
            language: { [self] lang in setLanguage(lang) },
            currentLanguage: { [self] in language }
        )
    }
}

/// 只听一个本地 Unix 套接字：收一行 JSON、在主线程跑动作、回一行 JSON、关连接；一条连接只办一件事。
/// 所有状态都在 queue 上动。监听 fd 只由 accept 源的 cancel handler 关；连接 fd 只由读源的 cancel handler 关，
/// 写源 cancel 后去 cancel 读源，别处不 close。
final class SmokeDriverListener: @unchecked Sendable {
    typealias Perform = @MainActor @Sendable (SmokeDriver.Request) async throws -> Data

    enum OpenError: String, Error, Sendable {
        case directory      // .rsmoke 建不出来、不是目录、不是自己的，或路径不是 home/.rsmoke/driver.sock
        case stale          // 旧套接字文件不是套接字、删不掉
        case inUse          // 旧套接字还有人在听
        case socket         // socket() 失败
        case tooLong        // 路径放不进 sockaddr_un
        case bind
        case listen
        case permissions    // 建好后权限不是 0600
    }

    private enum Phase { case line, running, writing, done }

    /// 一条连接。只在 queue 上碰。
    private final class Connection: @unchecked Sendable {
        let fd: Int32
        var phase = Phase.line
        var buffer = Data()
        var outbox = Data()
        var readSource: DispatchSourceRead?
        var writeSource: DispatchSourceWrite?
        var deadline: DispatchWorkItem?
        var closed = false
        init(fd: Int32) { self.fd = fd }
    }

    private let queue = DispatchQueue(label: "org.multi-agent-commander.fleet.smokedriver")
    private let socketURL: URL
    private let perform: Perform
    private var listenFD: Int32 = -1
    private var acceptSource: DispatchSourceRead?
    private var connections: [Int32: Connection] = [:]
    private var stopped = false

    /// 建 .rsmoke（0700）、清掉没人听的旧套接字、建新套接字并 bind／listen，核过 0600 才回。
    /// 任何一步不对都把 fd 关掉、不留半截文件，再抛。
    init(socketURL: URL, home: URL, perform: @escaping Perform) throws {
        self.socketURL = socketURL.standardizedFileURL
        self.perform = perform
        let expected = home.appendingPathComponent(SmokeDriver.directoryName).appendingPathComponent(SmokeDriver.socketName).standardizedFileURL
        guard self.socketURL == expected else { throw OpenError.directory }
        try Self.prepareDirectory(self.socketURL.deletingLastPathComponent())
        try Self.removeStaleSocket(self.socketURL)
        listenFD = try Self.bindSocket(at: self.socketURL)
    }

    func start() {
        queue.async { [self] in
            guard !stopped, listenFD >= 0, acceptSource == nil else { return }
            let source = DispatchSource.makeReadSource(fileDescriptor: listenFD, queue: queue)
            source.setEventHandler { [weak self] in self?.acceptPending() }
            source.setCancelHandler { [fd = listenFD] in close(fd) }
            source.resume()
            acceptSource = source
        }
    }

    /// 退出时调：停收新连接、拆掉所有连接、删套接字文件。同步做完再回。
    func stop() {
        queue.sync {
            stopped = true
            if let source = acceptSource {
                acceptSource = nil
                source.cancel()
            }
            for connection in Array(connections.values) { teardown(connection) }
            _ = unlink(socketURL.path)
        }
    }

    // MARK: - 建

    private static func prepareDirectory(_ directory: URL) throws {
        let manager = FileManager.default
        var info = stat()
        if manager.fileExists(atPath: directory.path) {
            guard lstat(directory.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFDIR else { throw OpenError.directory }
            guard info.st_uid == getuid() else { throw OpenError.directory }
        } else {
            do { try manager.createDirectory(at: directory, withIntermediateDirectories: false) } catch { throw OpenError.directory }
        }
        // mkdir 受 umask 影响，建完再定一次权限
        guard chmod(directory.path, 0o700) == 0 else { throw OpenError.directory }
    }

    private static func removeStaleSocket(_ url: URL) throws {
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        var info = stat()
        guard lstat(url.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFSOCK else { throw OpenError.stale }
        guard probe(url.path) != 0 else { throw OpenError.inUse }
        guard unlink(url.path) == 0 else { throw OpenError.stale }
    }

    private static func bindSocket(at url: URL) throws -> Int32 {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw OpenError.socket }
        var bound = false
        var keep = false
        defer {
            if !keep {
                close(fd)
                if bound { _ = unlink(url.path) }
            }
        }
        var on: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        guard var address = address(url.path) else { throw OpenError.tooLong }
        let result = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard result == 0 else { throw OpenError.bind }
        bound = true
        // bind 出来的文件按 umask 定权限；目录虽是 0700，仍定成 0600 并核一遍
        _ = fchmod(fd, 0o600)
        guard chmod(url.path, 0o600) == 0 else { throw OpenError.permissions }
        var info = stat()
        guard lstat(url.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFSOCK, (info.st_mode & 0o777) == 0o600 else {
            throw OpenError.permissions
        }
        guard listen(fd, 16) == 0 else { throw OpenError.listen }
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        keep = true
        return fd
    }

    /// 试连一下：连得上说明还有人在这个路径上 listen。
    private static func probe(_ path: String) -> Int32 {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0, var address = address(path) else { return -1 }
        defer { close(fd) }
        var on: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        return withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
    }

    private static func address(_ path: String) -> sockaddr_un? {
        var address = sockaddr_un()
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return nil }
        address.sun_family = sa_family_t(AF_UNIX)
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        return address
    }

    // MARK: - 收

    private func acceptPending() {
        while !stopped {
            let fd = accept(listenFD, nil, nil)
            if fd < 0 {
                if errno == EINTR { continue }
                return
            }
            admit(fd)
        }
    }

    /// 只收本机同一用户的连接；设收发超时、非阻塞、读源、死线。
    private func admit(_ fd: Int32) {
        var credential = xucred()
        var length = socklen_t(MemoryLayout<xucred>.size)
        let sameUser = getsockopt(fd, SOL_LOCAL, LOCAL_PEERCRED, &credential, &length) == 0
            && credential.cr_version == UInt32(XUCRED_VERSION) && credential.cr_uid == getuid()
        guard sameUser, !stopped else { close(fd); return }
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        var timeout = timeval(tv_sec: Int(SmokeDriver.requestTimeout), tv_usec: 0)
        _ = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        _ = setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        let connection = Connection(fd: fd)
        connections[fd] = connection
        let source = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        source.setEventHandler { [weak self, fd] in self?.read(fd) }
        source.setCancelHandler { [weak self, connection] in self?.closed(connection) }
        connection.readSource = source
        source.resume()
        armDeadline(connection)
    }

    private func read(_ fd: Int32) {
        guard let connection = connections[fd] else { return }
        var chunk = [UInt8](repeating: 0, count: 65536)
        while true {
            let count = recv(fd, &chunk, chunk.count, 0)
            if count <= 0 {
                if count == 0 { teardown(connection); return }
                if errno == EINTR { continue }
                if errno == EAGAIN || errno == EWOULDBLOCK { return }
                teardown(connection)
                return
            }
            // 已经在回或在跑了：后来的字节只收不读，让对端把话写完
            guard connection.phase == .line else { continue }
            connection.buffer.append(contentsOf: chunk[0..<count])
            if connection.buffer.count > SmokeDriver.maxLineBytes {
                finish(connection, SmokeDriver.failure(.tooLarge, detail: nil))
                return
            }
            if let newline = connection.buffer.firstIndex(of: 0x0A) {
                let line = connection.buffer.subdata(in: 0..<newline)
                connection.buffer.removeAll(keepingCapacity: false)
                dispatch(connection, line)
                return
            }
        }
    }

    private func dispatch(_ connection: Connection, _ line: Data) {
        connection.phase = .running
        armDeadline(connection)
        let perform = self.perform
        let queue = self.queue
        Task { @MainActor in
            let reply = await SmokeDriver.execute(line, perform: perform)
            queue.async { [weak self] in self?.finish(connection, reply) }
        }
    }

    /// 死线：没回过就回 timeout，回了没人收就拆。
    private func armDeadline(_ connection: Connection) {
        connection.deadline?.cancel()
        let item = DispatchWorkItem { [weak self] in self?.expired(connection) }
        connection.deadline = item
        queue.asyncAfter(deadline: .now() + SmokeDriver.requestTimeout, execute: item)
    }

    private func expired(_ connection: Connection) {
        guard connections[connection.fd] === connection else { return }
        switch connection.phase {
        case .line, .running: finish(connection, SmokeDriver.failure(.timeout, detail: nil))
        case .writing: teardown(connection)
        case .done: break
        }
    }

    // MARK: - 回

    private func finish(_ connection: Connection, _ reply: Data) {
        guard connections[connection.fd] === connection, connection.phase == .line || connection.phase == .running else { return }
        connection.phase = .writing
        connection.outbox = reply
        connection.outbox.append(0x0A)
        armDeadline(connection)
        flush(connection)
    }

    /// 回复一行写完就拆；套接字缓冲满了就挂写源等对端收。
    private func flush(_ connection: Connection) {
        while !connection.outbox.isEmpty {
            let written = connection.outbox.withUnsafeBytes { buffer in write(connection.fd, buffer.baseAddress, buffer.count) }
            if written > 0 {
                connection.outbox.removeFirst(written)
                continue
            }
            if written < 0 && errno == EINTR { continue }
            if written < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) {
                if connection.writeSource == nil {
                    let source = DispatchSource.makeWriteSource(fileDescriptor: connection.fd, queue: queue)
                    source.setEventHandler { [weak self, connection] in self?.flush(connection) }
                    source.setCancelHandler { [weak self, connection] in self?.writeSourceDone(connection) }
                    connection.writeSource = source
                    source.resume()
                }
                return
            }
            teardown(connection)
            return
        }
        teardown(connection)
    }

    // MARK: - 拆

    /// 拆一条连接：先从表里拿掉，再按「写源 → 读源 → close」的顺序收，不抢着关 fd。
    private func teardown(_ connection: Connection) {
        guard connections[connection.fd] === connection else { closed(connection); return }
        connections[connection.fd] = nil
        connection.deadline?.cancel()
        connection.deadline = nil
        connection.phase = .done
        if let source = connection.writeSource {
            connection.writeSource = nil
            source.cancel()
        } else if let source = connection.readSource {
            connection.readSource = nil
            source.cancel()
        } else {
            closed(connection)
        }
    }

    private func writeSourceDone(_ connection: Connection) {
        if let source = connection.readSource {
            connection.readSource = nil
            source.cancel()
        } else {
            closed(connection)
        }
    }

    private func closed(_ connection: Connection) {
        guard !connection.closed else { return }
        connection.closed = true
        close(connection.fd)
    }
}
