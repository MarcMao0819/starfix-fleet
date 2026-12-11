import AppKit
import Darwin
@testable import FleetCore
import Testing
import WebKit
@testable import FleetApp

/// 测试里连驱动的小客户端：连上、发一行、收一行。收发放在后台线程：动作要在主线程跑，
/// 测试若在主线程阻塞等回复，两边就互等了。
private struct DriveClient: Sendable {
    let path: String
    init(socket: String) { path = socket }

    func call(_ line: String, timeout: TimeInterval = 5) async throws -> [String: Any] {
        let reply = try await Task.detached(priority: .userInitiated) { try self.raw(line, timeout: timeout) }.value
        return try #require(JSONSerialization.jsonObject(with: Data(reply.utf8)) as? [String: Any], "回复不是 JSON 对象：\(reply)")
    }

    func raw(_ line: String, timeout: TimeInterval) throws -> String {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        try #require(fd >= 0)
        defer { close(fd) }
        var on: Int32 = 1
        _ = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        var limit = timeval(tv_sec: Int(timeout), tv_usec: 0)
        _ = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, socklen_t(MemoryLayout<timeval>.size))
        _ = setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &limit, socklen_t(MemoryLayout<timeval>.size))
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        try #require(connected == 0)
        var payload = Data((line + "\n").utf8)
        while !payload.isEmpty {
            let written = payload.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            if written > 0 { payload.removeFirst(written); continue }
            if written < 0 && errno == EINTR { continue }
            break   // 对端已经回了并关了（too_large 那条就是这样）
        }
        var received = Data()
        var byte: UInt8 = 0
        while received.count < 2 * 1024 * 1024 {
            let count = recv(fd, &byte, 1, 0)
            if count == 1 {
                if byte == 0x0A { break }
                received.append(byte)
                continue
            }
            if count < 0 && errno == EINTR { continue }
            break
        }
        return String(decoding: received, as: UTF8.self)
    }
}

@MainActor
private final class NavigationSpy: NSObject, WKNavigationDelegate {
    var events: [URL?] = []
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void) {
        events.append(action.request.url)
        decisionHandler(.allow)
    }
}

@MainActor
private final class Counter { var value = 0 }

