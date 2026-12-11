import AppKit
import WebKit
import FleetCore

/// 纸飞机的隔离演示：在真的主窗口里对着测试成员发话、排队、拽回，再放七架绕飞给外面量耗电。
/// 只在 `FLEET_PREFERENCES_SUITE=PLANE`、`FLEET_PREVIEW_PLANE=1`、舰队目录在临时目录里且带着 `plane-fixture` 标记时才跑。
extension PreviewCapture {
    @MainActor static func capturePlanes(client: ClientWindow, drawer: MemberDrawer, directory: URL) async {
        let env = ProcessInfo.processInfo.environment
        // 条件不齐就不跑，并在演示目录里留一句为什么（别悄悄退出）。
        func skip(_ why: String) {
            try? Data(why.utf8).write(to: directory.appendingPathComponent("skipped.txt"))
        }
        guard floatingPlaneDemo || env["FLEET_PREFERENCES_SUITE"] == "PLANE", let home = env["FLEET_HOME"],
              let socket = env["FLEET_TMUX_SOCKET"] else { return skip("要 FLEET_PREFERENCES_SUITE=PLANE、FLEET_HOME、FLEET_TMUX_SOCKET") }
        guard let web = client.bridge.webView else { return skip("主窗口的网页还没建好") }
        let root = URL(fileURLWithPath: home).deletingLastPathComponent().resolvingSymlinksInPath()
        let temporary = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().path
        // 系统把 /private/tmp 认成 /tmp，两种写法都算。
        let fixtureTemp = env["TMPDIR"].map { URL(fileURLWithPath: $0).resolvingSymlinksInPath().standardizedFileURL }
        let privateFloatingFixture = floatingPlaneDemo && fixtureTemp?.path == root.path
            && root.lastPathComponent.hasPrefix("plane-floating-")
            && env["CFFIXED_USER_HOME"] == root.appendingPathComponent("home").path
        guard privateFloatingFixture || root.path.hasPrefix("/tmp/") || root.path.hasPrefix("/private/tmp/") || root.path.hasPrefix(temporary) else { return skip("舰队目录不在临时目录里：\(root.path)") }
        guard URL(fileURLWithPath: socket).deletingLastPathComponent().resolvingSymlinksInPath().path == root.path else {
            return skip("tmux 套接字不在同一个临时目录里")
        }
        guard FileManager.default.fileExists(atPath: root.appendingPathComponent("plane-fixture").path) else {
            return skip("临时目录里没有 plane-fixture 标记")
        }

        // 量耗电要窗口一直露着，又不能碍着正在用电脑的人：缩到最小、放主屏右下角、浮在别的窗口上面、
        // 不接鼠标（点击穿过去），应用不激活，键盘焦点留在人原来的窗口里。只这个演示实例这样。
        client.level = .floating
        client.ignoresMouseEvents = true
        client.collectionBehavior.remove(.fullScreenPrimary)
        client.collectionBehavior.formUnion([.canJoinAllSpaces, .fullScreenAuxiliary])
        if let area = NSScreen.screens.first?.visibleFrame {
            let size = client.minSize
            client.setFrame(NSRect(x: area.maxX - size.width - 12, y: area.minY + 12, width: size.width, height: size.height), display: true)
        }

        if floatingPlaneDemo {
            do {
                guard #available(macOS 15, *) else { return skip("浮框录屏需要 macOS 15 或更新版本") }
                try await captureFloatingPlanes(client: client, drawer: drawer, directory: directory)
            } catch {
                skip(error.localizedDescription)
            }
            return
        }

        var evidence: [String: Any] = ["pid": ProcessInfo.processInfo.processIdentifier,
                                       "frame": NSStringFromRect(client.frame), "active": NSApp.isActive]
        func record() {
            if let data = try? JSONSerialization.data(withJSONObject: evidence, options: [.prettyPrinted, .sortedKeys]) {
                try? data.write(to: directory.appendingPathComponent("runtime.json"), options: .atomic)
            }
        }
        func pause(_ ms: Int) async { try? await Task.sleep(for: .milliseconds(ms)) }
        func js(_ code: String) async -> Any {
            do { return try await web.evaluateJavaScript(code) ?? NSNull() } catch { return String(describing: error) }
        }
        func until(_ seconds: Double, _ code: String) async -> Bool {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end {
                if await js(code) as? Bool == true { return true }
                await pause(100)
            }
            return false
        }
        func shot(_ name: String) {
            captureOwnWindowsComposite([client], to: directory.appendingPathComponent(name + ".png"))
            record()
        }
        // 量耗电的每一段都记下：窗口这会儿是不是真的露在外面、网页的动画时钟走到哪了。
        // 窗口被别的窗口盖住时网页整个暂停，那样量出来的「不耗电」不算数，看结果时要把这些段剔掉。
        var windows: [[String: Any]] = []
        func mark(_ name: String) async {
            let clock = (await js("document.timeline.currentTime") as? Double) ?? -1
            windows.append(["mark": name, "visible": client.occlusionState.contains(.visible), "clock": clock,
                            "hidden": (await js("document.hidden") as? Bool) ?? false])
            evidence["windows"] = windows
            try? Data().write(to: directory.appendingPathComponent(name))
        }
        func screen(_ key: String) -> [String] {
            let proc = Process(), pipe = Pipe()
            proc.executableURL = URL(fileURLWithPath: client.bridge.env.tmuxPath)
            proc.arguments = ["-S", socket, "capture-pane", "-p", "-t", "=\(key):"]
            proc.standardOutput = pipe
            proc.standardError = FileHandle.nullDevice
            guard (try? proc.run()) != nil else { return [] }
            let text = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            proc.waitUntilExit()
            return text.split(separator: "\n").map(String.init).filter { $0.hasPrefix("❯ ") || $0.contains("Queued") }
        }
        func say(_ text: String) async {
            let literal = String(data: (try? JSONEncoder().encode(text)) ?? Data("\"\"".utf8), encoding: .utf8) ?? "\"\""
            _ = await js("(t=>{const box=document.getElementById('memberInput');box.value=t;box.dispatchEvent(new Event('input',{bubbles:true}));document.getElementById('memberSend').click();return true})(\(literal))")
        }
        let key = "plane-a"
        let results = "planeTrace.map(r=>r[2])"
        // 没有飞机时先量一段，给后面的耗电做对照。
        _ = await js("window.planeTrace=[];const keep=window.__onFleetDeliveryResult;window.__onFleetDeliveryResult=(...a)=>{planeTrace.push([Date.now(),...a]);return keep(...a)};const leave=FleetClient.planeLeave;FleetClient.planeLeave=id=>{const pose=leave(id);window.planeLeft=pose;return pose};const stay=FleetClient.planeStay;FleetClient.planeStay=id=>{window.planeStayed=id;return stay(id)};FleetClient.openMember({key:'\(key)',name:'测试成员甲'});true")
        await pause(1500)
        evidence["engine"] = await js("({agent:navigator.userAgent,colorMix:CSS.supports('color','color-mix(in srgb, red 50%, blue)'),scale:CSS.supports('scale','1.2'),members:Fleet.state.members.map(m=>[m.key,m.vendor,m.backend]),features:[Fleet.state.features.sendPlanes,Fleet.state.features.planeDuels]})")
        await mark("idle-start"); await pause(10 * 1000); await mark("idle-stop")

        // 一、对方闲着：发出 → 送达。屏幕边的成员栏开着就由原生接走，飞进那边的头像；没开就落在左栏头像上。
        await say("Run this exact command in the foreground (not background) with a 150000 ms timeout: python3 -c \"import time; time.sleep(100)\" — then reply with the single word done. If other messages arrive meanwhile, ignore them completely.")
        await pause(350)
        evidence["launched"] = await js("document.querySelectorAll('.pp-plane').length")
        shot("01-发出")
        evidence["landed"] = await until(15, "Boolean(window.planeLeft)||document.querySelectorAll('.pp-bling').length>0")
        evidence["handedToRail"] = await js("window.planeLeft||null")
        evidence["stayedInWindow"] = await js("window.planeStayed||null")
        if evidence["handedToRail"] is [String: Any] {
            // 飞机这会儿画在窗口外面的一块小面板上：连成员栏一起拍，飞到一半拍一张，闪光时再拍一张。
            let everything = { [client] + NSApp.windows.filter { $0 !== client && $0.isVisible } }
            await pause(330)
            captureOwnWindowsComposite(everything(), to: directory.appendingPathComponent("02-飞向屏幕边成员栏.png"))
            await pause(520)
            captureOwnWindowsComposite(everything(), to: directory.appendingPathComponent("02-落进成员栏头像.png"))
            evidence["windowsDuringLanding"] = everything().map { NSStringFromRect($0.frame) }
            record()
        } else {
            shot("02-送达落到成员头像")
        }
        evidence["afterLanding"] = await js(results)

        // 二、对方在忙：连发三句，都排队，绕着输入框飞。
        await pause(13 * 1000)
        for (index, text) in ["纸飞机演示 第一句 alpha", "纸飞机演示 第二句 beta", "纸飞机演示 第三句 gamma"].enumerated() {
            await say(text)
            _ = await until(20, "planeTrace.length>=\(index + 2)")
        }
        evidence["afterQueue"] = await js(results)
        evidence["queuedOnScreen"] = screen(key)
        await pause(7000)
        evidence["orbiting"] = await js("[...document.querySelectorAll('.pp-plane')].map(e=>[e.dataset.phase,e.dataset.grab,e.getAnimations().some(a=>a.playState==='running')])")
        shot("03-排队绕飞")

        // 三、把中间那架拽进输入框：真从对方那里撤掉，原文回来，另外两句顺序不变。
        let drag = "(step=>{const el=[...document.querySelectorAll('.pp-plane[data-grab=\"yes\"]')][1];if(!el)return 'no-plane';const r=el.querySelector('.pp-body').getBoundingClientRect(),b=document.getElementById('memberComposer').getBoundingClientRect();const ev=(t,x,y)=>new PointerEvent(t,{bubbles:true,pointerId:7,button:0,clientX:x,clientY:y});if(step===0){window.planeHeld=el;el.dispatchEvent(ev('pointerdown',r.x+r.width/2,r.y+r.height/2));el.dispatchEvent(ev('pointermove',b.x+b.width/2,b.y+b.height/2));return el.dataset.id}planeHeld.dispatchEvent(ev('pointerup',b.x+b.width/2,b.y+b.height/2));return 'dropped'})"
        evidence["dragged"] = await js(drag + "(0)")
        await pause(250)
        shot("04-拽进输入框")
        _ = await js("(()=>{const b=document.getElementById('memberComposer').getBoundingClientRect();planeHeld.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:7,button:0,clientX:b.x+b.width/2,clientY:b.y+b.height/2}));return true})()")
        evidence["recalled"] = await until(20, "document.getElementById('memberInput').value.length>0")
        await pause(900)
        evidence["inputAfterRecall"] = await js("document.getElementById('memberInput').value")
        evidence["noteAfterRecall"] = await js("document.getElementById('memberNote').textContent")
        evidence["planesAfterRecall"] = await js("document.querySelectorAll('.pp-plane').length")
        evidence["queuedOnScreenAfterRecall"] = screen(key)
        shot("05-撤回后原文回到输入框")
        _ = await js("(()=>{const box=document.getElementById('memberInput');box.value='';box.dispatchEvent(new Event('input',{bubbles:true}));return true})()")

        // 四、量耗电。再排五句：几架同时在绕（排队的一直绕），量一段；最后在设置里关掉纸飞机作对照。
        for text in ["纸飞机演示 第四句", "纸飞机演示 第五句", "纸飞机演示 第六句", "纸飞机演示 第七句", "纸飞机演示 第八句"] {
            let before = (await js("planeTrace.length") as? Int) ?? 0
            await say(text)
            _ = await until(20, "planeTrace.length>\(before)")
        }
        await pause(1200)
        let census = "[...document.querySelectorAll('.pp-plane')].map(e=>[e.dataset.phase,e.classList.contains('is-parked'),e.getAnimations().map(a=>[a.playState,String(a.effect.getTiming().iterations)])])"
        evidence["flying"] = await js(census)
        await mark("planes-start"); await pause(4000)
        shot("06-多架绕飞互射")
        await pause(4000); await mark("planes-stop")
        evidence["flyingAtEnd"] = await js(census)
        evidence["stillOrbiting"] = await js("[...document.querySelectorAll('.pp-plane')].every(e=>e.dataset.phase==='queued'&&!e.classList.contains('is-parked')&&e.getAnimations().some(a=>a.playState==='running'))")
        evidence["orbitStats"] = await js("[document.getAnimations().length]")
        await mark("orbit-start"); await pause(6000)
        shot("07-多架排队持续绕飞")
        await pause(6000); await mark("orbit-stop")
        _ = await js("Fleet.setFeatures({...Fleet.state.features,sendPlanes:false});true")
        await pause(1500)
        evidence["planesOff"] = await js("[document.querySelectorAll('.pp-plane').length, document.querySelectorAll('.pp-layer').length]")
        await mark("page-start"); await pause(12 * 1000); await mark("page-stop")
        _ = await js("Fleet.setFeatures({...Fleet.state.features,sendPlanes:true});true")
        record()
    }
}
