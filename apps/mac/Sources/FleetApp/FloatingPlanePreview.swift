import AppKit
import FleetCore
import WebKit

extension PreviewCapture {
    static let floatingPlaneDemo: Bool = {
        let env = ProcessInfo.processInfo.environment
        return requested && (env["FLEET_PREFERENCES_SUITE"] == "PLANE" || env["FLEET_PREFERENCES_SUITE"]?.hasPrefix("PLANESIDE-") == true) &&
            env["FLEET_PREVIEW_PLANE"] == "1" && env["FLEET_PLANE_FLOATING"] == "1"
    }()

    static func positionFloatingDemo(_ client: ClientWindow) {
        client.title = "纸飞机演示（约 2 分钟后自动关）"
        client.ignoresMouseEvents = true
        client.level = .floating
        if let area = NSScreen.screens.first?.visibleFrame {
            let size = client.minSize
            client.applyTargetFrame(CGRect(x: area.maxX - size.width - 12, y: area.minY + 12,
                                           width: size.width, height: size.height))
        }
    }

    /// 使用产品浮框、吸附栏和原生跨窗口动画。收件端由隔离驱动控制，拖拽事件只发给浮框里的 DOM。
    @available(macOS 15, *)
    static func captureFloatingPlanes(client: ClientWindow, drawer: MemberDrawer, directory: URL) async throws {
        func failure(_ message: String) -> NSError {
            NSError(domain: "FloatingPlanePreview", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
        }
        func wait(_ description: String, seconds: Int = 10, until check: () async throws -> Bool) async throws {
            let deadline = Date().addingTimeInterval(Double(seconds))
            while Date() < deadline {
                if try await check() { return }
                try await Task.sleep(for: .milliseconds(90))
            }
            throw failure(description)
        }
        guard let web = client.bridge.webView, let screen = client.screen else { throw failure("找不到主演示窗口") }
        guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { throw failure("系统已启用减少动态效果，跳过绕飞录屏") }
        let area = client.frame
        let side = SeamDetector.Edge(rawValue: ProcessInfo.processInfo.environment["FLEET_PLANE_RAIL_SIDE"] ?? "") ?? .top
        let vertical = side == .left || side == .right
        let frame = CGRect(x: area.midX - 235, y: area.minY + 40, width: 470, height: vertical ? 156 : 120)
        var recordingArea = area
        var pieces = ["composer": ModulePlacement(frame, desktop: true, group: "preview")]
        if vertical {
            let chat = CGRect(x: frame.minX, y: frame.maxY, width: frame.width, height: 496)
            recordingArea = frame.union(chat).insetBy(dx: -230, dy: -64)
            pieces["member"] = ModulePlacement(chat, desktop: true, group: "preview")
            pieces["quota"] = ModulePlacement(CGRect(x: frame.minX, y: frame.minY - 38, width: frame.width, height: 38),
                                              desktop: true, group: "preview")
            DisplayEnvironment.layoutStore.setDrawerSide(side == .left ? .left : .right, among: client.modules.displayProvider())
        }
        let placements = try JSONEncoder().encode(pieces)
        let topology = ScreenTopology.key(for: client.modules.displayProvider())
        let saved = client.modules.savedTopologies
        defer { client.modules.restoreTopologies(saved) }

        _ = try await web.evaluateJavaScript("""
            FleetClient.openMember({key:'plane-a',name:'测试成员甲'});
            const leave = FleetClient.planeLeave;
            FleetClient.planeLeave = id => {
                const pose = leave(id);
                if (pose?.view === 'composer') window.demoLanding = id;
                if (pose?.view === 'client') window.demoEdgeLanding = id;
                return pose;
            }; true
            """)
        let movie = try await DockRailRecording.startForCurrentApp(on: screen, around: recordingArea,
            to: directory.appendingPathComponent("floating.mp4"))
        let movieStart = CACurrentMediaTime()
        var marks: [String: Double] = [:]
        do {
            try await Task.sleep(for: .seconds(1))
            client.modules.restoreTopologies([topology: placements])
            try await wait("输入框未拆到桌面") { client.modules.panels["composer"] != nil && drawer.composer != nil }
            guard let panel = drawer.composer else { throw failure("找不到浮动输入框") }
            panel.title = client.title
            drawer.setDockSide(side)
            panel.setFrame(frame, display: true)
            drawer.placeDock()
            client.orderOut(nil)
            func send(_ text: String) async throws {
                let literal = String(decoding: try JSONEncoder().encode(text), as: UTF8.self)
                _ = try await web.evaluateJavaScript("""
                    (() => {const box = FleetModules.find('memberInput');
                    box.value = \(literal); box.dispatchEvent(new Event('input', {bubbles:true}));
                    FleetModules.find('memberSend').click(); return true})()
                    """)
            }
            func countQueued() async throws -> Int {
                guard let overlay = drawer.planeOverlay else { return 0 }
                return try await overlay.view.evaluateJavaScript("document.querySelectorAll('.pp-plane[data-phase=queued]').length") as? Int ?? 0
            }
            // Hold this fixture's first dispatch while the real renderer parks a pending send.
            _ = try await web.evaluateJavaScript("""
                const originalPost = Fleet.postNative;
                Fleet.postNative = msg => {
                    if (msg.type !== 'say') return originalPost(msg);
                    Fleet.postNative = originalPost;
                    window.sendPendingPreview = () => originalPost(msg);
                    return true;
                }; true
                """)
            try await send("演示甲，送达后落进成员条")
            try await wait("等待投递的飞机没有停靠", seconds: 30) {
                guard let overlay = drawer.planeOverlay else { return false }
                return try await overlay.view.evaluateJavaScript(
                    "!!document.querySelector('.pp-plane.is-parked[data-phase=holding]')"
                ) as? Bool == true
            }
            marks["parked"] = CACurrentMediaTime() - movieStart
            try await Task.sleep(for: .milliseconds(400))
            _ = try await web.evaluateJavaScript("sendPendingPreview(); true")
            try await wait("第一条未排队") { try await countQueued() == 1 }
            try await send("演示乙，拖回后继续编辑")
            try await wait("第二条未排队") { try await countQueued() == 2 }
            guard let overlay = drawer.planeOverlay else { throw failure("找不到纸飞机透明层") }
            try await wait("未见两架绕飞") {
                try await overlay.view.evaluateJavaScript("""
                    [...document.querySelectorAll('.pp-plane')].filter(p => p.getAnimations().some(a =>
                        a.playState === 'running' && a.effect.getTiming().iterations === Infinity)).length === 2
                    """) as? Bool == true
            }
            marks["orbit"] = movie.seconds
            try await Task.sleep(for: .milliseconds(650))
            let first = try await overlay.view.evaluateJavaScript("document.querySelector('.pp-plane').dataset.id") as? String
            guard let first else { throw failure("首架缺少投递号") }
            // 驱动先让测试成员取走第一句并登记 delivered，验证队列后才通知应用。
            try Data(first.utf8).write(to: directory.appendingPathComponent("take-first"), options: .atomic)
            try await wait("测试成员未确认收走第一句") {
                FileManager.default.fileExists(atPath: directory.appendingPathComponent("first-taken").path)
            }
            let id = String(decoding: try JSONEncoder().encode(first), as: UTF8.self)
            _ = try await web.evaluateJavaScript("window.__onFleetDeliveryResult(\(id),'delivered','');true")
            try await wait("未交给吸附成员条的原生落地动画") {
                let landed = try await web.evaluateJavaScript("window.demoLanding || ''") as? String
                return landed == first && drawer.isVisible && drawer.dockBar.memberView?.window === drawer
            }
            try await Task.sleep(for: .milliseconds(270))
            marks["landing"] = movie.seconds
            try await Task.sleep(for: .seconds(2))
            // 分段拖动可在录屏中看见路径。屏幕上的真实指针始终由用户控制。
            _ = try await overlay.view.evaluateJavaScript("""
                const held = document.querySelector('.pp-plane[data-grab=yes]');
                const r = held.querySelector('.pp-body').getBoundingClientRect();
                const start = [r.x+r.width/2, r.y+r.height/2];
                const box = document.querySelector('.pp-float-box').getBoundingClientRect();
                const end = [box.x + box.width/2, box.y + box.height/2];
                window.demoDrag = (step, fraction) => held.dispatchEvent(new PointerEvent(step, {
                    pointerId:7, button:0, bubbles:true,
                    clientX:start[0]+(end[0]-start[0])*fraction,
                    clientY:start[1]+(end[1]-start[1])*fraction
                }));
                demoDrag('pointerdown', 0); true
                """)
            for step in 1...12 {
                _ = try await overlay.view.evaluateJavaScript("demoDrag('pointermove', \(step)/12);true")
                try await Task.sleep(for: .milliseconds(55))
            }
            _ = try await overlay.view.evaluateJavaScript("demoDrag('pointerup', 1);true")
            try await wait("撤回原文未回到浮框", seconds: 20) {
                try await web.evaluateJavaScript("FleetModules.find('memberInput').value") as? String == "演示乙，拖回后继续编辑"
            }
            if vertical {
                // Send through the isolated board journal, just like a script-originated flight.
                _ = try await overlay.view.evaluateJavaScript("""
                    const animate = Element.prototype.animate;
                    window.guestAnimations = [];
                    Element.prototype.animate = function(frames, options) {
                      const animation = animate.call(this, frames, options);
                      if (this.dataset.id === 'side-guest') {
                        guestAnimations.push(String(options.iterations || 1));
                        if (!options.iterations && frames[0]?.opacity === 0) {
                          const first = new DOMMatrix(frames[0].transform);
                          window.guestStart = [first.m41, first.m42, innerWidth];
                          animation.pause(); animation.currentTime = options.duration * 0.12;
                          window.resumeTakeoff = () => animation.play();
                          Element.prototype.animate = animate;
                        }
                      }
                      return animation;
                    }; true
                    """)
                try Data().write(to: directory.appendingPathComponent("launch-guest"))
                do {
                    try await wait("未见从侧栏头像起飞的飞机", seconds: 15) {
                        _ = try await web.evaluateJavaScript("document.dispatchEvent(new Event('visibilitychange')); true")
                        return try await overlay.view.evaluateJavaScript("!!window.guestStart") as? Bool == true
                    }
                } catch {
                    let trace = try await overlay.view.evaluateJavaScript(
                        "JSON.stringify([document.hidden,!!document.querySelector('[data-id=side-guest]'),guestAnimations])")
                    throw failure("未见侧栏起飞首帧：\(trace ?? "")")
                }
                guard let launch = try await overlay.view.evaluateJavaScript("window.guestStart") as? [Double],
                      launch.count == 3 else { throw failure("侧栏起飞动画缺少第一帧") }
                guard let member = drawer.dockBar.memberView, let overlayWindow = overlay.view.window else {
                    throw failure("成员栏或飞机层未挂到窗口")
                }
                func center(_ view: WKWebView, _ selector: String) async throws -> CGPoint {
                    let values = try await view.evaluateJavaScript("""
                        (() => {const r=document.querySelector('\(selector)').getBoundingClientRect();
                        return [r.x+r.width/2,r.y+r.height/2,innerWidth]})()
                        """) as? [Double]
                    guard let v = values, v.count == 3, v[2] > 0, let window = view.window else {
                        throw failure("缺少头像位置")
                    }
                    let scale = view.bounds.width / v[2]
                    let local = CGPoint(x: v[0]*scale, y: view.isFlipped ? v[1]*scale : view.bounds.height-v[1]*scale)
                    return window.convertPoint(toScreen: view.convert(local, to: nil))
                }
                let source = try await center(member, ".mrow[data-key=plane-secretary] .av-wrap")
                let zoom = overlay.view.bounds.width / launch[2]
                let start = CGPoint(x: overlayWindow.frame.minX + launch[0]*zoom, y: overlayWindow.frame.maxY - launch[1]*zoom)
                let error = hypot(source.x-start.x, source.y-start.y)

                guard error <= 4, overlayWindow.frame.contains(start), drawer.frame.height > frame.height + 300
                else { throw failure("头像、飞机层或整列高度不符，误差 \(error) pt，高 \(drawer.frame.height) pt") }
                try await Task.sleep(for: .milliseconds(200))
                marks["takeoff"] = CACurrentMediaTime() - movieStart
                try await Task.sleep(for: .milliseconds(300))
                _ = try await overlay.view.evaluateJavaScript("resumeTakeoff(); true")
                try await Task.sleep(for: .seconds(1))
                try Data().write(to: directory.appendingPathComponent("land-guest"))
                try await wait("侧栏飞机没有交给原生") {
                    _ = try await web.evaluateJavaScript("document.dispatchEvent(new Event('visibilitychange'));true")
                    return try await web.evaluateJavaScript("window.demoLanding === 'side-guest'") as? Bool == true
                }
                var end: CGPoint?
                var duration: Double = 0
                try await wait("找不到原生飞行的终点") {
                    for window in NSApp.windows where window.isVisible {
                        guard let content = window.contentView else { continue }
                        for layer in content.layer?.sublayers ?? [] {
                            if let animation = layer.animation(forKey: "flight") {
                                end = window.convertPoint(toScreen: content.convert(layer.position, to: nil))
                                duration = animation.duration
                                return true
                            }
                        }
                    }
                    return false
                }
                let avatar = try await center(member, ".mrow[data-key=plane-a] .av-wrap")
                guard let end else { throw failure("没有原生落点") }
                let landingError = hypot(end.x - avatar.x, end.y - avatar.y)
                try JSONEncoder().encode(["columnHeight":drawer.frame.height, "launchError":error, "landingError":landingError])
                    .write(to: directory.appendingPathComponent("alignment.json"))
                guard landingError <= 4 else { throw failure("落点误差 \(landingError) pt") }
                try await Task.sleep(for: .seconds(duration + 0.12))
                marks["impact"] = CACurrentMediaTime() - movieStart
            }
            try await Task.sleep(for: .seconds(1))
        } catch {
            try? await movie.stop()
            throw error
        }
        try await movie.stop()
        if vertical {
            client.modules.restoreTopologies(saved)
            try await wait("成员栏没有回到屏幕边") { drawer.composer == nil && drawer.contentView is RailCanvas }
            client.orderFrontRegardless()
            drawer.show()
            try await wait("输入框网页没有回主窗口") {
                try await web.evaluateJavaScript("""
                    !FleetModules.composerOnDesktop() && !document.hidden &&
                    FleetModules.find('memberInput') === document.getElementById('memberInput')
                    """) as? Bool == true
            }
            _ = try await web.evaluateJavaScript("FleetLive.setCovered({covered:false, focused:true});true")
            guard let row = drawer.engine.rows.first(where: { $0.id == "plane-a" }) else { throw failure("贴边胶囊缺测试成员") }
            let nearEdge = side == .right ? drawer.frame.maxX - 22 : drawer.frame.minX + 22
            drawer.engine.fakeMouse = CGPoint(x: nearEdge, y: drawer.frame.maxY - RailEngine.padV - row.top - row.height/2)
            defer { drawer.engine.fakeMouse = nil }
            _ = try await web.evaluateJavaScript("""
                FleetClient.openMember({key:'plane-a',name:'测试成员甲'});
                const edgeInput = FleetModules.find('memberInput');
                edgeInput.value='演示丙，送达后落到屏幕边'; edgeInput.dispatchEvent(new Event('input',{bubbles:true}));
                const edgePost = Fleet.postNative;
                Fleet.postNative = msg => {
                    if (msg.type === 'say') window.edgeSentID = msg.id;
                    return edgePost(msg);
                };
                FleetModules.find('memberSend').click(); true
                """)
            var edgeID = ""
            let sent = try await web.evaluateJavaScript("typeof window.edgeSentID === 'string'") as? Bool == true
            try await wait("主窗口发送未排队，已提交=\(sent)", seconds: 15) {
                edgeID = try await web.evaluateJavaScript("document.querySelector('.pp-plane[data-phase=queued]')?.dataset.id || ''") as? String ?? ""
                return !edgeID.isEmpty
            }
            try Data(edgeID.utf8).write(to: directory.appendingPathComponent("take-edge"))
            try await wait("测试终端未取走贴边投递") { FileManager.default.fileExists(atPath: directory.appendingPathComponent("edge-taken").path) }
            let id = String(decoding: try JSONEncoder().encode(edgeID), as: UTF8.self)
            _ = try await web.evaluateJavaScript("window.__onFleetDeliveryResult(\(id),'delivered','');true")
            try await wait("主窗口未交出贴边飞机") { try await web.evaluateJavaScript("window.demoEdgeLanding || ''") as? String == edgeID }
            var flash: NSWindow?
            try await wait("贴边头像未出现落地闪光") {
                flash = NSApp.windows.first { window in
                    window.isVisible && window.contentView?.layer?.sublayers?.contains { $0.animation(forKey: "bling") != nil } == true
                }
                return flash != nil
            }
            if let flash {
                captureOwnWindowsComposite([drawer, flash], to: directory.appendingPathComponent("06-贴边头像落点.png"),
                                           viewport: drawer.frame.insetBy(dx: -4, dy: -4))
            }
        }
        guard marks.values.allSatisfy({ $0.isFinite && $0 > 0 }) else { throw failure("录屏时间戳无效") }
        try JSONEncoder().encode(marks).write(to: directory.appendingPathComponent("frames.json"), options: .atomic)
    }
}
