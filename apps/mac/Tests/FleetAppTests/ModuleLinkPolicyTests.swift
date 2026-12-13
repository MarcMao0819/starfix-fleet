import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@MainActor
private final class PolicySpy: NSObject, WKNavigationDelegate {
    struct Event {
        let url: URL?
        let type: WKNavigationType
        let isMainFrame: Bool
        let policy: WKNavigationActionPolicy
    }

    let target: WKNavigationDelegate
    var events: [Event] = []
    var finished: WKNavigation?

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        finished = navigation
    }

    init(target: WKNavigationDelegate) {
        self.target = target
        super.init()
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
    ) {
        target.webView?(webView, decidePolicyFor: action) { [weak self] policy in
            self?.events.append(Event(
                url: action.request.url,
                type: action.navigationType,
                isMainFrame: action.sourceFrame.isMainFrame,
                policy: policy
            ))
            decisionHandler(policy)
        }
    }
}

@Suite("ModuleWindows Link Policy", .serialized)
@MainActor
struct ModuleLinkPolicyTests {
    @Test("子视图点击 fleet-delivery 与外链按主窗口规则办，about 与非法导航照旧拦")
    func childWebViewLinkPolicy() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let html = root.appendingPathComponent("preview (A).html")
        try Data("<h1>preview</h1>".utf8).write(to: html)
        let missing = root.appendingPathComponent("missing.html")
        let executable = root.appendingPathComponent("exec.html")
        try Data("<h1>exec</h1>".utf8).write(to: executable)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
        let markdown = root.appendingPathComponent("receipt.md")
        try Data("# receipt".utf8).write(to: markdown)

        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
        ])
        var openedFiles: [URL] = []
        var openedExternal: [URL] = []
        let bridge = WebBridge(env: env) { url in
            openedFiles.append(url)
            return true
        }
        let suite = "linkpopup-policy-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let modules = ModuleWindows(defaults: defaults, displays: { [] })
        defer { modules.teardown() }
        modules.bridge = bridge
        modules.openExternalURL = { url in
            openedExternal.append(url)
            return true
        }

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let child = WKWebView(frame: NSRect(x: 0, y: 0, width: 320, height: 240), configuration: config)
        let spy = PolicySpy(target: modules)
        child.navigationDelegate = spy

        // about:blank existing rule: non-reload -> allow, reload -> cancel
        let blank = try #require(child.load(URLRequest(url: URL(string: "about:blank")!)))
        try #require(try await AppTestWait.until {
            spy.finished === blank && !child.isLoading && spy.events.contains { $0.url?.absoluteString == "about:blank" }
        })
        let aboutLoad = try #require(spy.events.last { $0.url?.absoluteString == "about:blank" })
        #expect(aboutLoad.type != .reload && aboutLoad.policy == .allow)

        let beforeReload = spy.events.count
        child.reload()
        try #require(try await AppTestWait.until { spy.events.count > beforeReload })
        let reloadEvent = try #require(spy.events.dropFirst(beforeReload).first)
        #expect(reloadEvent.type == .reload && reloadEvent.policy == .cancel)

        func encodePath(_ url: URL) throws -> String {
            try #require(url.path.addingPercentEncoding(withAllowedCharacters: .alphanumerics))
        }
        let okPath = try encodePath(html)
        let missingPath = try encodePath(missing)
        let execPath = try encodePath(executable)
        let mdPath = try encodePath(markdown)

        _ = try await child.evaluateJavaScript("""
            document.body.innerHTML = `
              <a id="ok" href="fleet-delivery:\(okPath)">Open HTML</a>
              <a id="missing" href="fleet-delivery:\(missingPath)">Missing</a>
              <a id="exec" href="fleet-delivery:\(execPath)">Exec</a>
              <a id="md" href="fleet-delivery:\(mdPath)">Markdown</a>
              <a id="https" href="https://example.invalid/report">HTTPS</a>
              <a id="http" href="http://example.invalid/info">HTTP</a>
              <a id="file" href="file:///tmp/other.html">File</a>
              <a id="mailto" href="mailto:dev@example.invalid">Mailto</a>
              <iframe id="sub" srcdoc="<a id='subok' href='fleet-delivery:\(okPath)'>Sub</a>"></iframe>
            `;
            true
            """)
        try #require(try await AppTestWait.until {
            (try? await child.evaluateJavaScript("Boolean(document.getElementById('sub')?.contentDocument?.getElementById('subok'))")) as? Bool == true
        })

        // Non-linkActivated fleet-delivery must not open
        let beforeProgDelivery = spy.events.count
        _ = try await child.evaluateJavaScript("window.location.href = 'fleet-delivery:\(okPath)'; true")
        try #require(try await AppTestWait.until { spy.events.count > beforeProgDelivery })
        let progDelivery = try #require(spy.events.dropFirst(beforeProgDelivery).first)
        #expect(progDelivery.type != .linkActivated && progDelivery.policy == .cancel)
        #expect(openedFiles.isEmpty)

        // Non-linkActivated https must not open externally
        let beforeProgHttps = spy.events.count
        _ = try await child.evaluateJavaScript("window.location.href = 'https://example.invalid/auto'; true")
        try #require(try await AppTestWait.until { spy.events.count > beforeProgHttps })
        let progHttps = try #require(spy.events.dropFirst(beforeProgHttps).first)
        #expect(progHttps.type != .linkActivated && progHttps.policy == .cancel)
        #expect(openedExternal.isEmpty)

        // Subframe click on fleet-delivery must not open
        let beforeSub = spy.events.count
        _ = try await child.evaluateJavaScript("document.getElementById('sub').contentDocument.getElementById('subok').click(); true")
        try #require(try await AppTestWait.until { spy.events.count > beforeSub })
        let subEvent = try #require(spy.events.dropFirst(beforeSub).first)
        #expect(!subEvent.isMainFrame && subEvent.policy == .cancel)
        #expect(openedFiles.isEmpty)

        // Missing, executable, and non-allowlisted .md fleet-delivery must not open
        for id in ["missing", "exec", "md"] {
            let before = spy.events.count
            _ = try await child.evaluateJavaScript("document.getElementById('\(id)').click(); true")
            try #require(try await AppTestWait.until { spy.events.count > before })
            #expect(spy.events.dropFirst(before).first?.policy == .cancel)
        }
        #expect(openedFiles.isEmpty)

        // Valid main-frame user click on fleet-delivery opens once via shared bridge opener and returns cancel
        let beforeOk = spy.events.count
        _ = try await child.evaluateJavaScript("document.getElementById('ok').click(); true")
        try #require(try await AppTestWait.until { spy.events.count > beforeOk })
        let okEvent = try #require(spy.events.dropFirst(beforeOk).first)
        #expect(okEvent.type == .linkActivated && okEvent.isMainFrame && okEvent.policy == .cancel)
        #expect(openedFiles.map(\.path) == [html.resolvingSymlinksInPath().path])

        // https & http user clicks route through WebNavigation -> external opener, decision cancel
        for (id, expected) in [("https", "https://example.invalid/report"), ("http", "http://example.invalid/info")] {
            let before = spy.events.count
            _ = try await child.evaluateJavaScript("document.getElementById('\(id)').click(); true")
            try #require(try await AppTestWait.until { spy.events.count > before })
            let ev = try #require(spy.events.dropFirst(before).first)
            #expect(ev.type == .linkActivated && ev.policy == .cancel)
            #expect(openedExternal.last?.absoluteString == expected)
        }
        #expect(openedExternal.count == 2)

        // mailto: link click cancels without opening; direct file:// navigation cancels without opening
        let beforeMailto = spy.events.count
        _ = try await child.evaluateJavaScript("document.getElementById('mailto').click(); true")
        try #require(try await AppTestWait.until { spy.events.count > beforeMailto })
        let mailtoEvent = try #require(spy.events.dropFirst(beforeMailto).first)
        #expect(mailtoEvent.type == .linkActivated && mailtoEvent.policy == .cancel)

        let beforeFile = spy.events.count
        child.load(URLRequest(url: URL(string: "file:///tmp/other.html")!))
        try #require(try await AppTestWait.until { spy.events.count > beforeFile })
        #expect(spy.events.dropFirst(beforeFile).first?.policy == .cancel)
        #expect(openedFiles.count == 1)
        #expect(openedExternal.count == 2)
    }

    @Test("主窗口、极简浮窗、桌面拆出三种摆法都共用 opener 点开本地 HTML，本地 .md 不露原文（设 LINKPOPUP_SHOTS_DIR 截浮窗）")
    func allLayoutsOpenDeliveryAndHideRawLocalMarkdown() async throws {
        let process = ProcessInfo.processInfo.environment
        let shotsDir = process["LINKPOPUP_SHOTS_DIR"]
            .flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0, isDirectory: true) }
        if let shotsDir {
            NSApplication.shared.setActivationPolicy(.prohibited)
            try FileManager.default.createDirectory(at: shotsDir, withIntermediateDirectories: true)
        }

        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let html = root.appendingPathComponent("scheme-preview.html")
        try Data("<!doctype html><html><body><h1>Scheme Preview</h1></body></html>".utf8).write(to: html)
        let resolvedHTML = html.resolvingSymlinksInPath().path
        let mdPath = "/tmp/linkpopup-demo/receipt-checksum.md"

        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
        ])
        let table: [String: [String: Any]] = [
            "cap0": ["name": "主舰长", "role": "captain", "main": true, "backend": "iterm", "vendor": "claude"],
            "crew1": ["name": "方案舰员", "role": "crew", "captain": "cap0", "backend": "tmux", "vendor": "codex"],
        ]
        try JSONSerialization.data(withJSONObject: table).write(to: env.fleetTable)

        let activate = FloatingAppActivation.performActivate
        FloatingAppActivation.performActivate = {}
        defer { FloatingAppActivation.performActivate = activate }

        func renderSampleReply(in targetWeb: WKWebView, externalURL: String) async throws {
            try #require(try await AppTestWait.until {
                let text = (try? await targetWeb.evaluateJavaScript("document.getElementById('memberName')?.textContent || ''")) as? String
                return text == "方案舰员"
            })
            let args: [String: Any] = [
                "htmlPath": html.path,
                "mdPath": mdPath,
                "extURL": externalURL,
            ]
            let rendered = try await targetWeb.callAsyncJavaScript("""
                const chat = window.FleetChat || window.opener?.FleetChat;
                const el = document.getElementById('memberTranscript');
                if (!el || !chat) return false;
                el.hidden = false;
                const empty = document.getElementById('memberEmpty');
                if (empty) empty.hidden = true;
                const prefix = '图稿已备好，请点 ';
                const htmlMd = `[打开本地 HTML 查看方案示意图](${htmlPath})`;
                const suffix = `。\\n\\n参考说明见 [在线文档](${extURL})。已整理收尾记录：[查看回执及文件校验值](${mdPath})。`;
                const text = prefix + htmlMd + suffix;
                const start = Array.from(prefix).length;
                const end = start + Array.from(htmlMd).length;
                chat.renderTranscript(el, [
                  { id: 'u1', role: 'user', type: 'text', text: '把方案示意图和回执发我看看。' },
                  {
                    id: 'a1',
                    role: 'assistant',
                    type: 'text',
                    text,
                    files: [{ start, end, label: '打开本地 HTML 查看方案示意图', path: htmlPath }],
                  },
                ], 'zh');
                return true;
                """, arguments: args, in: nil, contentWorld: .page) as? Bool
            try #require(rendered == true)
            try #require(try await AppTestWait.until {
                try await targetWeb.callAsyncJavaScript("""
                    const reply = document.querySelector('#memberTranscript article.chat-assistant:last-of-type');
                    return !!reply?.querySelector('a.chat-file') &&
                        [...reply.querySelectorAll('a')].some(a => a.getAttribute('href') === extURL);
                    """, arguments: ["extURL": externalURL], in: nil, contentWorld: .page) as? Bool == true
            })
        }

        // 浮窗重排会替换对话节点。查找和点击在同一轮脚本内完成，只在尚未点到时重查。
        func clickReplyLink(in web: WKWebView, externalURL: String = "") async throws {
            try #require(try await AppTestWait.until {
                try await web.callAsyncJavaScript("""
                    const links = document.querySelectorAll('#memberTranscript a');
                    const link = [...links].find(a => url ? a.getAttribute('href') === url : a.matches('.chat-file'));
                    if (!link) return false;
                    link.click();
                    return true;
                    """, arguments: ["url": externalURL], in: nil, contentWorld: .page) as? Bool == true
            })
        }

        func verifyMarkdownRendering(in web: WKWebView) async throws {
            let check = try #require(try await web.callAsyncJavaScript("""
                const articles = [...document.querySelectorAll('#memberTranscript article.chat-assistant')];
                const reply = articles.at(-1);
                if (!reply) return null;
                const fileLink = reply.querySelector('a.chat-file');
                const extLink = [...reply.querySelectorAll('a')].find(a => a.getAttribute('href')?.startsWith('https://'));
                const mdSpan = [...reply.querySelectorAll('span[title]')].find(s => s.getAttribute('title') === mdPath);
                const links = reply.querySelectorAll('a').length;
                return {
                  fileText: fileLink?.textContent || '',
                  fileHref: fileLink?.getAttribute('href') || '',
                  extText: extLink?.textContent || '',
                  mdText: mdSpan?.textContent || '',
                  mdTitle: mdSpan?.getAttribute('title') || '',
                  links,
                  hasRawBracket: /\\[|\\]\\(/.test(reply.textContent || ''),
                };
                """, arguments: ["mdPath": mdPath], in: nil, contentWorld: .page) as? [String: Any])
            #expect(check["fileText"] as? String == "打开本地 HTML 查看方案示意图")
            #expect((check["fileHref"] as? String)?.hasPrefix("fleet-delivery:") == true)
            #expect(check["extText"] as? String == "在线文档")
            #expect(check["mdText"] as? String == "查看回执及文件校验值")
            #expect(check["mdTitle"] as? String == mdPath)
            #expect(check["links"] as? Int == 2)
            #expect(check["hasRawBracket"] as? Bool == false)
        }

        // 1. Main window (full style)
        do {
            var openedFiles: [URL] = []
            let suite = "linkpopup-main-" + UUID().uuidString
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            let screen = RailDisplay(frame: CGRect(x: 0, y: 0, width: 1200, height: 800),
                                     visible: CGRect(x: 0, y: 0, width: 1200, height: 800), id: "built-in")
            let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { [screen] },
                                      openDeliveredFile: { openedFiles.append($0); return true })
            defer { client.modules.load(reset: true); client.teardown() }
            try #require(try await AppTestWait.until { client.bridge.pageLoaded })
            client.selectChat(key: "crew1", name: "方案舰员")
            let mainWeb = try #require(client.bridge.webView)
            try #require(try await AppTestWait.until {
                (try? await mainWeb.evaluateJavaScript("Boolean(window.FleetChat && document.getElementById('memberTranscript'))")) as? Bool == true
            })
            try await renderSampleReply(in: mainWeb, externalURL: "https://example.invalid/main")
            try await verifyMarkdownRendering(in: mainWeb)

            try await clickReplyLink(in: mainWeb)
            try #require(try await AppTestWait.until { !openedFiles.isEmpty })
            #expect(openedFiles.map(\.path) == [resolvedHTML])
        }

        // 2. Floating mode (minimal style: member joined to composer) + optional screenshot
        do {
            var openedFiles: [URL] = []
            var openedExternal: [URL] = []
            let suite = "linkpopup-float-" + UUID().uuidString
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            let screens = shotsDir != nil
                ? DisplayEnvironment.screens.map(\.display)
                : [RailDisplay(frame: CGRect(x: 0, y: 0, width: 1200, height: 800),
                               visible: CGRect(x: 0, y: 0, width: 1200, height: 800), id: "built-in")]
            try #require(InterfaceStyleStore(defaults).switchStyle(to: .minimal, screens: screens))
            let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens },
                                      openDeliveredFile: { openedFiles.append($0); return true })
            let modules = client.modules
            modules.openExternalURL = { openedExternal.append($0); return true }
            let feed = FleetFeed(env: env)
            let drawer = MemberDrawer(env: env, feed: feed, preferences: DisplayPreferences(defaults))
            modules.drawer = drawer
            drawer.dockAction = { [weak client] action, fields in
                client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
            }
            defer {
                drawer.teardown()
                feed.stop()
                modules.load(reset: true)
                client.teardown()
            }
            try #require(try await AppTestWait.until { client.bridge.pageLoaded && modules.composerGroup.count == 3 })
            client.presentPreferredSurface()
            client.openMemberSurface(key: "crew1", name: "方案舰员")
            let mainWeb = try #require(client.bridge.webView)
            try #require(try await AppTestWait.until {
                (try? await mainWeb.evaluateJavaScript("FleetModules.memberJoined() && FleetModules.memberChatExpanded() && Boolean(window.FleetChat)")) as? Bool == true
            })
            let chatPanel = try #require(modules.panels["member"])
            let composerPanel = try #require(modules.panels["composer"])
            let quotaPanel = try #require(modules.panels["quota"])
            let chatWeb = try #require(chatPanel.moduleView as? WKWebView)

            try await renderSampleReply(in: chatWeb, externalURL: "https://example.invalid/floating")
            try await verifyMarkdownRendering(in: chatWeb)

            if let shotsDir {
                modules.screenEdge.reset()
                drawer.attachMembersToSide(.right)
                let visible = chatPanel.screen?.visibleFrame ?? CGRect(x: 0, y: 0, width: 1200, height: 800)
                let box = CGRect(x: visible.midX - 220, y: visible.midY - 200, width: 440, height: 112)
                modules.performAssemblyBatch {
                    composerPanel.setFrame(box, display: true)
                    chatPanel.setFrame(CGRect(x: box.minX, y: box.maxY, width: box.width, height: 340), display: true)
                    quotaPanel.setFrame(CGRect(x: box.minX, y: box.minY - 28, width: box.width, height: 28), display: true)
                }
                drawer.placeDock()
                for window in [chatPanel, composerPanel, quotaPanel, drawer] { window.displayIfNeeded() }
                CATransaction.flush()
                let out = shotsDir.appendingPathComponent("floating-chat-links.png")
                PreviewCapture.captureOwnWindowsComposite([chatPanel, composerPanel, quotaPanel, drawer], to: out)
                #expect(FileManager.default.fileExists(atPath: out.path))
            }

            try await clickReplyLink(in: chatWeb)
            try #require(try await AppTestWait.until { !openedFiles.isEmpty })
            #expect(openedFiles.map(\.path) == [resolvedHTML])

            try await clickReplyLink(in: chatWeb, externalURL: "https://example.invalid/floating")
            try #require(try await AppTestWait.until { !openedExternal.isEmpty })
            #expect(openedExternal.map(\.absoluteString) == ["https://example.invalid/floating"])

            // Adopted popup DOM stays intact (neither click navigated away from about:blank)
            #expect((try? await chatWeb.evaluateJavaScript("Boolean(document.querySelector('#memberTranscript a.chat-file'))")) as? Bool == true)
        }

        // 3. Desktop detached mode (standalone member panel outside composer group)
        do {
            var openedFiles: [URL] = []
            var openedExternal: [URL] = []
            let suite = "linkpopup-desktop-" + UUID().uuidString
            let defaults = try #require(UserDefaults(suiteName: suite))
            defer { defaults.removePersistentDomain(forName: suite) }
            let screen = RailDisplay(frame: CGRect(x: 0, y: 0, width: 1200, height: 800),
                                     visible: CGRect(x: 0, y: 0, width: 1200, height: 800), id: "built-in")
            let saved: [String: ModulePlacement] = [
                "member": ModulePlacement(CGRect(x: 160, y: 180, width: 440, height: 360), desktop: true, group: nil),
            ]
            let topo = ScreenTopology.key(for: [screen])
            defaults.set([topo: try JSONEncoder().encode(saved)], forKey: "fleet.modules.byTopology")

            let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { [screen] },
                                      openDeliveredFile: { openedFiles.append($0); return true })
            let modules = client.modules
            modules.openExternalURL = { openedExternal.append($0); return true }
            defer { modules.load(reset: true); client.teardown() }

            try #require(try await AppTestWait.until { client.bridge.pageLoaded && modules.panels["member"] != nil })
            client.selectChat(key: "crew1", name: "方案舰员")
            let mainWeb = try #require(client.bridge.webView)
            let detachedChat = try #require(modules.panels["member"]?.moduleView as? WKWebView)
            try #require(try await AppTestWait.until {
                let hasTranscript = (try? await detachedChat.evaluateJavaScript("Boolean(document.getElementById('memberTranscript'))")) as? Bool == true
                let hasChat = (try? await mainWeb.evaluateJavaScript("Boolean(window.FleetChat)")) as? Bool == true
                return hasTranscript && hasChat
            })

            try await renderSampleReply(in: detachedChat, externalURL: "https://example.invalid/detached")
            try await verifyMarkdownRendering(in: detachedChat)

            try await clickReplyLink(in: detachedChat)
            try #require(try await AppTestWait.until { !openedFiles.isEmpty })
            #expect(openedFiles.map(\.path) == [resolvedHTML])

            try await clickReplyLink(in: detachedChat, externalURL: "https://example.invalid/detached")
            try #require(try await AppTestWait.until { !openedExternal.isEmpty })
            #expect(openedExternal.map(\.absoluteString) == ["https://example.invalid/detached"])
        }
    }
}