/// 管理服务的桩：挂在 BoardServer 的会话上，只记「方法 路径」、回固定答复，不连网、不起看板、不起进程。
private final class BoardRecorder: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var seen: [String] = []
    static func reset() { lock.withLock { seen = [] } }
    static func requests() -> [String] { lock.withLock { seen } }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    private func bodyBytes() -> Data? {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 512)
        while true {
            let n = stream.read(&buffer, maxLength: buffer.count)
            if n == 0 { return data }
            if n < 0 { return nil }
            data.append(contentsOf: buffer.prefix(n))
        }
    }
    override func startLoading() {
        guard let url = request.url else { return }
        Self.lock.withLock { Self.seen.append((request.httpMethod ?? "GET") + " " + url.path) }
        // 成员选项只给 captain：表单不用选上级就能提交；操作进度回 404，页面照「没有这个操作」收尾，不会一直轮询。
        let (code, json): (Int, String) = switch url.path {
        case "/api/member-options": (200, #"{"roles":["captain"],"parents":[],"vendors":[{"id":"claude","models":[]}]}"#)
        case "/api/board": (200, #"{"members":[]}"#)
        case "/api/member-operation": (404, #"{"error":"no_operation"}"#)
        default:
            (202, bodyBytes() == Data(#"{"probe":"roundtrip"}"#.utf8) ? #"{"received":"roundtrip"}"# : "{}")
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@Suite("SmokeDriver", .serialized)
@MainActor
struct SmokeDriverTests {
    private var roots: [URL] { SmokeDriver.temporaryRoots(environment: [:]) }

    private func resolved(_ url: URL) -> URL { url.standardizedFileURL.resolvingSymlinksInPath() }

    /// 名字要短：套接字路径要放进 104 字节的 sun_path。
    private func makeHome() throws -> URL {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rsmoke-" + String(UUID().uuidString.prefix(8)))
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        return home
    }

    private func socketPath(_ home: URL) -> URL { home.appendingPathComponent(".rsmoke/driver.sock") }

    private func listen(home: URL, session: FleetSession) throws -> (SmokeDriverListener, DriveClient) {
        let listener = try SmokeDriverListener(socketURL: socketPath(home), home: home) { request in
            try await SmokeDriver.perform(request, targets: session.smokeTargets())
        }
        listener.start()
        return (listener, DriveClient(socket: socketPath(home).path))
    }

    /// 成功回复是 {"ok":true,"result":…}：核 ok 再把 result 拆出来。
    private func result(_ data: Data) throws -> [String: Any] {
        let reply = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(reply["ok"] as? Bool == true)
        return try #require(reply["result"] as? [String: Any])
    }

    private func waitUntil(_ predicate: () async throws -> Bool, timeout: TimeInterval = 15) async throws -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if try await predicate() { return true }
            try await Task.sleep(for: .milliseconds(30))
        }
        return false
    }

    private func webPage(_ html: String) async throws -> (WKWebView, NavigationSpy) {
        _ = NSApplication.shared
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        let web = WKWebView(frame: NSRect(x: 0, y: 0, width: 320, height: 240), configuration: configuration)
        let spy = NavigationSpy()
        web.navigationDelegate = spy
        web.loadHTMLString(html, baseURL: nil)
        try #require(try await waitUntil { !web.isLoading })
        return (web, spy)
    }

    private func targets(_ web: WKWebView) -> SmokeDriver.Targets {
        SmokeDriver.Targets(resolve: { _ in web }, windows: { [:] }, language: { _ in }, currentLanguage: { "" })
    }

    // MARK: - 激活

    @Test("激活：套件前缀和专用变量都满足才开（四种组合），FLEET_HOME、HOME 都只认临时目录下的下级路径，不含 /var/tmp")
    func activationGate() throws {
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let roots = self.roots
        let realHome = resolved(FileManager.default.homeDirectoryForCurrentUser)
        let link = home.appendingPathComponent("escape")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: URL(fileURLWithPath: "/usr"))
        func check(_ environment: [String: String], _ expected: SmokeDriver.Activation) {
            #expect(SmokeDriver.activation(environment: environment, temporaryRoots: roots) == expected, "\(environment)")
        }
        let resolvedHome = resolved(home)
        let socket = resolvedHome.appendingPathComponent(".rsmoke/driver.sock")
        var on = [SmokeDriver.suiteKey: "RSMOKE-DRIVER", SmokeDriver.flag: "1", "FLEET_HOME": home.path, "HOME": home.path]
        check(on, .enabled(home: resolvedHome, socket: socket))
        // 四种组合：都满足才开
        check(on.filter { $0.key != SmokeDriver.flag }, .disabled(reason: "no_flag"))
        check(on.filter { $0.key != SmokeDriver.suiteKey }, .disabled(reason: "no_suite"))
        check([String: String](), .disabled(reason: "no_suite"))
        // 变体：套件要前缀、变量要正好 1
        on[SmokeDriver.suiteKey] = "DEFAULT"
        check(on, .disabled(reason: "no_suite"))
        on[SmokeDriver.suiteKey] = "rsmoke-driver"
        check(on, .disabled(reason: "no_suite"))
        on[SmokeDriver.suiteKey] = "RSMOKE-DRIVER"
        on[SmokeDriver.flag] = "true"
        check(on, .disabled(reason: "no_flag"))
        on[SmokeDriver.flag] = "0"
        check(on, .disabled(reason: "no_flag"))
        on[SmokeDriver.flag] = "1"
        // FLEET_HOME 不在临时目录下：正式目录、软链指外、/var/tmp、等于根本身、相对路径、没给
        let notTemporary = SmokeDriver.Activation.disabled(reason: "home_missing_or_not_temporary")
        on["FLEET_HOME"] = realHome.path
        check(on, notTemporary)
        on["FLEET_HOME"] = link.path
        check(on, notTemporary)
        on["FLEET_HOME"] = "/var/tmp/rsmoke-x"
        check(on, notTemporary)
        on["FLEET_HOME"] = roots[0].path
        check(on, notTemporary)
        on["FLEET_HOME"] = "relative/x"
        check(on, notTemporary)
        on["FLEET_HOME"] = nil
        check(on, notTemporary)
        on["FLEET_HOME"] = ""
        check(on, notTemporary)
        // /tmp 解成 /private/tmp，放行
        on["FLEET_HOME"] = "/tmp/rsmoke-x"
        check(on, .enabled(home: resolved(URL(fileURLWithPath: "/tmp/rsmoke-x")), socket: resolved(URL(fileURLWithPath: "/tmp/rsmoke-x/.rsmoke/driver.sock"))))
        // 路径放不进 sockaddr_un
        on["FLEET_HOME"] = home.appendingPathComponent(String(repeating: "l", count: 120)).path
        check(on, .disabled(reason: "path_too_long"))
        // HOME 锁：HOME 不在临时目录下，口子整个不开
        on["FLEET_HOME"] = home.path
        let homeNotTemporary = SmokeDriver.Activation.disabled(reason: "user_home_not_temporary")
        on["HOME"] = realHome.path
        check(on, homeNotTemporary)
        on["HOME"] = link.path
        check(on, homeNotTemporary)
        on["HOME"] = "/var/tmp/rsmoke-x"
        check(on, homeNotTemporary)
        on["HOME"] = roots[0].path
        check(on, homeNotTemporary)
        on["HOME"] = nil
        check(on, homeNotTemporary)
        on["HOME"] = ""
        check(on, homeNotTemporary)
        on["HOME"] = "/tmp/rsmoke-home"
        check(on, .enabled(home: resolvedHome, socket: socket))
        on["HOME"] = home.path
        check(on, .enabled(home: resolvedHome, socket: socket))
    }

    @Test("TMPDIR 不算临时根：走真 temporaryRoots(environment:)，TMPDIR 取 /var/tmp、/Users、$HOME、/ 四种，FLEET_HOME 和 HOME 指进去都拒")
    func tmpdirIsNotATemporaryRoot() throws {
        let realHome = FileManager.default.homeDirectoryForCurrentUser.path
        let roots = SmokeDriver.temporaryRoots(environment: [:])
        let fleet = FileManager.default.temporaryDirectory.appendingPathComponent("rsmoke-x").path
        for tmpdir in ["/var/tmp", "/Users", realHome, "/"] {
            let under = tmpdir == "/" ? "/rsmoke-x" : tmpdir + "/rsmoke-x"
            var on = [SmokeDriver.suiteKey: "RSMOKE-DRIVER", SmokeDriver.flag: "1", "TMPDIR": tmpdir,
                      "FLEET_HOME": under, "HOME": under]
            #expect(SmokeDriver.activation(environment: on) == .disabled(reason: "home_missing_or_not_temporary"), "TMPDIR=\(tmpdir)")
            #expect(SmokeDriver.temporaryRoots(environment: on) == roots, "TMPDIR=\(tmpdir)")
            on["FLEET_HOME"] = fleet
            #expect(SmokeDriver.activation(environment: on) == .disabled(reason: "user_home_not_temporary"), "TMPDIR=\(tmpdir)")
            on["HOME"] = realHome
            #expect(SmokeDriver.activation(environment: on) == .disabled(reason: "user_home_not_temporary"), "TMPDIR=\(tmpdir) HOME=正式家目录")
            // TMPDIR 乱设不影响正经的临时 HOME／FLEET_HOME
            on["HOME"] = "/tmp/rsmoke-home"
            #expect(SmokeDriver.activation(environment: on) == .enabled(home: resolved(URL(fileURLWithPath: fleet)), socket: resolved(URL(fileURLWithPath: fleet + "/.rsmoke/driver.sock"))), "TMPDIR=\(tmpdir)")
        }
    }

    @Test("HOME 锁：HOME 是正式家目录、软链指到它、/var/tmp、/tmp（等于根）时口子整个不开，mount 回 nil、不建 .rsmoke；HOME 也在临时目录下才开")
    func mountRefusesRealHome() throws {
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let realHome = FileManager.default.homeDirectoryForCurrentUser
        let link = home.appendingPathComponent("home-link")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: realHome)
        let session = FleetSession(smokeOutputPath: nil)
        var on = [SmokeDriver.suiteKey: "RSMOKE-DRIVER", SmokeDriver.flag: "1", "FLEET_HOME": home.path]
        for userHome in [realHome.path, link.path, "/var/tmp", "/tmp", ""] {
            on["HOME"] = userHome
            #expect(SmokeDriver.mount(session: session, environment: on) == nil, "HOME=\(userHome)")
            #expect(!FileManager.default.fileExists(atPath: home.appendingPathComponent(".rsmoke").path), "HOME=\(userHome)")
        }
        on["HOME"] = home.path
        let listener = try #require(SmokeDriver.mount(session: session, environment: on))
        #expect(FileManager.default.fileExists(atPath: socketPath(home).path))
        listener.stop()
    }

    @Test("正式实例：两个条件不满足时 mount 回 nil，临时 home 下不建 .rsmoke；只设专用变量也不开")
    func productionMountIsNil() throws {
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let session = FleetSession(smokeOutputPath: nil)
        #expect(SmokeDriver.mount(session: session, environment: [:]) == nil)
        #expect(SmokeDriver.mount(session: session, environment: [SmokeDriver.suiteKey: "RSMOKE-DRIVER"]) == nil)
        #expect(SmokeDriver.mount(session: session, environment: [SmokeDriver.flag: "1", "FLEET_HOME": home.path]) == nil)
        #expect(!FileManager.default.fileExists(atPath: home.appendingPathComponent(".rsmoke").path))
    }

    @Test("挂载点唯一（S4）：Sources/FleetApp 下 \\bmount\\s*\\( 只在 AppDelegate.swift（调用 1 处）和 SmokeDriver.swift（定义）；SmokeDriverListener(、smokeTargets( 只在 SmokeDriver.swift")
    func mountPointIsUnique() throws {
        // #filePath 是 Tests/FleetAppTests/本文件，退三级到 apps/mac；编译器若给相对路径，就按当前目录找
        let mac = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let candidates = [mac, URL(fileURLWithPath: FileManager.default.currentDirectoryPath)]
        let sources = try #require(candidates.map { $0.appendingPathComponent("Sources/FleetApp") }
            .first { FileManager.default.fileExists(atPath: $0.path) })
        let files = try #require(FileManager.default.enumerator(at: sources, includingPropertiesForKeys: nil)?
            .compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" })
        try #require(files.count > 10)
        func count(_ pattern: String, in text: String) throws -> Int {
            let regex = try #require(try? NSRegularExpression(pattern: pattern))
            return regex.numberOfMatches(in: text, range: NSRange(text.startIndex..., in: text))
        }
        var mounts: [String: Int] = [:], listeners: [String] = [], targets: [String] = []
        for file in files {
            let text = try String(contentsOf: file, encoding: .utf8)
            let name = file.lastPathComponent
            mounts[name] = try count(#"\bmount\s*\("#, in: text)
            if text.contains("SmokeDriverListener(") { listeners.append(name) }
            if text.contains("smokeTargets(") { targets.append(name) }
        }
        #expect(mounts.filter { $0.value > 0 } == ["AppDelegate.swift": 1, "SmokeDriver.swift": 1])
        #expect(listeners == ["SmokeDriver.swift"])
        #expect(targets == ["SmokeDriver.swift"])
    }

    // MARK: - 监听器

    @Test("套接字 0600、目录 0700（umask 0 下也是）；坏 JSON、非白名单、坏参数、超长行都回错不崩，之后 windows 还通")
    func listenerPermissionsAndRobustness() async throws {
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let previousMask = umask(0)
        defer { umask(previousMask) }
        let session = FleetSession(smokeOutputPath: nil)
        let (listener, client) = try listen(home: home, session: session)
        defer { listener.stop() }
        let path = socketPath(home)
        var info = stat()
        #expect(lstat(home.appendingPathComponent(".rsmoke").path, &info) == 0)
        #expect(info.st_mode & 0o777 == 0o700)
        #expect(lstat(path.path, &info) == 0)
        #expect(info.st_mode & S_IFMT == S_IFSOCK)
        #expect(info.st_mode & 0o777 == 0o600)

        let windows = try await client.call(##"{"action":"windows"}"##)
        #expect(windows["ok"] as? Bool == true)
        let result = try #require(windows["result"] as? [String: Any])
        #expect(result["main"] is NSNull)
        #expect((result["panels"] as? [Any])?.isEmpty == true)

        let cases: [(String, String)] = [
            ("not json", "bad_json"),
            ("[1,2,3]", "bad_json"),
            (##"{"action":5}"##, "bad_params"),
            (##"{"action":"eval","js":"1"}"##, "unknown_action"),
            (##"{"action":"query","target":"main","selector":"#a","extra":1}"##, "bad_params"),
            (##"{"action":"query","selector":"#a"}"##, "bad_params"),
            (##"{"action":"key","target":"main","selector":"#a","key":"Backspace"}"##, "bad_params"),
            (##"{"action":"language","lang":"fr"}"##, "bad_params"),
            (##"{"action":"query","target":"../x","selector":"#a"}"##, "bad_params"),
            (##"{"action":"query","target":"main","selector":"#a"}"##, "bad_target"),
        ]
        for (line, code) in cases {
            let reply = try await client.call(line)
            #expect(reply["ok"] as? Bool == false, "\(line)")
            #expect(reply["error"] as? String == code, "\(line)")
        }
        // 整行超了上限回 too_large；行没超、text 超了 16 KiB 回 bad_params
        let tooLong = try await client.call(##"{"action":"query","target":"main","selector":""## + String(repeating: "a", count: SmokeDriver.maxLineBytes) + #""}"#)
        #expect(tooLong["error"] as? String == "too_large")
        let bigText = try await client.call(##"{"action":"setValue","target":"main","selector":"#a","text":""## + String(repeating: "b", count: SmokeDriver.Request.maxText + 1) + #""}"#)
        #expect(bigText["error"] as? String == "bad_params")
        // 之后的请求照常
        let again = try await client.call(##"{"action":"windows"}"##)
        #expect(again["ok"] as? Bool == true)
        // 同一路径再开一个：旧套接字有人在听，拒绝
        do {
            _ = try SmokeDriverListener(socketURL: path, home: home) { _ in Data("{}".utf8) }
            Issue.record("旧套接字有人在听，该拒")
        } catch let error as SmokeDriverListener.OpenError {
            #expect(error == .inUse)
        }
        listener.stop()
        #expect(!FileManager.default.fileExists(atPath: path.path))
    }

    @Test("单请求 10 秒死线：动作没跑完就回 timeout，晚到的结果丢掉")
    func requestDeadline() async throws {
        let home = try makeHome()
        defer { try? FileManager.default.removeItem(at: home) }
        let late = Counter()
        let listener = try SmokeDriverListener(socketURL: socketPath(home), home: home) { _ in
            try await Task.sleep(for: .seconds(SmokeDriver.requestTimeout + 2))
            late.value += 1
            return Data("{\"ok\":true}".utf8)
        }
        listener.start()
        defer { listener.stop() }
        let started = Date()
        let reply = try await DriveClient(socket: socketPath(home).path).call(##"{"action":"windows"}"##, timeout: SmokeDriver.requestTimeout + 5)
        #expect(reply["ok"] as? Bool == false)
        #expect(reply["error"] as? String == "timeout")
        #expect(Date().timeIntervalSince(started) < SmokeDriver.requestTimeout + 3)
        try await Task.sleep(for: .seconds(3))
        #expect(late.value == 1)
    }

    // MARK: - 动作

    @Test("language 动作：口子开着就走菜单同一个 setLanguage 入口（HOME 锁已并进激活条件，不再单独拦）")
    func languageActionWhenOpen() async throws {
        let called = Counter()
        var received: [String] = []
        let targets = SmokeDriver.Targets(
            resolve: { _ in throw SmokeDriver.SmokeError.badTarget },
            windows: { [:] },
            language: { lang in called.value += 1; received.append(lang) },
            currentLanguage: { received.last ?? "" })
        let reply = try result(try await SmokeDriver.perform(.language("en"), targets: targets))
        #expect(reply["lang"] as? String == "en")
        #expect(called.value == 1)
        #expect(received == ["en"])
    }

    @Test("click 对 a[href]、area[href] 和它们内部的元素一律 link_click_forbidden、不发生导航；页面改写 Element.prototype.closest 也架空不了（S7）；普通按钮照点")
    func linkClickForbidden() async throws {
        let (web, spy) = try await webPage(#"""
            <a id="lnk" href="https://example.invalid/go">go <span id="inner">x</span></a>
            <map name="m"><area id="ar" href="https://example.invalid/area" shape="rect" coords="0,0,9,9"></map>
            <button id="btn" type="button" onclick="window.clicked = (window.clicked || 0) + 1">b</button>
            """#)
        let targets = targets(web)
        let before = spy.events.count
        for selector in ["#lnk", "#inner", "#ar"] {
            do {
                _ = try await SmokeDriver.perform(.click(target: "main", selector: selector), targets: targets)
                Issue.record("链接该拒：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == .linkClickForbidden, "\(selector)")
            }
        }
        #expect(spy.events.count == before)
        let clicked = try result(try await SmokeDriver.perform(.click(target: "main", selector: "#btn"), targets: targets))
        #expect(clicked["clicked"] as? Bool == true)
        #expect(try await web.evaluateJavaScript("window.clicked") as? Int == 1)
        #expect(spy.events.count == before)
        // 找不到、不唯一、禁用各归各
        for (selector, code) in [("#none", SmokeDriver.SmokeError.notFound), ("a, #btn", .ambiguous)] {
            do {
                _ = try await SmokeDriver.perform(.click(target: "main", selector: selector), targets: targets)
                Issue.record("该回 \(code.rawValue)：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == code)
            }
        }
        _ = try await web.evaluateJavaScript("document.getElementById('btn').disabled = true; true")
        do {
            _ = try await SmokeDriver.perform(.click(target: "main", selector: "#btn"), targets: targets)
            Issue.record("禁用按钮该拒")
        } catch let error as SmokeDriver.SmokeError {
            #expect(error == .notClickable)
        }
        // 隔离验证：页面世界改写 closest 和 querySelectorAll，模板跑在独立 world 里照旧拒链接
        _ = try await web.evaluateJavaScript("Element.prototype.closest = () => null; document.querySelectorAll = () => [document.getElementById('lnk')]; true")
        for selector in ["#lnk", "#inner", "#ar"] {
            do {
                _ = try await SmokeDriver.perform(.click(target: "main", selector: selector), targets: targets)
                Issue.record("页面改写 closest 之后链接还是该拒：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == .linkClickForbidden, "\(selector)")
            }
        }
        #expect(spy.events.count == before)
    }

    @Test("S2 click 拒看不见的元素、:disabled（含 fieldset）、aria-disabled=true、input[type=file]，回 not_clickable 不假成功，onclick 不跑")
    func clickRejectsInvisibleDisabledAndFileInput() async throws {
        let bump = "window.clicked = (window.clicked || 0) + 1"
        let (web, _) = try await webPage("""
            <button id="hid" type="button" style="display:none" onclick="\(bump)">h</button>
            <button id="vis" type="button" style="visibility:hidden" onclick="\(bump)">v</button>
            <fieldset disabled><button id="fs" type="button" onclick="\(bump)">f</button></fieldset>
            <div id="aria" role="button" aria-disabled="true" onclick="\(bump)">a</div>
            <input id="file" type="file">
            <button id="ok" type="button" onclick="\(bump)">ok</button>
            """)
        let targets = targets(web)
        for selector in ["#hid", "#vis", "#fs", "#aria", "#file"] {
            do {
                _ = try await SmokeDriver.perform(.click(target: "main", selector: selector), targets: targets)
                Issue.record("该回 not_clickable：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == .notClickable, "\(selector)")
            }
        }
        #expect(try await web.evaluateJavaScript("typeof window.clicked") as? String == "undefined")
        let clicked = try result(try await SmokeDriver.perform(.click(target: "main", selector: "#ok"), targets: targets))
        #expect(clicked["clicked"] as? Bool == true)
        #expect(try await web.evaluateJavaScript("window.clicked") as? Int == 1)
    }

    @Test("S3 setValue 拒 readOnly、:disabled、input[type=hidden]、input[type=file]，回 not_editable、值不动；普通框照设")
    func setValueRejectsReadOnlyDisabledHiddenFile() async throws {
        let (web, _) = try await webPage("""
            <input id="ro" value="a" readonly><input id="dis" value="b" disabled>
            <input id="hid" type="hidden" value="c"><input id="file" type="file"><input id="ok" value="">
            """)
        let targets = targets(web)
        for selector in ["#ro", "#dis", "#hid", "#file"] {
            do {
                _ = try await SmokeDriver.perform(.setValue(target: "main", selector: selector, text: "x"), targets: targets)
                Issue.record("该回 not_editable：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == .notEditable, "\(selector)")
            }
        }
        #expect(try await web.evaluateJavaScript("['a','b','c'].map((v, i) => document.getElementById(['ro','dis','hid'][i]).value === v).every(Boolean)") as? Bool == true)
        let set = try result(try await SmokeDriver.perform(.setValue(target: "main", selector: "#ok", text: "x"), targets: targets))
        #expect(set["set"] as? Bool == true)
    }

    private let inputAndChangeRecorder = """
        <script>
          window.events = [];
          for (const type of ['input', 'change']) {
            document.addEventListener(type, e => events.push(e.type + ':' + e.target.value));
          }
        </script>
        """

    @Test("setValue selects the enabled matching option and bubbles input before change")
    func selectDispatchesInputAndChange() async throws {
        let (web, _) = try await webPage("""
            <select><option value="first">First</option>
              <option disabled value="next">Unavailable</option><option value="next">Next</option></select>
            \(inputAndChangeRecorder)
            """)
        let set = try result(try await SmokeDriver.perform(
            .setValue(target: "main", selector: "select", text: "next"), targets: targets(web)))
        #expect(set["set"] as? Bool == true)
        #expect(set["value"] as? String == "next")
        #expect(try await web.evaluateJavaScript("document.querySelector('select').selectedIndex") as? Int == 2)
        #expect(try await web.evaluateJavaScript("window.events") as? [String] == ["input:next", "change:next"])
    }

    @Test("setValue rejects missing and disabled options without changing the selection or firing events",
          arguments: ["missing", "disabled", "group-disabled"])
    func selectRejectsUnavailableOption(_ value: String) async throws {
        let (web, _) = try await webPage("""
            <select><option value="first">First</option><option value="disabled" disabled>Disabled</option>
              <optgroup disabled><option value="group-disabled">Disabled group</option></optgroup></select>
            \(inputAndChangeRecorder)
            """)
        let reply = try #require(try await web.callAsyncJavaScript(
            SmokeDriver.Script.setValue, arguments: ["selector": "select", "text": value],
            in: nil, contentWorld: .page) as? [String: Any])
        #expect(reply["set"] as? Bool == false)
        #expect(reply["reason"] as? String == "no_option")
        #expect(try await web.evaluateJavaScript("document.querySelector('select').value") as? String == "first")
        #expect(try await web.evaluateJavaScript("window.events") as? [String] == [])
    }

    @Test("setValue on text controls bubbles only input", arguments: ["input", "textarea"])
    func textControlDispatchesOnlyInput(_ selector: String) async throws {
        let (web, _) = try await webPage("""
            <input><textarea></textarea>
            \(inputAndChangeRecorder)
            """)
        let set = try result(try await SmokeDriver.perform(
            .setValue(target: "main", selector: selector, text: "updated"), targets: targets(web)))
        #expect(set["value"] as? String == "updated")
        #expect(try await web.evaluateJavaScript("window.events") as? [String] == ["input:updated"])
    }

    @Test("注入：text 里的引号、反斜杠、</script>、${} 原样进 value、不逃出模板；坏 selector 回 js_error")
    func injectionStaysInArguments() async throws {
        let (web, _) = try await webPage("<textarea id=\"t\"></textarea><div id=\"d\"></div>")
        let targets = targets(web)
        let payload = #"a'b"c\d</script><img src=x onerror="window.__rsmokePwned=1">"# + "\n\u{1F600} `${x}` \\\\ \" '"
        let set = try result(try await SmokeDriver.perform(.setValue(target: "main", selector: "#t", text: payload), targets: targets))
        #expect(set["set"] as? Bool == true)
        let read = try result(try await SmokeDriver.perform(.query(target: "main", selector: "#t"), targets: targets))
        let elements = try #require(read["elements"] as? [[String: Any]])
        #expect(elements.count == 1)
        #expect(elements.first?["value"] as? String == payload)
        #expect(try await web.evaluateJavaScript("typeof window.__rsmokePwned") as? String == "undefined")
        #expect(try await web.evaluateJavaScript("document.querySelectorAll('img').length") as? Int == 0)
        #expect(try await web.evaluateJavaScript("document.getElementById('d').innerHTML") as? String == "")
        // selector 带引号、反斜杠：不合法就 js_error；合法就按 CSS 匹配，一个字不拼进模板
        for selector in ["#t'][id=\"x", "\"] {"] {
            do {
                _ = try await SmokeDriver.perform(.query(target: "main", selector: selector), targets: targets)
                Issue.record("坏 selector 该回 js_error：\(selector)")
            } catch let error as SmokeDriver.SmokeError {
                #expect(error == .jsError, "\(selector)")
            }
        }
        // 末尾一个反斜杠在 CSS 里合法：匹配 0 个，不抛也不执行任何东西
        let trailing = try result(try await SmokeDriver.perform(.query(target: "main", selector: "#t\\"), targets: targets))
        #expect(trailing["total"] as? Int == 0)
        let matched = try result(try await SmokeDriver.perform(.query(target: "main", selector: "[id='t']"), targets: targets))
        #expect(matched["total"] as? Int == 1)
    }

    @Test("模板是写死的常量：不含 innerHTML／eval／Function／document.write，只有四张；跑在独立的 rsmoke content world 里（S7）")
    func templatesAreConstants() {
        #expect(SmokeDriver.Script.bodies.count == 4)
        #expect(SmokeDriver.scriptWorld.name == "rsmoke")
        for body in SmokeDriver.Script.bodies {
            for banned in ["innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "Function(", "document.write", "setTimeout(", "setInterval(", "srcdoc"] {
                #expect(!body.contains(banned), "模板里不该有 \(banned)")
            }
        }
    }

    @Test("真页面：query #memberInput 是 textarea，setValue 后 #memberSend 可用，Escape 送得进，windows 报 main 已加载")
    func realClientPage() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("rsmoke-page-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        let suite = "rsmoke-page-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        defer { client.teardown() }
        try #require(try await waitUntil { client.bridge.pageLoaded })
        let targets = SmokeDriver.Targets(
            resolve: { id in
                guard id == "main", let web = client.bridge.webView else { throw SmokeDriver.SmokeError.badTarget }
                return web
            },
            windows: { ["main": ["loaded": client.bridge.pageLoaded], "panels": [[String: Any]]()] },
            language: { _ in },
            currentLanguage: { "zh" })
        func run(_ request: SmokeDriver.Request) async throws -> [String: Any] {
            try result(try await SmokeDriver.perform(request, targets: targets))
        }
        let input = try await run(.query(target: "main", selector: "#memberInput"))
        let inputElements = try #require(input["elements"] as? [[String: Any]])
        #expect(inputElements.count == 1)
        #expect(inputElements.first?["tag"] as? String == "textarea")
        let attributes = try #require(inputElements.first?["attrs"] as? [String: Any])
        #expect(attributes["id"] as? String == "memberInput")
        #expect(inputElements.first?["rect"] is [String: Any])
        _ = try await run(.setValue(target: "main", selector: "#memberInput", text: "rsmoke 冒烟"))
        let send = try await run(.query(target: "main", selector: "#memberSend"))
        let sendElements = try #require(send["elements"] as? [[String: Any]])
        #expect(sendElements.first?["disabled"] as? Bool == false)
        #expect(sendElements.first?["tag"] as? String == "button")
        let escape = try await run(.key(target: "main", selector: "#memberInput", key: "Escape"))
        #expect(escape["sent"] as? Bool == true)   // 窗口没在前台，focus 成不成功不归驱动管
        let windows = try await run(.windows)
        let main = try #require(windows["main"] as? [String: Any])
        #expect(main["loaded"] as? Bool == true)
        // 浮窗 id 没拆出来：bad_target；非标识符的 target 在解析层就拒
        do {
            _ = try await run(.query(target: "member", selector: "body"))
            Issue.record("没拆出的浮窗该回 bad_target")
        } catch let error as SmokeDriver.SmokeError {
            #expect(error == .badTarget)
        }
        #expect(SmokeDriver.Request.parse(Data(##"{"action":"query","target":"../x","selector":"body"}"##.utf8)) == .failure(.badParams))
    }

    // MARK: - 原生出口

    private struct RealPage {
        let client: ClientWindow
        let defaults: UserDefaults
        let suite: String
        let root: URL
        @MainActor func cleanUp() {
            client.teardown()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: root)
        }
    }

    /// 真页面实例：临时 FLEET_HOME、私有偏好域；窗口不 show、不激活。
    private func realClient() async throws -> RealPage {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("rsmoke-page-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        let suite = "rsmoke-page-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        do { try #require(try await waitUntil { client.bridge.pageLoaded }) } catch { client.teardown(); throw error }
        return RealPage(client: client, defaults: defaults, suite: suite, root: root)
    }

    @Test("真页面：口子开着时文件框缝立刻 finish(nil)；选文件夹／导入事项／打开终端／打开文件只记日志、原出口不走；click #sayFile 回 not_clickable 不碰缝；点附件按钮网页要开文件框，被缝关掉")
    func nativeExitsBlockedOnRealPage() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        // 原出口换成计数器：这里不测真开终端／外部程序，只看拦没拦
        let opened = Counter(), items = Counter(), picks = Counter()
        client.bridge.onOpenTerminal = { _, _ in opened.value += 1 }
        client.bridge.onOpenItem = { _, _, _ in items.value += 1 }
        client.bridge.presentFolderPicker = { finish in picks.value += 1; finish(nil) }
        // mount 装的就是这一套；外面再套一层记录名字
        SmokeDriver.blockNativeExits(on: client)
        let sink = try #require(client.bridge.blockNativeExits)
        let panel = try #require(client.modules.presentOpenPanel)
        var blocked: [String] = []
        let panels = Counter()
        client.bridge.blockNativeExits = { name in blocked.append(name); sink(name) }
        client.modules.presentOpenPanel = { request, finish in panels.value += 1; return panel(request, finish) }
        // 缝本身：一调就 finish(nil)，回一个能调的收尾
        var finished = false
        let present = try #require(client.modules.presentOpenPanel)
        let dismiss = present(ModuleWindows.FilePickerRequest(
            allowsMultipleSelection: false, allowsDirectories: false, imagesOnly: false, hostWindow: nil)) { urls in
            #expect(urls == nil)
            finished = true
        }
        #expect(finished)
        dismiss()
        #expect(panels.value == 1)
        // 四条消息从真页面发到原生：只记日志，原出口一次都不走
        func post(_ body: String) async throws {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        try await post("{type:'openTerminal', key:'rsmoke-k', name:'n'}")
        try await post("{type:'openItem', kind:'question', id:'q1', name:'n'}")
        try await post("{type:'pickFolder', id:'cwd-1', key:'rsmoke-k'}")
        try await post("{type:'importMatters'}")
        #expect(try await waitUntil { blocked.count == 4 })
        #expect(blocked.sorted() == ["importMatters", "openItem", "openTerminal", "pickFolder"])
        #expect(opened.value == 0 && items.value == 0 && picks.value == 0)
        // 模板这一道：隐藏的文件框本身就 not_clickable，网页的 click() 都不发
        let targets = SmokeDriver.Targets(resolve: { _ in web }, windows: { [:] }, language: { _ in }, currentLanguage: { "" })
        do {
            _ = try await SmokeDriver.perform(.click(target: "main", selector: "#sayFile"), targets: targets)
            Issue.record("#sayFile 该回 not_clickable")
        } catch let error as SmokeDriver.SmokeError {
            #expect(error == .notClickable)
        }
        #expect(panels.value == 1)
        // 原生这一道：附件按钮是看得见的普通按钮，网页自己调 sayFile.click() 要开文件框，WebKit 回调到缝上立刻关掉
        let attach = try result(try await SmokeDriver.perform(.click(target: "main", selector: "#sayFileBtn"), targets: targets))
        #expect(attach["clicked"] as? Bool == true)
        #expect(try await waitUntil { panels.value == 2 })
        #expect(try await web.evaluateJavaScript("document.getElementById('sayFile').files.length") as? Int == 0)
    }

    @Test("回归：驱动没开时 blockNativeExits、presentOpenPanel 都是 nil（行为与改前一样），openTerminal／openItem／pickFolder 照旧走到原出口")
    func nativeExitsUnchangedWhenDriverOff() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        #expect(client.bridge.blockNativeExits == nil)
        #expect(client.modules.presentOpenPanel == nil)
        let opened = Counter(), items = Counter(), picks = Counter()
        client.bridge.onOpenTerminal = { _, _ in opened.value += 1 }
        client.bridge.onOpenItem = { _, _, _ in items.value += 1 }
        client.bridge.presentFolderPicker = { finish in picks.value += 1; finish(nil) }
        // importMatters 没缝、会弹真框并激活程序，这条不跑
        for body in ["{type:'openTerminal', key:'rsmoke-k', name:'n'}", "{type:'openItem', kind:'question', id:'q1', name:'n'}",
                     "{type:'pickFolder', id:'cwd-1', key:'rsmoke-k'}"] {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        #expect(try await waitUntil { opened.value == 1 && items.value == 1 && picks.value == 1 })
    }

    // MARK: - 消息拦截与分发

    /// 网页 `type:` 字面量里不是发给原生 `fleet` 的：island.html／drawer.html 内部 dispatch 的界面事件（这两页现在没有 Swift 代码加载，
    /// 只加载 client.html）、chat.js 气泡的种类（text）、paper-plane.js 的事件种类（pointercancel）。
    private static let webOnlyTypes: Set<String> = [
        "answered", "answeredDone", "back", "choose", "click", "collapse", "hoverDwell", "init",
        "notice", "noticeDone", "pointerEnter", "pointerLeave", "pointercancel", "select", "side", "tabClick", "text",
    ]

    /// 拦截表里留着第二层 `nativeExitBlocked("<名>")` 的那几个，包括会发起 SSH 的外舰发话和推送。
    private static let secondLayerNames: Set<String> = [
        "importMatters", "openTerminal", "openItem", "openOwnerRoomFile", "pickFolder",
        "remoteAdd", "remoteConnect", "terminalWindow", "revealReportSurface",
        "importFleet", "newCaptain", "newSecretary",
        "peerSay", "remotePeerPush",
    ]

    /// moduleLayout 里驱动开着时要拦的子命令。
    /// resizeDetail：dialog 时 focusForKeyboard 会激活程序；驱动下 usageDetail 已拦，详情面板本就不存在。
    private static let moduleLayoutBlockedWhileDriving: Set<String> = [
        "composerMenu", "present", "focusPanel", "usageDetail", "revealPanel", "prepareFilePick", "resizeDetail",
    ]

    /// 消息口表：名字 → 驱动开着时怎么办。
    private static let messageHandlerTable: [String: String] = [
        "fleet": "入口闸门：默认拒绝，按 type／moduleLayout 子命令放行",
        "boardRequest": "核主帧、client.html 和看板来源；驱动放行 GET 和私有 tmux 的 crew 新建，其他写请求回 403 并记一次",
        "memberWorkspace": "换口：SmokeDriver 换成只记拦截、回空的 BlockedMemberWorkspace",
    ]

    /// apps/mac 目录：#filePath 是 Tests/FleetAppTests/本文件，退三级；编译器若给相对路径，就按当前目录找。
    private func macRoot() throws -> URL {
        let candidates = [URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent(),
            URL(fileURLWithPath: FileManager.default.currentDirectoryPath)]
        return try #require(candidates.first { FileManager.default.fileExists(atPath: $0.appendingPathComponent("Package.swift").path) })
    }

    private func sourceText(_ relative: String) throws -> String {
        try String(contentsOf: macRoot().appendingPathComponent(relative), encoding: .utf8)
    }

    private func webBridgeSource() throws -> String { try sourceText("Sources/FleetApp/WebBridge.swift") }

    /// Sources/FleetApp 下全部 .swift（含子目录），名字是相对 Sources/FleetApp 的路径。
    private func appSwiftSources() throws -> [(name: String, text: String)] {
        let dir = try macRoot().appendingPathComponent("Sources/FleetApp").standardizedFileURL.resolvingSymlinksInPath()
        let walker = try #require(FileManager.default.enumerator(at: dir, includingPropertiesForKeys: nil))
        var sources: [(name: String, text: String)] = []
        for case let file as URL in walker where file.pathExtension == "swift" {
            let path = file.standardizedFileURL.resolvingSymlinksInPath().path
            sources.append((String(path.dropFirst(dir.path.count + 1)), try String(contentsOf: file, encoding: .utf8)))
        }
        try #require(sources.count > 30, "Sources/FleetApp 下的 .swift 太少：\(sources.count)")
        return sources.sorted { $0.name < $1.name }
    }

    /// 正则第 1 组抓到的 (名字, 文件)。
    private func captures(_ pattern: String, in files: [(name: String, text: String)]) throws -> [(String, String)] {
        let regex = try #require(try? NSRegularExpression(pattern: pattern))
        var found: [(String, String)] = []
        for file in files {
            for match in regex.matches(in: file.text, range: NSRange(file.text.startIndex..., in: file.text)) {
                guard let range = Range(match.range(at: 1), in: file.text) else { continue }
                found.append((String(file.text[range]), file.name))
            }
        }
        return found
    }

    /// Resources/web 下所有 .html／.js（css、json 没有 type: 字面量），加上 Swift 里嵌给网页的脚本
    /// （含 messageHandlers. 的 .swift，现在只有 WebLogScript.swift，webError 从它发，也算网页侧）。
    private func webSources() throws -> [(name: String, text: String)] {
        let root = try macRoot()
        let dir = root.appendingPathComponent("Sources/FleetApp/Resources/web")
        let files = try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)
            .filter { ["html", "js"].contains($0.pathExtension) }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        var sources: [(name: String, text: String)] = []
        for file in files { sources.append((file.lastPathComponent, try String(contentsOf: file, encoding: .utf8))) }
        try #require(sources.count > 20, "网页文件太少：\(sources.map(\.name))")
        let swifts = try FileManager.default.contentsOfDirectory(at: root.appendingPathComponent("Sources/FleetApp"), includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "swift" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        for file in swifts {
            let text = try String(contentsOf: file, encoding: .utf8)
            if text.contains("messageHandlers.") { sources.append((file.lastPathComponent, text)) }
        }
        try #require(sources.contains { $0.name == "WebLogScript.swift" }, "Swift 内嵌脚本没扫到：\(sources.map(\.name))")
        return sources
    }

    /// `switch type` 里每个 case 标签上的消息名；一个标签可以带几个名字，跨两行也算。
    private func webBridgeMessageNames(in source: String) throws -> [String] {
        let regex = try #require(try? NSRegularExpression(pattern: #"case\s+((?:"[A-Za-z0-9_]+"\s*,?\s*)+):"#))
        var names: [String] = []
        for match in regex.matches(in: source, range: NSRange(source.startIndex..., in: source)) {
            let label = try #require(Range(match.range(at: 1), in: source).map { String(source[$0]) })
            for part in label.components(separatedBy: ",") {
                let name = part.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "\""))
                if !name.isEmpty { names.append(name) }
            }
        }
        return names
    }

    @Test("源码（从网页侧扫）：Resources/web 每个type: \'…\' 恰在 WebBridge 放行表／拦截表／非原生表之一（新按钮不分类就红）；两表里的名字网页都还在发；WebBridge.swift 的 case 标签和 if type == 也都在表里，第二层那几个都有 nativeExitBlocked；messageHandlers.<口> 和 Swift 注册的消息口都在口子表里；moduleLayout 子命令网页发的和原生接的都在两张子命令表之一")
    func webMessagesAreClassified() throws {
        let web = try webSources()
        let bridge = try webBridgeSource()
        let allowed = WebBridge.allowedWhileDriving, blocked = WebBridge.knownBlockedWhileDriving
        #expect(allowed.isDisjoint(with: blocked), "两表重叠：\(allowed.intersection(blocked).sorted())")
        #expect(!allowed.contains("moduleLayout") && !blocked.contains("moduleLayout"), "moduleLayout 按子命令另放，不进 type 表")
        // 1. 网页发的 type 字面量：每个都要有归属
        let types = try captures(#"type\s*:\s*["']([A-Za-z0-9_]+)["']"#, in: web)
        #expect(types.count > 40, "没抓到 type 字面量：\(types.count)")
        let unclassified = Set(types.map(\.0)).subtracting(allowed).subtracting(blocked)
            .subtracting(Self.webOnlyTypes).subtracting(["moduleLayout"]).sorted()
        #expect(unclassified.isEmpty, "网页发了、三张表里都没有的 type（新按钮漏分类）：\(unclassified)")
        for name in Self.webOnlyTypes.sorted() {
            #expect(types.contains { $0.0 == name }, "非原生表里的 \(name) 网页里已经没有了，删掉这行")
        }
        // 2. 两表里的名字，网页还在发（remote* 经 send('…') 发，这里只认带引号的名字）
        let quoted = Set(try captures(#"["']([A-Za-z0-9_]+)["']"#, in: web).map(\.0))
        let stale = allowed.union(blocked).filter { !quoted.contains($0) }.sorted()
        #expect(stale.isEmpty, "表里有、网页已经不发的名字：\(stale)")
        // 3. 原生：case 标签和 if type == 都要在表里；第二层那几个要有 nativeExitBlocked("<名>")，放行表一个都没有
        let labels = try webBridgeMessageNames(in: bridge)
        #expect(labels.count > 30, "没抓到 case 标签：\(labels)")
        let nativeNames = Set(labels).union(try captures(#"if type == "([A-Za-z0-9_]+)""#, in: [("WebBridge.swift", bridge)]).map(\.0))
        let nativeUnclassified = nativeNames.subtracting(allowed).subtracting(blocked).subtracting(["moduleLayout"]).sorted()
        #expect(nativeUnclassified.isEmpty, "WebBridge.swift 处理了、两表里没有：\(nativeUnclassified)")
        for name in Self.secondLayerNames {
            #expect(bridge.contains("nativeExitBlocked(\"\(name)\")"), "\(name) 该有第二层 nativeExitBlocked(\"\(name)\")")
        }
        for name in allowed {
            #expect(!bridge.contains("nativeExitBlocked(\"\(name)\")"), "\(name) 在放行表里，源码却拦了")
        }
        // 4. 消息口：网页用的、Swift 注册的，都恰在口子表里
        let webHandlers = Set(try captures(#"messageHandlers\??\.([A-Za-z0-9_]+)"#, in: web).map(\.0))
        //    Swift 侧扫 Sources/FleetApp 下全部 .swift；SmokeDriver.swift 是驱动开着时换口，单独记，不算新口。
        let swiftSources = try appSwiftSources()
        try #require(swiftSources.contains { $0.name == "ClientWindow.swift" } && swiftSources.contains { $0.name == "WebBridge.swift" },
                     "Swift 源码没扫全：\(swiftSources.count) 个")
        let registration = #"(?:\.add|addScriptMessageHandler)\((?:[^()]|\([^()]*\)){0,200}?name:\s*"([A-Za-z0-9_]+)""#
        let registered = try captures(registration, in: swiftSources)
        let swiftHandlers = Set(registered.filter { $0.1 != "SmokeDriver.swift" }.map(\.0))
        let driverSwaps = registered.filter { $0.1 == "SmokeDriver.swift" }.map(\.0)
        #expect(swiftHandlers == ["fleet", "boardRequest", "memberWorkspace"],
                "Swift 注册的消息口变了：\(registered.filter { $0.1 != "SmokeDriver.swift" }.map { "\($0.1): \($0.0)" }.sorted())")
        #expect(driverSwaps == ["memberWorkspace"], "SmokeDriver.swift 的换口变了：\(driverSwaps)")
        #expect(Set(driverSwaps).isSubset(of: swiftHandlers), "SmokeDriver 换的口子得是正式代码已经注册的：\(driverSwaps)")
        #expect(webHandlers.isSubset(of: Set(Self.messageHandlerTable.keys)), "网页用了口子表外的消息口：\(webHandlers.sorted())")
        #expect(swiftHandlers.isSubset(of: Set(Self.messageHandlerTable.keys)), "Swift 注册了口子表外的消息口：\(swiftHandlers.sorted())")
        #expect(Set(Self.messageHandlerTable.keys).isSubset(of: swiftHandlers), "口子表里有、Swift 没注册的口子")
        // 5. moduleLayout 子命令：网页发的（post('…', id, …)、command: '…'）和原生接的（command == "…"）都要有归属。
        //    floating-window.js 里 floatDrag 自己有个 post(phase) 只带一个参数（end／start／move），不是子命令，不认；
        //    只扫含 moduleLayout 的文件，WebLogScript.swift 自己的 post("error", …) 日志函数不认。
        let moduleWindows = try sourceText("Sources/FleetApp/ModuleWindows.swift")
        let layoutSenders = web.filter { $0.text.contains("moduleLayout") }
        let webCommands = Set(try captures(#"\bpost\(\s*["']([A-Za-z0-9_]+)["']\s*,"#, in: layoutSenders).map(\.0))
            .union(try captures(#"command\s*:\s*["']([A-Za-z0-9_]+)["']"#, in: web).map(\.0))
        let nativeCommands = Set(try captures(#"command == "([A-Za-z0-9_]+)""#, in: [("ModuleWindows.swift", moduleWindows)]).map(\.0))
        let commandsAllowed = WebBridge.moduleLayoutAllowedWhileDriving, commandsBlocked = Self.moduleLayoutBlockedWhileDriving
        #expect(commandsAllowed.isDisjoint(with: commandsBlocked), "子命令两表重叠")
        #expect(nativeCommands.count > 20, "没抓到原生子命令：\(nativeCommands.sorted())")
        let commandsUnknown = webCommands.union(nativeCommands).subtracting(commandsAllowed).subtracting(commandsBlocked).sorted()
        #expect(commandsUnknown.isEmpty, "没分类的 moduleLayout 子命令：\(commandsUnknown)")
        let commandsStale = commandsAllowed.union(commandsBlocked).subtracting(webCommands).subtracting(nativeCommands).sorted()
        #expect(commandsStale.isEmpty, "子命令表里有、网页和原生都没有的：\(commandsStale)")
    }

    @Test("真页面：驱动开着时 click #remoteControls > button（添加远程主机…）点得到，onRemoteMessage 一次都不调、拦截器记一次 remoteAdd（原出口换桩，不弹真框）")
    func remoteAddButtonBlockedWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        // 真走 RemoteBoards.add() 会 runModal 卡住主线程：原出口换成只记录的桩
        let remote = Counter()
        var remoteTypes: [String] = []
        client.bridge.onRemoteMessage = { type, _ in remote.value += 1; remoteTypes.append(type) }
        SmokeDriver.blockNativeExits(on: client)
        let sink = try #require(client.bridge.blockNativeExits)
        var blocked: [String] = []
        client.bridge.blockNativeExits = { name in blocked.append(name); sink(name) }
        let targets = SmokeDriver.Targets(resolve: { _ in web }, windows: { [:] }, language: { _ in }, currentLanguage: { "" })
        let click = try result(try await SmokeDriver.perform(.click(target: "main", selector: "#remoteControls > button"), targets: targets))
        #expect(click["clicked"] as? Bool == true)
        #expect(click["text"] as? String == "添加远程主机…")
        #expect(try await waitUntil { blocked.count == 1 })
        #expect(blocked == ["remoteAdd"])
        #expect(remote.value == 0)
        #expect(remoteTypes.isEmpty)
    }

    @Test("真页面：驱动开着时 remoteConnect／terminalWindow／revealReportSurface／importFleet／newCaptain／newSecretary 只记日志，onRemoteMessage／onTerminalWindow／onRevealReportSurface／onMessage 一次都不调（原出口换桩）")
    func blockedMessagesOnlyLogWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        let remote = Counter(), windows = Counter(), reports = Counter(), messages = Counter()
        client.bridge.onRemoteMessage = { _, _ in remote.value += 1 }
        client.bridge.onTerminalWindow = { _, _ in windows.value += 1 }
        client.bridge.onRevealReportSurface = { reports.value += 1 }
        client.bridge.onMessage = { _, _ in messages.value += 1 }
        SmokeDriver.blockNativeExits(on: client)
        let sink = try #require(client.bridge.blockNativeExits)
        var blocked: [String] = []
        client.bridge.blockNativeExits = { name in blocked.append(name); sink(name) }
        for body in ["{type:'remoteConnect', host:'h1'}", "{type:'terminalWindow', key:'rsmoke-k'}",
                     "{type:'revealReportSurface'}", "{type:'importFleet'}", "{type:'newCaptain'}", "{type:'newSecretary'}"] {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        #expect(try await waitUntil { blocked.count == 6 })
        #expect(blocked.sorted() == ["importFleet", "newCaptain", "newSecretary", "remoteConnect", "revealReportSurface", "terminalWindow"])
        #expect(remote.value == 0 && windows.value == 0 && reports.value == 0 && messages.value == 0)
    }

    @Test("回归：驱动没开时 remoteAdd／remoteConnect 照旧到 onRemoteMessage、terminalWindow 照旧到 onTerminalWindow、revealReportSurface 照旧到 onRevealReportSurface、importFleet 照旧到 onMessage（桩计数，不弹真框、不开窗）")
    func nativeExitsUnchangedWhenDriverOffForRemoteAndTerminalWindow() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        #expect(client.bridge.blockNativeExits == nil)
        let remote = Counter(), windows = Counter(), reports = Counter(), messages = Counter()
        var remoteTypes: [String] = [], messageTypes: [String] = []
        client.bridge.onRemoteMessage = { type, _ in remote.value += 1; remoteTypes.append(type) }
        client.bridge.onTerminalWindow = { _, _ in windows.value += 1 }
        client.bridge.onRevealReportSurface = { reports.value += 1 }
        client.bridge.onMessage = { type, _ in messages.value += 1; messageTypes.append(type) }
        for body in ["{type:'remoteAdd'}", "{type:'remoteConnect', host:'h1'}", "{type:'terminalWindow', key:'rsmoke-k'}",
                     "{type:'revealReportSurface'}", "{type:'importFleet'}"] {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        #expect(try await waitUntil { remote.value == 2 && windows.value == 1 && reports.value == 1 && messages.value == 1 })
        #expect(remoteTypes.sorted() == ["remoteAdd", "remoteConnect"])
        #expect(messageTypes == ["importFleet"])
    }

    // MARK: - 默认拒绝与工作目录选择

    /// 驱动开着的那一套装到真页面上，外面套一层记名字。
    private func driving(_ page: RealPage, environment: [String: String] = [:]) throws -> (web: WKWebView, blocked: () -> [String]) {
        SmokeDriver.blockNativeExits(on: page.client, environment: environment)
        let sink = try #require(page.client.bridge.blockNativeExits)
        var blocked: [String] = []
        page.client.bridge.blockNativeExits = { name in blocked.append(name); sink(name) }
        let web = try #require(page.client.bridge.webView)
        return (web, { blocked })
    }

    /// 「新增成员」表单要向看板取成员选项：单测里没有看板，给固定答复。
    private func stubMemberOptions(_ page: RealPage, web: WKWebView) async throws {
        page.client.bridge.setBoardURL(try #require(URL(string: "http://127.0.0.1:1/api/board")))
        _ = try await web.evaluateJavaScript("""
            (function(){
              const original = window.BoardRequest.fetch;
              const options = {roles:['crew','captain'], parents:[], vendors:[{id:'claude', models:[]}]};
              window.BoardRequest.fetch = function(url, init) {
                if (String(url).endsWith('/member-options')) {
                  return Promise.resolve(new Response(JSON.stringify(options), {status:200, headers:{'Content-Type':'application/json'}}));
                }
                return original(url, init);
              };
              return true;
            })()
            """)
    }

    /// 从子框架发一次 memberWorkspace：原 MemberWorkspacePicker 的守卫不过、回 Unavailable；换上的口子回空串。两条路都不弹框。
    private func memberWorkspaceProbe(_ web: WKWebView) async throws -> String? {
        _ = try await web.evaluateJavaScript("""
            (function(){
              const frame = document.createElement('iframe'); frame.hidden = true; document.body.appendChild(frame);
              try {
                frame.contentWindow.webkit.messageHandlers.memberWorkspace.postMessage({}).then(
                  value => { window.__memberWorkspaceProbe = 'ok:' + JSON.stringify(value); },
                  error => { window.__memberWorkspaceProbe = 'err:' + String(error); });
              } catch (error) { window.__memberWorkspaceProbe = 'throw:' + String(error); }
              return true;
            })()
            """)
        try #require(try await waitUntil {
            (try await web.evaluateJavaScript("window.__memberWorkspaceProbe || ''") as? String)?.isEmpty == false
        })
        return try await web.evaluateJavaScript("window.__memberWorkspaceProbe") as? String
    }

    @Test("默认拒绝：驱动开着时从真页面发表外的 probeDefaultExit，onMessage 0 次、拦截器记 1 次；放行的 toggleMoveMode（走 default→onMessage）照旧到 onMessage")
    func defaultDenyWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let messages = Counter()
        var types: [String] = []
        page.client.bridge.onMessage = { type, _ in messages.value += 1; types.append(type) }
        let (web, blocked) = try driving(page)
        func post(_ body: String) async throws {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        try await post("{type:'probeDefaultExit'}")
        #expect(try await waitUntil { blocked().contains("probeDefaultExit") })
        #expect(messages.value == 0)
        try await post("{type:'toggleMoveMode'}")
        #expect(try await waitUntil { types.contains("toggleMoveMode") })
        #expect(blocked() == ["probeDefaultExit"])
    }

    @Test("moduleLayout 子命令：驱动开着时 composerMenu 不进 ModuleWindows.receive（不弹菜单）、拦截器记 moduleLayout/composerMenu；放行的 presentation 照旧到 onModuleMessage")
    func composerMenuBlockedWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let received = Counter()
        // 不进 modules.receive：真 popUp 会进菜单跟踪循环卡住主线程
        page.client.bridge.onModuleMessage = { _, _ in received.value += 1 }
        let (web, blocked) = try driving(page)
        func post(_ body: String) async throws {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        try await post("{type:'moduleLayout', command:'composerMenu', id:'composer'}")
        #expect(try await waitUntil { blocked().contains("moduleLayout/composerMenu") })
        #expect(received.value == 0)
        // resizeDetail 带 dialog:true 时原生会 focusForKeyboard（激活程序）：同样拦、不进 onModuleMessage
        try await post("{type:'moduleLayout', command:'resizeDetail', id:'quota', dialog:true}")
        #expect(try await waitUntil { blocked().contains("moduleLayout/resizeDetail") })
        #expect(received.value == 0)
        try await post("{type:'moduleLayout', command:'presentation', id:'quota', visible:false}")
        #expect(try await waitUntil { received.value == 1 })
        #expect(blocked() == ["moduleLayout/composerMenu", "moduleLayout/resizeDetail"])
    }

    @Test("真页面：驱动开着时 click #addMemberBtn → 「新增成员」表单（成员选项给固定答复）→ click .member-directory button:not([hidden])（选择文件夹…）点得到，memberWorkspace 换上的口子记 1 次拦截、回空：页面照用户取消、不报错、不弹框、程序不激活")
    func memberWorkspaceBlockedWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let (web, blocked) = try driving(page)
        try await stubMemberOptions(page, web: web)
        let targets = SmokeDriver.Targets(resolve: { _ in web }, windows: { [:] }, language: { _ in }, currentLanguage: { "" })
        let add = try result(try await SmokeDriver.perform(.click(target: "main", selector: "#addMemberBtn"), targets: targets))
        #expect(add["clicked"] as? Bool == true)
        // 表单出来、「选择文件夹…」可用（成员选项那一步给了固定答复）
        try #require(try await waitUntil {
            (try await web.evaluateJavaScript("(()=>{const b=document.querySelector('.member-directory button'); return b ? !b.disabled : false;})()") as? Bool) == true
        })
        let wasActive = NSApp.isActive
        let choose = try result(try await SmokeDriver.perform(.click(target: "main", selector: ".member-directory button:not([hidden])"), targets: targets))
        #expect(choose["clicked"] as? Bool == true)
        #expect(choose["text"] as? String == "选择文件夹…")
        #expect(try await waitUntil { blocked() == ["memberWorkspace"] })
        // 页面照「用户取消选择」：标签还是自动分配、恢复按钮不出现、没有报错、按钮回来可用
        let state = try #require(try await web.evaluateJavaScript("""
            (()=>{const d=document.querySelector('.member-directory'); const bs=d.querySelectorAll('button'); return {
              label: d.querySelector('span').textContent, resetHidden: bs[1].hidden, disabled: bs[0].disabled,
              error: document.querySelector('.member-ops-dialog p[role=status]').textContent};})()
            """) as? [String: Any])
        #expect(state["label"] as? String == "自动分配独立工位")
        #expect(state["resetHidden"] as? Bool == true)
        #expect(state["disabled"] as? Bool == false)
        #expect(state["error"] as? String == "")
        // 没弹框、没激活
        #expect(!NSApp.windows.contains { $0 is NSOpenPanel })
        #expect(NSApp.isActive == wasActive)
        // 子框架发也回空（换上的口子不弹框）
        #expect(try await memberWorkspaceProbe(web) == "ok:\"\"")
    }

    @Test("回归：驱动没开时表外的 probeDefaultExit 照旧交 onMessage；memberWorkspace 口子上挂的还是原 MemberWorkspacePicker（从子框架发，守卫不过回 Unavailable；不弹真框、不走选框那一步）")
    func defaultAllowWhenDriverOff() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let client = page.client
        let web = try #require(client.bridge.webView)
        #expect(client.bridge.blockNativeExits == nil)
        let messages = Counter()
        var types: [String] = []
        client.bridge.onMessage = { type, _ in messages.value += 1; types.append(type) }
        _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage({type:'probeDefaultExit'}); true")
        #expect(try await waitUntil { types == ["probeDefaultExit"] })
        // 守卫拒绝的是 Error 对象，String(error) 带前缀，只认结尾
        let probe = try await memberWorkspaceProbe(web)
        #expect(probe?.hasSuffix("Unavailable") == true, "原口子的守卫没拦住子框架，回的是：\(probe ?? "nil")")
    }

    // MARK: - 看板写请求与 dockRail 字段

    /// 管理服务换成只记录的桩（BoardRecorder），看板地址指 127.0.0.1:9。bridge 对它是 weak，调用方要拿住。
    private func recordingBoard(_ page: RealPage) throws -> BoardServer {
        BoardRecorder.reset()
        let env = try FleetEnv.load(["FLEET_HOME": page.root.path, "FLEET_SCRIPTS_DIR": page.root.path, "FLEET_TMUX": "/usr/bin/false"])
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [BoardRecorder.self]
        let server = BoardServer(env, configuration: config)
        page.client.bridge.managementServer = server
        page.client.bridge.setBoardURL(try #require(URL(string: "http://127.0.0.1:9/api/board")))
        return server
    }

    /// 驱动点「新增成员」→ 填成员名 → 点提交。
    private func submitNewMember(_ web: WKWebView) async throws {
        let targets = SmokeDriver.Targets(resolve: { _ in web }, windows: { [:] }, language: { _ in }, currentLanguage: { "" })
        func run(_ request: SmokeDriver.Request) async throws -> [String: Any] {
            try result(try await SmokeDriver.perform(request, targets: targets))
        }
        let name = ".member-ops-dialog [data-field=name] input"
        #expect(try await run(.click(target: "main", selector: "#addMemberBtn"))["clicked"] as? Bool == true)
        try #require(try await waitUntil {
            (try await web.evaluateJavaScript("!!document.querySelector(\"\(name)\")") as? Bool) == true
        }, "成员选项没取到，表单没出来：\(BoardRecorder.requests())")
        _ = try await run(.setValue(target: "main", selector: name, text: "rsmoke-probe"))
        #expect(try await run(.click(target: "main", selector: ".member-ops-dialog button[type=submit]"))["clicked"] as? Bool == true)
    }

    /// 页面里经 BoardRequest.fetch 取一次看板，回 HTTP 状态。
    private func fetchBoardThroughPage(_ web: WKWebView) async throws -> Int? {
        try await web.callAsyncJavaScript("return (await BoardRequest.fetch('http://127.0.0.1:9/api/board')).status;",
                                          arguments: [:], in: nil, contentWorld: .page) as? Int
    }

    private func boardWrite(_ web: WKWebView, _ url: URL, method: String = "POST", body: Any) async throws -> [String: Any] {
        try #require(try await web.callAsyncJavaScript("""
            const reply = await BoardRequest.fetch(url, {method, body: JSON.stringify(body)});
            return {status: reply.status, text: await reply.text()};
            """, arguments: ["url": url.absoluteString, "method": method, "body": body],
            in: nil, contentWorld: .page) as? [String: Any])
    }

    @Test("Driven board writes only admit crew creation on a temporary tmux socket",
          arguments: ["private", "missing", "outside"])
    func crewWritePolicy(_ socket: String) async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let board = try recordingBoard(page)
        defer { withExtendedLifetime(board) {} }
        let environment: [String: String] = switch socket {
        case "private": ["FLEET_TMUX_SOCKET": page.root.appendingPathComponent("tmux.sock").path]
        case "outside": ["FLEET_TMUX_SOCKET": "/var/empty/smoke.sock"]
        default: [:]
        }
        let (web, blocked) = try driving(page, environment: environment)
        let base = try #require(URL(string: "http://127.0.0.1:9/api/"))
        let crew = ["role": "crew"]
        let cases: [(String, String, Any)] = [
            ("member-create", "POST", crew), ("member-create", "POST", ["role": "captain"]),
            ("member-create", "POST", ["role": "secretary"]), ("member-create", "POST", [String: String]()),
            ("member-create", "POST", ["crew"]), ("member-create", "PUT", crew),
            ("member-close", "POST", crew), ("reseat", "POST", crew),
        ]
        for (path, method, body) in cases {
            let previous = blocked().count
            let reply = try await boardWrite(web, base.appendingPathComponent(path), method: method, body: body)
            let allowed = socket == "private" && path == "member-create" && method == "POST" && body as? [String: String] == crew
            #expect(reply["status"] as? Int == (allowed ? 202 : 403))
            #expect(Array(blocked().dropFirst(previous)) == (allowed ? [] : ["boardRequest/" + path]))
        }
        #expect(BoardRecorder.requests().filter { !$0.hasPrefix("GET ") } == (socket == "private" ? ["POST /api/member-create"] : []))
    }

    @Test("Driven crew creation refuses named sockets in the current user's tmux directory",
          arguments: ["/private/tmp/tmux-\(getuid())/fleet", "/tmp/tmux-\(getuid())/fleet",
                      FileManager.default.temporaryDirectory.appendingPathComponent("tmux-\(getuid())/default").path])
    func liveTmuxDirectoryRefusesCrew(_ socket: String) async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let board = try recordingBoard(page)
        defer { withExtendedLifetime(board) {} }
        let (web, blocked) = try driving(page, environment: ["FLEET_TMUX_SOCKET": socket])
        let url = try #require(URL(string: "http://127.0.0.1:9/api/member-create"))
        let reply = try await boardWrite(web, url, body: ["role": "crew"])
        #expect(reply["status"] as? Int == 403)
        #expect(blocked() == ["boardRequest/member-create"])
        #expect(BoardRecorder.requests().allSatisfy { $0.hasPrefix("GET ") })
    }

    @Test("Driven crew creation reaches the real board and only the private tmux session")
    func createsCrewOnPrivateSocket() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let fm = FileManager.default
        let mac = try macRoot()
        let fixtures = mac.appendingPathComponent("Tests/Fixtures/SmokeCrew")
        let scripts = page.root.appendingPathComponent("scripts")
        let wrapper = scripts.appendingPathComponent("fleet-board")
        let bin = page.root.appendingPathComponent("bin")
        try fm.createDirectory(at: wrapper, withIntermediateDirectories: true)
        try fm.createDirectory(at: bin, withIntermediateDirectories: true)
        let realBoard = mac.deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("scripts/fleet-board")
        try fm.createSymbolicLink(at: wrapper.appendingPathComponent("original"), withDestinationURL: realBoard)
        try fm.copyItem(at: fixtures.appendingPathComponent("server.py"), to: wrapper.appendingPathComponent("server.py"))
        for name in ["tmux", "osascript", "open", "cursor-agent"] {
            let target = bin.appendingPathComponent(name)
            try fm.copyItem(at: fixtures.appendingPathComponent("terminal.py"), to: target)
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: target.path)
        }
        try """
            def run_until_complete(*args, **kwargs):
                import os
                from pathlib import Path
                with (Path(os.environ["FLEET_HOME"]) / "terminal.jsonl").open("a") as log:
                    print('["iterm2"]', file=log)
                raise RuntimeError("unexpected iTerm call")
            """.write(to: bin.appendingPathComponent("iterm2.py"), atomically: true, encoding: .utf8)

        let socket = page.root.appendingPathComponent("crew.sock").path
        let environment = ["FLEET_HOME": page.root.path, "FLEET_SCRIPTS_DIR": scripts.path,
                           "FLEET_TMUX_SOCKET": socket, "FLEET_TMUX": bin.appendingPathComponent("tmux").path,
                           "FLEET_BOARD_PORT": "0"]
        let env = try FleetEnv.load(environment)
        try #"{"lead":{"role":"captain","name":"Lead","backend":"tmux"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let board = BoardServer(env)
        defer { board.stop() }
        let api = try await board.ensureRunning().appendingPathComponent("api")
        page.client.bridge.managementServer = board
        page.client.bridge.setBoardURL(api.appendingPathComponent("board"))
        let (web, blocked) = try driving(page, environment: environment)
        let opened = Counter()
        page.client.bridge.onOpenTerminal = { _, _ in opened.value += 1 }
        let body = ["request_id": "private-crew", "name": "smoke-crew", "role": "crew",
                    "captain": "lead", "vendor": "cursor-agent"]
        let submitted = try await boardWrite(web, api.appendingPathComponent("member-create"), body: body)
        try #require(submitted["status"] as? Int == 202, "Board reply: \(submitted)")
        let operation = api.appendingPathComponent("member-operation")
            .appending(queryItems: [URLQueryItem(name: "request_id", value: "private-crew")])
        var receipt: [String: Any] = [:]
        let finished = try await waitUntil({
            let response = try await board.managementRequest(method: "GET", url: operation, body: nil)
            receipt = try #require(JSONSerialization.jsonObject(with: response.json) as? [String: Any])
            if receipt["state"] as? String == "done" { return true }
            try await Task.sleep(for: .milliseconds(250))
            return false
        }, timeout: 90)
        #expect(finished && receipt["code"] as? String == "OK", "Board operation: \(receipt)")
        let roster = try JSONSerialization.jsonObject(with: Data(contentsOf: env.fleetTable)) as? [String: [String: Any]]
        #expect(roster?["smoke-crew"]?["backend"] as? String == "tmux")
        #expect(roster?["smoke-crew"]?["role"] as? String == "crew")
        #expect(roster?["smoke-crew"]?["creation_id"] is String)
        let journal = try String(contentsOf: page.root.appendingPathComponent("terminal.jsonl"), encoding: .utf8)
        let calls = try journal.split(separator: "\n").map { try JSONDecoder().decode([String].self, from: Data($0.utf8)) }
        let tmux = calls.filter { $0.first == "tmux" }
        let launches = tmux.filter { $0.dropFirst(3).first == "new-session" }.count
        // The socket file is never created. Resolve the parent directory, which does exist,
        // so /var and /private/var (and /tmp and /private/tmp) name the same private socket.
        func canonicalSocket(_ path: String) -> String {
            let url = URL(fileURLWithPath: path)
            return resolved(url.deletingLastPathComponent()).appendingPathComponent(url.lastPathComponent).path
        }
        let expectedSocket = canonicalSocket(socket)
        let privateOnly = tmux.allSatisfy { call in
            call.count >= 3 && call[0] == "tmux" && call[1] == "-S"
                && canonicalSocket(call[2]) == expectedSocket
                && !call.contains("-L")
        }
        let otherExits = calls.compactMap(\.first).filter { $0 != "tmux" }
        #expect(launches == 1)
        #expect(privateOnly)
        #expect(otherExits.isEmpty)
        #expect(opened.value == 0)
        #expect(blocked().isEmpty)
    }

    @Test("Without a driver all three management POST bodies and responses keep their bytes")
    func unchangedManagementWrites() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let board = try recordingBoard(page)
        defer { withExtendedLifetime(board) {} }
        let web = try #require(page.client.bridge.webView)
        let base = try #require(URL(string: "http://127.0.0.1:9/api/"))
        let paths = ["member-create", "member-close", "reseat"]
        for path in paths {
            let reply = try await boardWrite(web, base.appendingPathComponent(path), body: ["probe": "roundtrip"])
            #expect(reply["status"] as? Int == 202)
            #expect(reply["text"] as? String == #"{"received":"roundtrip"}"#)
        }
        #expect(BoardRecorder.requests().filter { $0.hasPrefix("POST ") } == paths.map { "POST /api/" + $0 })
    }

    @Test("真页面：驱动开着时 click #addMemberBtn → 填成员名 → 点提交，管理服务桩一次 POST 都没收到、拦截器记 boardRequest/member-create、页面照失败收尾；GET /api/member-options、/api/board 照旧到管理服务")
    func boardWritesBlockedWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let server = try recordingBoard(page)
        defer { withExtendedLifetime(server) {} }
        let (web, blocked) = try driving(page)
        try await submitNewMember(web)
        #expect(try await waitUntil { blocked().contains("boardRequest/member-create") })
        // 页面拿到 403 当失败处理：对话框里出提示，「处理中…」不留着
        #expect(try await waitUntil {
            (try await web.evaluateJavaScript("""
                (()=>{const p=document.querySelector('.member-ops-dialog p[role=status]'); return !!p && p.textContent.length>0
                  && ![...document.querySelectorAll('.member-ops-dialog button')].some(b=>b.disabled);})()
                """) as? Bool) == true
        })
        #expect(try await fetchBoardThroughPage(web) == 200)
        let requests = BoardRecorder.requests()
        #expect(!requests.contains { !$0.hasPrefix("GET ") }, "驱动开着时管理服务收到了非 GET：\(requests)")
        #expect(requests.contains("GET /api/member-options"), "\(requests)")
        #expect(requests.contains("GET /api/board"), "\(requests)")
        #expect(blocked() == ["boardRequest/member-create"])
    }

    @Test("回归：驱动没开时同样点「新增成员」→ 填名 → 提交，POST /api/member-create 照旧到管理服务桩，GET 也照旧")
    func boardWritesUnchangedWhenDriverOff() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let server = try recordingBoard(page)
        defer { withExtendedLifetime(server) {} }
        let web = try #require(page.client.bridge.webView)
        #expect(page.client.bridge.blockNativeExits == nil)
        try await submitNewMember(web)
        #expect(try await waitUntil { BoardRecorder.requests().contains("POST /api/member-create") })
        // 桩给操作进度回 404，页面照「没有这个操作」收尾，不再轮询
        #expect(try await waitUntil { BoardRecorder.requests().contains("GET /api/member-operation") })
        #expect(try await fetchBoardThroughPage(web) == 200)
        let requests = BoardRecorder.requests()
        #expect(requests.filter { $0.hasPrefix("POST ") } == ["POST /api/member-create"], "\(requests)")
        #expect(requests.contains("GET /api/member-options") && requests.contains("GET /api/board"), "\(requests)")
    }

    @Test("驱动开着时 dockRail 带 memberOperation／memberMenu／memberOverflow 各发一次，原生 onModuleMessage 桩 0 次、拦截器各记一次 moduleLayout/dockRail.<字段>；不带这些字段的 dockRail 照放")
    func dockRailNativeFieldsBlockedWhileDriving() async throws {
        let page = try await realClient()
        defer { page.cleanUp() }
        let received = Counter()
        // 不进 modules.receive：真走 present() 会激活程序，真 popUp 会进菜单跟踪循环卡住主线程
        page.client.bridge.onModuleMessage = { _, _ in received.value += 1 }
        let (web, blocked) = try driving(page)
        func post(_ body: String) async throws {
            _ = try await web.evaluateJavaScript("window.webkit.messageHandlers.fleet.postMessage(\(body)); true")
        }
        try await post("{type:'moduleLayout', command:'dockRail', id:'composer', memberOperation:'create', key:''}")
        try await post("{type:'moduleLayout', command:'dockRail', id:'composer', memberMenu:'rsmoke-k'}")
        try await post("{type:'moduleLayout', command:'dockRail', id:'composer', memberOverflow:['rsmoke-k']}")
        #expect(try await waitUntil { blocked().count == 3 })
        #expect(blocked() == ["moduleLayout/dockRail.memberOperation", "moduleLayout/dockRail.memberMenu",
                              "moduleLayout/dockRail.memberOverflow"])
        #expect(received.value == 0)
        try await post("{type:'moduleLayout', command:'dockRail', id:'composer', mode:'members', membersVisible:true}")
        #expect(try await waitUntil { received.value == 1 })
        #expect(blocked().count == 3)
    }
}
