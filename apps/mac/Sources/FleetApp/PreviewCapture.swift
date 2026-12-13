import WebKit
import AppKit
import CoreGraphics
import Foundation
import FleetCore

/// 隔离演示实例专用截图采集（仅当同时指定了独立 `FLEET_PREFERENCES_SUITE` 与 `FLEET_PREVIEW_SHOTS_DIR` 时生效）：
/// 不抢前台焦点、不动真鼠标、只用 `/usr/sbin/screencapture -l <窗口号>` 截取本进程自己的窗口，截完即调 `shutdown()` 退出。
@MainActor
enum PreviewCapture {
    static var outputDirectory: URL? {
        guard DisplayEnvironment.suite != nil,
              let home = ProcessInfo.processInfo.environment["FLEET_HOME"], !home.isEmpty else { return nil }
        let raw = (ProcessInfo.processInfo.environment["FLEET_PREVIEW_SHOTS_DIR"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return nil }
        return URL(fileURLWithPath: raw, isDirectory: true)
    }

    static var requested: Bool { outputDirectory != nil }

    static var sendConfirmDemo: Bool {
        let env = ProcessInfo.processInfo.environment
        return requested && env["FLEET_PREVIEW_SEND_CONFIRM"] == "1" &&
            env["FLEET_PREFERENCES_SUITE"] == "send-confirm-demo" &&
            env["FLEET_TEST_ISOLATED"] == "1"
    }

    private static var started = false

    static func startIfRequested(session: FleetSession) {
        guard !started, let dir = outputDirectory else { return }
        started = true
        Task { @MainActor in
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try? await Task.sleep(for: .milliseconds(700))
            await captureAll(session: session, directory: dir)
            session.shutdown()
            exit(0)
        }
    }

    static func captureWindow(_ wid: Int, to url: URL, noShadow: Bool = false) {
        guard wid > 0 else { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        proc.arguments = (noShadow ? ["-x", "-a", "-o", "-l", String(wid), url.path] : ["-x", "-a", "-l", String(wid), url.path])
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        proc.waitUntilExit()
    }

    /// 逐个用 `screencapture -x -o -l <wid>` 截取本进程自己的窗口，再按各自的窗口坐标拼到一张画布上（不含任何其他窗口或桌面像素）。
    static func captureOwnWindowsComposite(_ windows: [NSWindow], to url: URL, transparent: Bool = false, viewport: CGRect? = nil) {
        let visible = windows.filter { $0.isVisible && $0.windowNumber > 0 && $0.frame.width > 1 && $0.frame.height > 1 }
        guard !visible.isEmpty else { return }
        if visible.count == 1 && viewport == nil {
            captureWindow(visible[0].windowNumber, to: url)
            return
        }
        var union = visible[0].frame
        for win in visible.dropFirst() {
            union = union.union(win.frame)
        }
        let pad: CGFloat = 16
        union = viewport ?? union.insetBy(dx: -pad, dy: -pad)
        let scale: CGFloat = NSScreen.main?.backingScaleFactor ?? 2
        let pxW = max(1, Int((union.width * scale).rounded()))
        let pxH = max(1, Int((union.height * scale).rounded()))

        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: pxW,
            pixelsHigh: pxH,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ) else { return }
        rep.size = union.size

        let tempDir = FileManager.default.temporaryDirectory.appendingPathComponent("starfix-cap-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        NSGraphicsContext.saveGraphicsState()
        if let ctx = NSGraphicsContext(bitmapImageRep: rep) {
            NSGraphicsContext.current = ctx
            (transparent ? NSColor.clear : NSColor(srgbRed: 0.09, green: 0.10, blue: 0.13, alpha: 1.0)).setFill()
            NSBezierPath(rect: NSRect(origin: .zero, size: union.size)).fill()

            for (idx, win) in visible.enumerated() {
                let part = tempDir.appendingPathComponent("w-\(idx).png")
                captureWindow(win.windowNumber, to: part, noShadow: true)
                if let img = NSImage(contentsOf: part) {
                    let target = NSRect(
                        x: win.frame.minX - union.minX,
                        y: win.frame.minY - union.minY,
                        width: win.frame.width,
                        height: win.frame.height
                    )
                    img.draw(in: target, from: .zero, operation: .sourceOver, fraction: 1.0)
                }
            }
        }
        NSGraphicsContext.restoreGraphicsState()

        if let data = rep.representation(using: .png, properties: [:]) {
            try? data.write(to: url, options: .atomic)
        }
    }

    private static func rectDict(_ r: CGRect) -> [String: Double] {
        ["x": r.origin.x, "y": r.origin.y, "width": r.size.width, "height": r.size.height]
    }

    private static func captureModules(session: FleetSession, client: ClientWindow, directory: URL) async {
        guard let web = client.bridge.webView else { return }
        var steps: [[String: Any]] = []
        func js(_ script: String) async -> Any {
            do { return try await web.evaluateJavaScript(script) ?? NSNull() }
            catch { return String(describing: error) }
        }
        func drag(_ id: String, x: String, y: String, resize: Bool = false) async {
            let value = await js("""
                (() => {
                  const h=document.querySelector('[data-module="\(id)"]'), r=h.getBoundingClientRect();
                  if (h.hidden || !r.width) return 'unavailable';
                  const node=\(resize ? "h.lastChild" : "h"), x=r.x+6, y=r.y+6;
                  function send(n,t,px,py){n.dispatchEvent(new PointerEvent(t,{bubbles:true,pointerId:1,button:0,clientX:px,clientY:py}));}
                  send(node,'pointerdown',x,y); send(window,'pointermove',\(x),\(y)); send(window,'pointerup',\(x),\(y));
                  return 'released';
                })()
                """)
            try? await Task.sleep(for: .milliseconds(350))
            steps.append(["module": id, "drag": value])
        }
        func shot(_ file: String, _ windows: [NSWindow]) {
            captureOwnWindowsComposite(windows, to: directory.appendingPathComponent(file + ".png"), transparent: true)
        }
        session.resetAllPositions()
        if let screen = NSScreen.screens.first {
            client.applyTargetFrame(CGRect(x: screen.visibleFrame.minX+90, y: screen.visibleFrame.minY+74,
                                            width: min(1060,screen.visibleFrame.width-160),height: 660))
        }
        client.bridge.invoke("FleetClient", "openMember", ["key":"crew-a", "name":"演示舰员"])
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        try? await Task.sleep(for: .milliseconds(700))
        shot("01-outlines", [client])
        if let banner=session.previewBanner {shot("09-move-banner",[banner])}
        steps.append(["visible": await js("[...document.querySelectorAll('.module-outline:not([hidden])')].map(e=>e.dataset.module)")])
        await drag("quota",x:"15",y:"100")
        shot("02-quota-left", [client])
        await drag("captain",x:"innerWidth-r.width+4",y:"9")
        await drag("tree",x:"innerWidth-r.width+4",y:"90")
        shot("03-captain-upper-right", [client])
        // Deliver AppKit mouse events only to this preview window. WebKit performs
        // its usual hit test and pointer capture, including the release outside.
        if let start = await js("(()=>{const r=document.querySelector('[data-module=composer]').getBoundingClientRect();return [r.x+24,r.y+9]})()") as? [Double], start.count == 2 {
            _ = await js("window.previewPointers=[];for(const t of ['pointerdown','pointerup']) window.addEventListener(t,e=>previewPointers.push([t,e.isTrusted,e.clientX,e.target.closest('[data-module]')?.dataset.module || '']),true);true")
            let y = web.isFlipped ? start[1] : web.bounds.height-start[1]
            let from = web.convert(CGPoint(x:start[0],y:y),to:nil)
            let target = CGPoint(x:client.frame.width+70,y:client.frame.height/2)
            for i in 0...17 {
                let type: NSEvent.EventType = i == 0 ? .leftMouseDown : i == 17 ? .leftMouseUp : .leftMouseDragged
                let t = min(1,CGFloat(i)/16)
                let point = CGPoint(x:from.x+(target.x-from.x)*t,y:from.y+(target.y-from.y)*t)
                if let event = NSEvent.mouseEvent(with:type,location:point,modifierFlags:[],
                                                  timestamp:ProcessInfo.processInfo.systemUptime,windowNumber:client.windowNumber,
                                                  context:nil,eventNumber:i+1,clickCount:1,pressure:i==17 ? 0 : 1) {
                    client.sendEvent(event)
                }
                try? await Task.sleep(for:.milliseconds(30))
                if i==16 {
                    let floating=client.modules.panels["composer"]
                    steps.append(["detachedBeforeRelease":floating != nil])
                    if let floating { shot("11-crossed-window-edge",[client,client.modules.shadow(of:"composer"),floating].compactMap{$0}) }
                }
            }
            try? await Task.sleep(for:.milliseconds(350))
            steps.append(["appKitPointerDetached":client.modules.panels["composer"] != nil,
                          "webKitEvents":await js("window.previewPointers")])
        }
        if client.modules.panels["composer"] == nil { await drag("composer",x:"innerWidth+80",y:"innerHeight*0.5") }
        await drag("quota",x:"innerWidth+100",y:"innerHeight*0.3")
        let modules = client.modules
        steps.append(["panels": modules.panels.keys.sorted(),
                      "jsPanels": await js("FleetModules.hasPanels()")])
        if let composer = modules.panels["composer"], let quota = modules.panels["quota"] {
            // Feed the same drag callbacks as the panel's title grip, using AppKit screen points.
            let origin = quota.frame.origin
            quota.startDrag?(false)
            quota.drag?(CGPoint(x: composer.frame.minX-origin.x, y: composer.frame.maxY-origin.y+3))
            quota.endDrag?(CGPoint(x: composer.frame.maxX-2,y:composer.frame.maxY+4),false)
            try? await Task.sleep(for:.milliseconds(260))
            if let joint=modules.joint(between:"composer","quota") {
                shot("07-group-edit", [modules.shadow(of:"composer"),composer,quota,joint].compactMap{$0})
                let pressed=(joint.contentView as? NSButton)?.accessibilityPerformPress() ?? false
                steps.append(["seamButtonSplit":pressed && modules.placements["composer"]?.group == nil])
                try? await Task.sleep(for:.milliseconds(200))
                let delta=CGPoint(x:composer.frame.minX-quota.frame.minX,y:composer.frame.maxY+8-quota.frame.minY)
                quota.startDrag?(false);quota.drag?(delta)
                quota.endDrag?(CGPoint(x:quota.frame.maxX-1,y:quota.frame.maxY),false)
            }
            try? await Task.sleep(for:.milliseconds(260))
            let before = composer.frame
            quota.startDrag?(false)
            quota.drag?(CGPoint(x: 14,y: -24))
            quota.endDrag?(CGPoint(x: quota.frame.maxX-1,y:quota.frame.maxY-1),false)
            try? await Task.sleep(for:.milliseconds(260))
            steps.append(["grouped": modules.placements["composer"]?.group != nil &&
                          modules.placements["composer"]?.group == modules.placements["quota"]?.group,
                          "groupMoved": before.origin != composer.frame.origin])
            session.exitMoveMode()
            NSApp.activate()
            client.makeKeyAndOrderFront(nil)
            for _ in 0..<40 {
                if !client.isMiniaturized && client.isKeyWindow {break}
                try? await Task.sleep(for:.milliseconds(50))
            }
            try? await Task.sleep(for:.milliseconds(500))
            if !client.styleMask.contains(.fullScreen) {client.toggleFullScreen(nil)}
            for _ in 0..<70 {
                if client.styleMask.contains(.fullScreen){break}
                try? await Task.sleep(for:.milliseconds(50))
            }
            try? await Task.sleep(for:.milliseconds(700))
            steps.append(["clientFullScreen":client.styleMask.contains(.fullScreen),"clientMini":client.isMiniaturized,"clientKey":client.isKeyWindow,"clientVisible":client.isVisible,"styleMask":client.styleMask.rawValue,"collectionBehavior":client.collectionBehavior.rawValue,
                          "composerOnActiveSpace":composer.isOnActiveSpace && composer.isVisible,
                          "quotaOnActiveSpace":quota.isOnActiveSpace && quota.isVisible])
            if client.styleMask.contains(.fullScreen) {
                client.toggleFullScreen(nil)
                for _ in 0..<70 {
                    if !client.styleMask.contains(.fullScreen){break}
                    try? await Task.sleep(for:.milliseconds(50))
                }
                try? await Task.sleep(for:.milliseconds(700))
            }
            client.miniaturize(nil)
            try? await Task.sleep(for: .milliseconds(600))
            composer.makeKeyAndOrderFront(nil)
            if let moduleWeb = composer.moduleView as? WKWebView {
                _ = try? await moduleWeb.evaluateJavaScript("document.querySelector('textarea')?.focus()")
            }
            try? await Task.sleep(for: .milliseconds(200))
            steps.append(["opaque":composer.isOpaque, "shadow":composer.hasShadow,
                          "componentFillsPanel":composer.moduleView.frame == composer.contentView?.bounds])
            steps.append(["shadowPaddingPassesClicks":modules.shadow(of:"composer")?.ignoresMouseEvents == true,
                          "roundedCornerPassesClicks":!composer.containsComponent(CGPoint(x:1,y:1)),
                          "centerAcceptsClick":composer.containsComponent(CGPoint(x:composer.frame.width/2,y:composer.frame.height/2))])
            shot("04-minimized-composer", [composer])
            if let view=composer.moduleView as? WKWebView {
                composer.makeFirstResponder(view)
                _=try? await view.evaluateJavaScript("document.querySelector('textarea').focus()")
                for type in [NSEvent.EventType.keyDown,.keyUp] {
                    if let key=NSEvent.keyEvent(with:type,location:.zero,modifierFlags:[],timestamp:ProcessInfo.processInfo.systemUptime,windowNumber:composer.windowNumber,context:nil,characters:"k",charactersIgnoringModifiers:"k",isARepeat:false,keyCode:40){composer.sendEvent(key)}
                }
                try? await Task.sleep(for:.milliseconds(150))
                let typed=(try? await view.evaluateJavaScript("document.querySelector('textarea').value.endsWith('k')")) as? Bool == true
                steps.append(["nativeKeyIntoComposer":typed && client.isMiniaturized])
                _=try? await view.evaluateJavaScript("const t=document.querySelector('textarea');t.value='';t.dispatchEvent(new Event('input',{bubbles:true}));true")
            }
            shot("05-desktop-group", [modules.shadow(of:"composer"),composer,quota].compactMap{$0})
            steps.append(["groupGap": quota.frame.minY-composer.frame.maxY, "sharedGroupHost":composer.parent != nil && composer.parent === quota.parent])
            _ = await js("FleetModules.toggleUsage(FleetModules.find('quotaModule'))")
            try? await Task.sleep(for:.milliseconds(350))
            steps.append(["detachedDetail":modules.detail?.isVisible == true && client.isMiniaturized])
            _ = await js("FleetModules.dismissUsage()")
            steps.append(["miniaturized": client.isMiniaturized, "composerVisible": composer.isVisible,
                          "quotaVisible": quota.isVisible,
                          "recipient": await js("FleetModules.find('memberInput').placeholder")])
            client.deminiaturize(nil)
            try? await Task.sleep(for:.milliseconds(500))
            session.toggleMoveMode()
            let previous = composer.frame
            quota.startDrag?(true)
            quota.drag?(CGPoint(x:0,y:55))
            quota.endDrag?(CGPoint(x:quota.frame.maxX-1,y:quota.frame.maxY-2),false)
            steps.append(["peeled":modules.placements["quota"]?.group == nil && composer.frame == previous])
            client.openTerminalTab(key:"crew-a")
            for _ in 0..<50 {
                if await js("!document.querySelector('[data-module=terminal]').hidden && document.querySelector('[data-module=terminal]').offsetWidth>0") as? Bool == true {break}
                try? await Task.sleep(for:.milliseconds(60))
            }
            steps.append(["terminalEditState": await js("(()=>{const h=document.querySelector('[data-module=terminal]'),p=document.getElementById('terminalProxy');return [document.body.classList.contains('editing-modules'),document.hidden,h.hidden,p.hidden,h.offsetWidth,p.offsetWidth]})()")])
            await drag("terminal",x:"innerWidth+56",y:"115")
            if let terminal = modules.panels["terminal"] {
                steps.append(["nativeTerminalDetached":true])
                terminal.startDrag?(true)
                terminal.endDrag?(CGPoint(x:client.frame.midX,y:client.frame.midY),false)
                try? await Task.sleep(for:.milliseconds(250))
                steps.append(["nativeTerminalReturned":modules.panels["terminal"] == nil &&
                              modules.placements["terminal"]?.desktop == false])
            }
            client.closePreview()
        }
        for id in ["title","status","tokens","move","language","team","captain","import","remote","member","tree"] {
            await drag(id,x:"innerWidth+64",y:"92")
        }
        steps.append(["emptyContainer":await js("document.getElementById('moduleEmpty')?.classList.contains('whole')"),
                      "desktopCount":modules.panels.count])
        session.exitMoveMode()
        try? await Task.sleep(for:.milliseconds(220))
        steps.append(["emptyHasNoHandles":await js("document.querySelector('.module-tools').hidden && document.getElementById('moduleEmpty').classList.contains('whole')")])
        shot("08-empty-container",[client])
        client.miniaturize(nil)
        try? await Task.sleep(for:.milliseconds(450))
        steps.append(["miniBeforeCaptain":client.isMiniaturized])
        _=await js("FleetModules.find('newCaptainBtn').click();true")
        try? await Task.sleep(for:.milliseconds(400))
        if let dialog=modules.detail,let popup=dialog.moduleView as? WKWebView {
            let shown=(try? await popup.evaluateJavaScript("Boolean(document.querySelector('dialog[open] #newCaptainDirect')?.offsetWidth)")) as? Bool == true
            steps.append(["captainFormBesideButton":shown && dialog.isVisible && client.isMiniaturized, "captainFormHasControls":shown,"captainPanelVisible":dialog.isVisible,"miniAfterCaptain":client.isMiniaturized])
            shot("10-desktop-captain-form",[dialog])
            _=try? await popup.evaluateJavaScript("document.querySelector('#newCaptainClose')?.click();true")
        }
        client.deminiaturize(nil)
        session.toggleMoveMode()
        try? await Task.sleep(for:.milliseconds(200))
        session.resetAllPositions()
        try? await Task.sleep(for:.milliseconds(250))
        if let banner=session.previewBanner,let row=banner.contentView?.subviews.compactMap({$0 as? NSStackView}).first,
           let undo=row.arrangedSubviews.compactMap({$0 as? NSButton}).first(where:{$0.title.contains("撤销") || $0.title.contains("Undo")}) {
            undo.performClick(nil)
            try? await Task.sleep(for:.milliseconds(450))
            steps.append(["undoRestoresDesktop":modules.panels.count>2])
            session.resetAllPositions()
        }
        session.exitMoveMode()
        try? await Task.sleep(for: .milliseconds(500))
        shot("06-reset", [client])
        steps.append(["panelsAfterReset": modules.panels.count, "dataAfterReset": modules.placements.count,
                      "sourceRestored": await js("!!document.querySelector('#memberPane #memberInput')")])
        let manifest: [String:Any] = ["pid": ProcessInfo.processInfo.processIdentifier,"steps":steps]
        if let data = try? JSONSerialization.data(withJSONObject: manifest, options:[.prettyPrinted,.sortedKeys]) {
            try? data.write(to: directory.appendingPathComponent("modules.json"),options:.atomic)
        }
    }

    private static func captureMemberTree(session: FleetSession, client: ClientWindow, drawer: MemberDrawer, directory: URL) async {
        guard let web = client.bridge.webView else { return }
        func pause() async { try? await Task.sleep(for: .milliseconds(250)) }
        func shot(_ name: String, _ window: NSWindow?) {
            guard let window, window.isVisible, window.alphaValue > 0 else { return }
            captureWindow(window.windowNumber, to: directory.appendingPathComponent(name + ".png"))
        }

        session.applyDisplayChoice(.interfaceStyle(.full))
        client.orderFrontRegardless()
        // Wait for WebKit to finish expanding both ancestors before capturing the window.
        var expandedSamples = 0
        for _ in 0..<32 {
            await pause()
            let expanded = try? await web.evaluateJavaScript("""
                (() => {
                  const deputy = document.querySelector('#membersCol .cap-cell .cap-cell > .lead');
                  if (!deputy) return false;
                  const cell = deputy.parentElement;
                  const parent = cell.parentElement.closest('.cap-cell');
                  if (!parent.classList.contains('open')) { parent.querySelector('.lead').click(); return false; }
                  if (!cell.classList.contains('open')) { deputy.click(); return false; }
                  const box = cell.querySelector(':scope > .cap-crew');
                  const row = box.querySelector('.mrow');
                  return !!row && row.getBoundingClientRect().bottom <= box.getBoundingClientRect().bottom;
                })()
                """) as? Bool
            expandedSamples = expanded == true ? expandedSamples + 1 : 0
            if expandedSamples == 3 { break }
        }
        guard expandedSamples == 3 else { return }
        shot("native-tree", client)
        shot("hierarchy-main-sidebar", client)
        for side in [DrawerSide.left, .right] {
            session.applyDisplayChoice(.side(side))
            drawer.show()
            guard drawer.contentView is RailCanvas else { continue }
            let x = side == .left ? drawer.frame.minX + 2 : drawer.frame.maxX - 2
            drawer.engine.fakeMouse = CGPoint(x: x, y: drawer.frame.maxY - 2)
            drawer.engine.openImmediately()
            for _ in 0..<12 {
                await pause()
                if drawer.engine.rows.allSatisfy({ $0.reveal > 0.98 }) { break }
            }
            shot(side == .left ? "hierarchy-drawer" : "hierarchy-drawer-right", drawer)
        }
        drawer.engine.fakeMouse = nil
        drawer.engine.close()
        session.applyDisplayChoice(.interfaceStyle(.minimal))
        for _ in 0..<32 {
            if client.modules.panels["composer"] != nil && client.modules.panels["status"] != nil { break }
            await pause()
        }
        guard let composer = client.modules.panels["composer"] else { return }
        session.exitMoveMode()
        client.orderOut(nil)
        client.modules.composerOrb.expand(focus: false, animated: false)
        drawer.setDockSide(.left)
        drawer.receiveDock(["mode": "members", "membersVisible": true])
        await pause()
        shot("native-floating-chat", client.modules.panels["member"])
        shot("native-edge-roster", drawer)
        shot("hierarchy-docked-bar", drawer)
        shot("native-status", client.modules.panels["status"])
        if !client.isVisible { shot("native-main-hidden", composer) }
        drawer.setDockSide(.top)
        composer.setContentSize(NSSize(width: 850, height: composer.frame.height))
        drawer.placeDock()
        await pause()
        shot("hierarchy-docked-horizontal", drawer)
        client.modules.composerOrb.collapse(animated: false)
        await pause()
        shot("native-orb", client.modules.composerOrb.panel)
    }

    /// 只在演示偏好域、临时舰队目录和预览开关同时满足时，把四档字画进主窗口再截自己的窗口。
    private static func captureSendConfirm(client: ClientWindow, directory: URL) async {
        let env = ProcessInfo.processInfo.environment
        guard sendConfirmDemo,
              let home = env["FLEET_HOME"], !home.isEmpty,
              let web = client.bridge.webView else { return }
        let root = URL(fileURLWithPath: home).resolvingSymlinksInPath()
        let temporary = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().path
        guard root.path.hasPrefix(temporary + "/") || root.path.hasPrefix("/tmp/") || root.path.hasPrefix("/private/tmp/"),
              FileManager.default.fileExists(atPath: root.appendingPathComponent("send-confirm-fixture").path) else { return }
        if let screen = NSScreen.screens.first {
            let vis = screen.visibleFrame
            let width = min(880, vis.width - 80)
            let height = min(640, vis.height - 80)
            client.applyTargetFrame(CGRect(x: vis.maxX - width - 24, y: vis.minY + 36, width: width, height: height))
        }
        client.orderFront(nil)
        func js(_ script: String) async -> Any {
            do { return try await web.evaluateJavaScript(script) ?? NSNull() }
            catch { return String(describing: error) }
        }
        var ready = false
        for _ in 0..<40 {
            if await js("Boolean(window.Fleet && window.BoardRequest && document.querySelector('#first[hidden]') && document.querySelector('.mrow[data-key=\"crew-a\"]'))") as? Bool == true {
                ready = true
                break
            }
            try? await Task.sleep(for: .milliseconds(500))
        }
        var evidence: [String: Any] = ["ready": ready]
        guard ready else {
            evidence["skipped"] = "roster"
            writeEvidence(evidence, directory)
            return
        }
        evidence["install"] = await js(sendConfirmInstall)
        client.bridge.invoke("FleetClient", "openMember", ["key": "crew-a", "name": "舰员甲"])
        let roomTags = "document.querySelectorAll('#ownerRoomPane:not([hidden]) .delivery-tag')"
        _ = await js("window.Fleet.applyLang('zh')")
        evidence["room"] = await waitTags(js, roomTags, 4)
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("room-zh.png"))
        _ = await js("window.Fleet.applyLang('en')")
        evidence["roomEn"] = await waitTags(js, roomTags, 4)
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("room-en.png"))
        _ = await js("document.querySelector('.owner-room-tabs')?.children[0]?.click()")
        try? await Task.sleep(for: .milliseconds(400))
        evidence["memberEn"] = await js(sendConfirmMember)
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("member-en.png"))
        _ = await js("window.Fleet.applyLang('zh')")
        evidence["memberZh"] = await js(sendConfirmMember)
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("member-zh.png"))
        _ = await js("window.__sendConfirmScreen = true")
        _ = await js("document.querySelector('.owner-room-tabs')?.children[1]?.click()")
        evidence["screenZh"] = await waitMatch(js, roomTags, "已送达（读屏）")
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("room-screen-zh.png"))
        writeEvidence(evidence, directory)
    }

    private static func waitTags(_ js: (String) async -> Any, _ query: String, _ count: Int) async -> Any {
        var last: Any = []
        for _ in 0..<16 {
            last = await js("Array.from(\(query)).map(node => node.textContent)")
            if let rows = last as? [String], rows.count >= count, rows.allSatisfy({ !$0.isEmpty }) { return rows }
            try? await Task.sleep(for: .milliseconds(500))
        }
        return last
    }

    private static func waitMatch(_ js: (String) async -> Any, _ query: String, _ needle: String) async -> Any {
        var last: Any = []
        for _ in 0..<24 {
            last = await js("Array.from(\(query)).map(node => node.textContent)")
            if let rows = last as? [String], rows.contains(where: { $0.contains(needle) }) { return rows }
            try? await Task.sleep(for: .milliseconds(500))
        }
        return last
    }

    private static func writeEvidence(_ evidence: [String: Any], _ directory: URL) {
        if let data = try? JSONSerialization.data(withJSONObject: evidence, options: [.prettyPrinted]) {
            try? data.write(to: directory.appendingPathComponent("send-confirm-preview.json"), options: .atomic)
        }
    }

    private static let sendConfirmInstall = #"""
    (() => {
      const key = 'crew-a';
      const stages = [
        {id:'q1', text:'第一句', stage:'queued', evidence:'transcript', queue:'deferred', state:'queued'},
        {id:'w1', text:'第二句', stage:'written', evidence:'transcript', queue:'', state:'delivered'},
        {id:'d1', text:'第三句', stage:'delivered', evidence:'desktop', queue:'', state:'delivered'},
        {id:'u1', text:'第四句', stage:'unconfirmed', evidence:'transcript', queue:'', state:'unconfirmed'},
      ];
      window.__sendConfirmStages = stages;
      window.__sendConfirmScreen = false;
      const page = {
        enabled:true, member_key:key, member_name:'舰员甲', rev:4, reset:false,
        waiting_since:null, reply_template:'reply {re}', rows:[],
      };
      function rebuild() {
        page.rows = stages.map((item, index) => ({
          id:item.id, rev:index + 1, at:null, from:'owner', text:item.text, files:[],
          delivery:{
            id:item.id, state:item.state, stage:item.stage,
            evidence: window.__sendConfirmScreen && item.stage === 'delivered' ? 'screen' : item.evidence,
            ...(item.queue ? {queue:item.queue} : {}),
          },
        }));
      }
      rebuild();
      window.__sendConfirmRebuild = rebuild;
      const orig = window.BoardRequest && window.BoardRequest.fetch;
      if (!orig) return 'no-fetch';
      window.BoardRequest.fetch = (url, opts) => {
        if (String(url).includes('owner-room/log')) {
          rebuild();
          return Promise.resolve(new Response(JSON.stringify(page), {status:200, headers:{'Content-Type':'application/json'}}));
        }
        return orig(url, opts);
      };
      return 'installed';
    })()
    """#

    private static let sendConfirmMember = #"""
    (() => {
      const el = document.getElementById('memberTranscript');
      const chat = window.FleetChat;
      const stages = window.__sendConfirmStages || [];
      if (!el || !chat || !stages.length) return 'missing';
      const lang = window.Fleet.state.lang;
      // The fixture has no transcript file. Show the surface while painting its sample receipts.
      el.hidden = false;
      const empty = document.getElementById('memberEmpty');
      if (empty) empty.hidden = true;
      chat.disposeTranscript(el);
      chat.configureTranscript(el, {dialogueOnly:true, retainDetails:false, limit:40}, lang);
      const items = stages.map(item => ({
        deliveryId:item.id, recipientKey:'crew-a', text:item.text, originalText:item.text,
        deliveryStatus:item.state, deliveryStage:item.stage,
        deliveryEvidence:item.evidence,
        ...(item.queue ? {deliveryQueue:item.queue} : {}),
      }));
      chat.syncPending(el, [], lang, items.map(item => ({...item, deliveryStatus:'queued'})), () => {}, 'crew-a');
      chat.syncPending(el, [], lang, items, (tag, item, language) => {
        const note = window.MemberChat.stageNote(item.deliveryStage, item.deliveryEvidence, item.deliveryQueue);
        tag.textContent = window.Fleet.tr(note || window.MemberChat.deliveryNote(item.deliveryStatus, true), language);
      }, 'crew-a');
      return Array.from(el.querySelectorAll('.delivery-tag')).map(node => node.textContent);
    })()
    """#

    private static func captureAll(session: FleetSession, directory: URL) async {
        guard let client = session.previewClient,
              let drawer = session.previewDrawer else { return }
        if sendConfirmDemo {
            await captureSendConfirm(client: client, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_MEMBER_OPERATIONS"] == "1" {
            await captureMemberOperations(session: session, client: client, drawer: drawer, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_MEMBER_TREE"] == "1" {
            await captureMemberTree(session: session, client: client, drawer: drawer, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_PLANE"] == "1" {
            await capturePlanes(client: client, drawer: drawer, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_DOCKRAIL"] == "1" {
            await captureDockRail(session: session, client: client, drawer: drawer, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_PROVIDER_ICONS"] == "1" {
            await captureProviderIcons(session: session, client: client, drawer: drawer, directory: directory)
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_REMOTE_FORM"] == "1" {
            // Capture the real modal opened by the sidebar action. A modal run loop
            // needs its own timer mode while AppKit is waiting for the user's choice.
            let ready = directory.appendingPathComponent("remote-host-dialog.json")
            let image = directory.appendingPathComponent("remote-host-dialog.png")
            let deadline = Date().addingTimeInterval(45)
            NSApp.activate()
            var capturing = false
            let timer = Timer(timeInterval: 0.55, repeats: true) { _ in
                MainActor.assumeIsolated {
                    if Date() > deadline { NSApp.abortModal(); return }
                    guard !capturing, let modal = NSApp.modalWindow, modal.isVisible,
                          let root = modal.contentView else { return }
                    @MainActor func fields(in view: NSView) -> [NSTextField] {
                        ([view as? NSTextField].compactMap { $0 }) + view.subviews.flatMap { fields(in: $0) }
                    }
                    let inputs = fields(in: root).filter { $0.isEditable }
                    guard inputs.count == 3, inputs.allSatisfy({ $0.frame.width >= 260 }) else { return }
                    // AppKit can put the visible alert in a separate presentation window.
                    // Match the visible window of this process enclosing the logical alert at the same center.
                    let rows = CGWindowListCopyWindowInfo(.optionAll, kCGNullWindowID) as? [[String: Any]] ?? []
                    let owned = rows.filter { ($0[kCGWindowOwnerPID as String] as? Int32) == getpid() }
                    func bounds(_ row: [String: Any]) -> CGRect? {
                        guard let dict = row[kCGWindowBounds as String] as? NSDictionary else { return nil }
                        return CGRect(dictionaryRepresentation: dict)
                    }
                    guard let logical = owned.first(where: { $0[kCGWindowNumber as String] as? Int == modal.windowNumber }),
                          let target = bounds(logical) else { return }
                    let visible = owned.first { row in
                        guard row[kCGWindowIsOnscreen as String] as? Bool == true,
                              let rect = bounds(row), rect.contains(target) else { return false }
                        return abs(rect.midX-target.midX) < 2 && abs(rect.midY-target.midY) < 2
                    }
                    guard let number = visible?[kCGWindowNumber as String] as? Int else { return }
                    capturing = true
                    captureWindow(number, to: image, noShadow: true)
                    let data: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier,
                        "modalWindow": modal.windowNumber, "visibleWindow": number,
                        "widths": inputs.map { $0.frame.width }, "labels": inputs.map { $0.accessibilityLabel() ?? "" }]
                    try? JSONSerialization.data(withJSONObject: data, options: .prettyPrinted).write(to: ready, options: .atomic)
                    NSApp.abortModal()
                }
            }
            RunLoop.main.add(timer, forMode: .modalPanel)
            defer { timer.invalidate() }
            if let web = client.bridge.webView {
                _ = try? await web.evaluateJavaScript("document.querySelector('#remoteHosts > button')?.click()")
            }
            while Date() < deadline && !FileManager.default.fileExists(atPath: ready.path) {
                try? await Task.sleep(for: .milliseconds(100))
            }
            return
        }
        if ProcessInfo.processInfo.environment["FLEET_PREVIEW_MODULES"] == "1" {
            await captureModules(session: session, client: client, directory: directory)
            return
        }
        let island = session.previewIsland
        var manifest: [String: Any] = [
            "pid": ProcessInfo.processInfo.processIdentifier,
            "suite": DisplayEnvironment.suite ?? "",
            "screens": DisplayEnvironment.screens.map { ["name": $0.name, "frame": rectDict($0.display.frame), "visible": rectDict($0.display.visible)] },
        ]
        var shots: [[String: Any]] = []

        // 1. 移动模式开着（顶栏「退出移动」高亮 + 屏幕顶部退出横幅 + 主窗口/成员栏/灵动岛可拖动角标）
        let primaryScreen = NSScreen.screens.first ?? NSScreen.main
        if let vis = primaryScreen?.visibleFrame {
            let baseFrame = CGRect(
                x: vis.minX + 220,
                y: max(vis.minY + 40, (vis.midY - 330).rounded()),
                width: min(980, vis.width - 280),
                height: min(660, vis.height - 90)
            )
            client.applyTargetFrame(baseFrame)
        }
        DisplayEnvironment.layoutStore.setMoveMode(true)
        session.syncLayoutState(resetFrames: false)
        try? await Task.sleep(for: .milliseconds(450))
        let banner = session.previewBanner
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("01a-move-mode-client.png"))
        if let banner, banner.windowNumber > 0 {
            captureWindow(banner.windowNumber, to: directory.appendingPathComponent("01b-move-mode-banner.png"))
        }
        let moveWindows = ([client, drawer, island, banner] as [NSWindow?]).compactMap { $0 }
        captureOwnWindowsComposite(moveWindows, to: directory.appendingPathComponent("01-move-mode-on.png"))
        shots.append([
            "name": "01-move-mode-on.png",
            "clientWindowID": client.windowNumber,
            "drawerWindowID": drawer.windowNumber,
            "bannerWindowID": banner?.windowNumber ?? 0,
            "islandWindowID": island?.windowNumber ?? 0,
            "moveMode": DisplayEnvironment.layoutStore.isMoveMode,
        ])

        session.exitMoveMode()
        if let lg = DisplayEnvironment.screens.first(where: { $0.name.localizedCaseInsensitiveContains("LG") }) {
            session.applyDisplayChoice(.screen(lg.display.id))
            session.applyDisplayChoice(.side(.left))
            drawer.engine.fakeMouse = CGPoint(x: client.frame.midX, y: client.frame.midY)
            drawer.engine.close()
            try? await Task.sleep(for: .milliseconds(400))
            captureWindow(drawer.windowNumber, to: directory.appendingPathComponent("02-lg-handle.png"))
            let before = client.frame
            let dockBefore = drawer.frame
            captureOwnWindowsComposite([client, drawer], to: directory.appendingPathComponent("03-before-drag.png"))
            // The external preview driver targets only this PID and title bar.
            if ProcessInfo.processInfo.environment["FLEET_PREVIEW_TITLE_DRAG"] == "1" {
                let request: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier,
                                              "window": client.windowNumber, "before": rectDict(before)]
                if let data = try? JSONSerialization.data(withJSONObject: request) {
                    try? data.write(to: directory.appendingPathComponent("drag-request.json"), options: .atomic)
                }
                for _ in 0..<60 {
                    try? await Task.sleep(for: .milliseconds(100))
                    if client.frame.origin != before.origin { break }
                }
                try? await Task.sleep(for: .milliseconds(500))
            }
            captureOwnWindowsComposite([client, drawer], to: directory.appendingPathComponent("04-after-drag.png"))
            shots.append(["name": "04-after-drag.png", "clientBefore": rectDict(before),
                          "clientAfter": rectDict(client.frame), "drawerBefore": rectDict(dockBefore),
                          "drawerAfter": rectDict(drawer.frame), "screen": lg.name,
                          "screenFrame": rectDict(lg.display.frame), "showsVisibleHandle": drawer.engine.showsVisibleHandle,
                          "moveMode": DisplayEnvironment.layoutStore.isMoveMode, "movable": client.isMovable])
        }

        // 4. 改名后的应用菜单（弹出本进程的 Starfix 菜单并按菜单自己的 CGWindowID 截图）
        if let appMenu = NSApp.mainMenu?.items.first?.submenu, let contentView = client.contentView {
            let myPID = ProcessInfo.processInfo.processIdentifier
            @Sendable func ownMenuWindows() -> [Int] {
                let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? []
                return windows.compactMap { info in
                    guard (info[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == myPID,
                          (info[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0 >= 20 else { return nil }
                    return (info[kCGWindowNumber as String] as? NSNumber)?.intValue
                }
            }
            let knownIDs = Set(ownMenuWindows())
            let menuOut = directory.appendingPathComponent("04-renamed-app-menu.png")
            var capturedMenuID = 0
            let timer = Timer(timeInterval: 0.25, repeats: false) { _ in
                MainActor.assumeIsolated {
                    if let wid = ownMenuWindows().first(where: { !knownIDs.contains($0) }) {
                        capturedMenuID = wid
                        captureWindow(wid, to: menuOut)
                    }
                    NSApp.mainMenu?.items.first?.submenu?.cancelTracking()
                }
            }
            RunLoop.main.add(timer, forMode: .common)
            appMenu.popUp(positioning: nil, at: NSPoint(x: 16, y: contentView.bounds.height - 8), in: contentView)
            timer.invalidate()
            shots.append([
                "name": "04-renamed-app-menu.png",
                "menuWindowID": capturedMenuID,
                "menuItems": appMenu.items.filter { !$0.isSeparatorItem }.map(\.title),
            ])
        }

        manifest["shots"] = shots
        if let data = try? JSONSerialization.data(withJSONObject: manifest, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: directory.appendingPathComponent("manifest.json"), options: .atomic)
        }
    }
}
