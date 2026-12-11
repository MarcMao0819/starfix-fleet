import AppKit
import WebKit
import FleetCore

/// `FLEET_PREVIEW_PROVIDER_ICONS=1`：厂商图标三处取证——主窗侧栏、拆出来的额度面板、贴边成员栏。
/// 不激活程序、不碰真鼠标；每张都是本进程窗口的 `screencapture -l`。
extension PreviewCapture {
    @MainActor static func captureProviderIcons(session: FleetSession, client: ClientWindow, drawer: MemberDrawer, directory: URL) async {
        guard let web = client.bridge.webView else { return }
        if let screen = NSScreen.screens.first {
            client.applyTargetFrame(CGRect(x: screen.visibleFrame.minX + 120, y: screen.visibleFrame.minY + 80,
                                           width: min(1000, screen.visibleFrame.width - 320), height: 660))
        }
        func js(_ script: String) async -> Any {
            do { return try await web.evaluateJavaScript(script) ?? NSNull() }
            catch { return String(describing: error) }
        }
        func pause(_ ms: Int) async { try? await Task.sleep(for: .milliseconds(ms)) }
        func until(_ predicate: () -> Bool, _ seconds: Double = 6) async -> Bool {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end {
                if predicate() { return true }
                await pause(100)
            }
            return false
        }
        // 等看板接上、名单画到主窗和贴边栏。演示名单有书记时，舰长要标 `main: true` 才是主舰长，
        // 他那一格才默认拉开、舰员才进左栏和贴边栏。
        for _ in 0..<100 {
            let ready = await js("Boolean(window.Fleet?.state?.boardUrl) && document.querySelectorAll('.provider-icon').length > 0") as? Bool ?? false
            if ready, !drawer.engine.rows.isEmpty { break }
            await pause(100)
        }
        await pause(800)
        captureWindow(client.windowNumber, to: directory.appendingPathComponent("main-sidebar.png"), noShadow: true)
        // 额度条：输入框和「额度」块都拆成浮动面板，把额度贴到输入框下面并成一组，图标徽章才显示。
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        await pause(500)
        for id in ["composer", "quota"] {
            _ = await js("""
                (()=>{const h=document.querySelector('[data-module="\(id)"]');if(!h||h.hidden)return false;
                const r=h.getBoundingClientRect(),ev=(t,x,y)=>new PointerEvent(t,{bubbles:true,pointerId:1,button:0,clientX:x,clientY:y});
                h.dispatchEvent(ev('pointerdown',r.x+8,r.y+8));window.dispatchEvent(ev('pointermove',innerWidth+88,200));
                window.dispatchEvent(ev('pointerup',innerWidth+88,200));return true})()
                """)
            _ = await until { client.modules.panels[id] != nil }
        }
        if let composer = client.modules.panels["composer"], let quota = client.modules.panels["quota"] {
            await pause(300)
            session.exitMoveMode()
            await pause(200)
            let screen = client.screen?.visibleFrame ?? client.frame
            let x = screen.minX + 420, y = screen.minY + 425
            composer.setFrame(CGRect(x: x, y: y, width: 480, height: composer.frame.height), display: true)
            quota.setFrameOrigin(CGPoint(x: x, y: y - quota.frame.height - 8))
            if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
            _ = await until { client.modules.editing }
            await pause(250)
            quota.startDrag?(false)
            quota.drag?(CGPoint(x: composer.frame.minX - quota.frame.minX, y: composer.frame.minY - quota.frame.maxY - 8))
            quota.endDrag?(CGPoint(x: quota.frame.midX, y: quota.frame.midY), false)
            await pause(350)
            session.exitMoveMode()
            await pause(250)
            if let view = quota.moduleView as? WKWebView {
                for _ in 0..<60 {
                    let joined = (try? await view.evaluateJavaScript("document.body.classList.contains('quota-joined')")) as? Bool ?? false
                    if joined { break }
                    await pause(100)
                }
            }
            await pause(400)
            captureWindow(quota.windowNumber, to: directory.appendingPathComponent("quota-bar.png"), noShadow: true)
        } else {
            session.exitMoveMode()
        }
        // 贴边成员栏：假鼠标停在栏顶的留白处（不压在任何一行上），打开等它滑到位。
        let frame = drawer.engine.windowFrame
        if frame.width > 0 {
            drawer.engine.fakeMouse = CGPoint(x: drawer.engine.side == .right ? frame.maxX - 40 : frame.minX + 40, y: frame.maxY - 6)
            drawer.engine.openImmediately()
            await pause(1000)
            captureWindow(drawer.windowNumber, to: directory.appendingPathComponent("member-bar.png"), noShadow: true)
            drawer.engine.close()
            drawer.engine.fakeMouse = nil
        }
    }
}
