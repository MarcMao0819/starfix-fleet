import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

private func pinScreens() -> [RailDisplay] {
    let main = CGRect(x: 0, y: 0, width: 1000, height: 800)
    return [RailDisplay(frame: main, visible: main, id: "built-in")]
}

/// 输入框＋额度条一组，离屏幕边远，正处在「失焦缩圆」的状态。
@MainActor
private func pinOwner(_ defaults: UserDefaults, pointer: CGPoint = CGPoint(x: 500, y: 400)) throws -> ModuleWindows {
    let owner = ModuleWindows(defaults: defaults, displays: { pinScreens() }, pointer: { pointer })
    let composer = CGRect(x: 260, y: 340, width: 470, height: 130)
    let quota = CGRect(x: 260, y: 312, width: 470, height: 28)
    let saved: [String: ModulePlacement] = [
        "composer": ModulePlacement(composer, desktop: true, group: "g-pin"),
        "quota": ModulePlacement(quota, desktop: true, group: "g-pin"),
    ]
    owner.restoreTopologies([ScreenTopology.key(for: pinScreens()): try JSONEncoder().encode(saved)])
    owner.install(ModulePanel(view: NSView()), id: "composer", frame: composer, name: "输入框")
    owner.install(ModulePanel(view: NSView()), id: "quota", frame: quota, name: "额度")
    owner.web = WKWebView()
    return owner
}

private final class Pointer {
    var point: CGPoint
    init(_ point: CGPoint) { self.point = point }
}

/// 输入框面板装的是真 WKWebView，当弹窗网页；seed=false 时从偏好里读上次的摆法（模拟重开）。
@MainActor
private func dragOwner(_ defaults: UserDefaults, pointer: Pointer, seed: Bool = true) throws -> (ModuleWindows, WKWebView) {
    let owner = ModuleWindows(defaults: defaults, displays: { pinScreens() }, pointer: { pointer.point })
    if seed {
        let saved: [String: ModulePlacement] = [
            "composer": ModulePlacement(CGRect(x: 260, y: 340, width: 470, height: 130), desktop: true, group: "g-drag"),
            "quota": ModulePlacement(CGRect(x: 260, y: 312, width: 470, height: 28), desktop: true, group: "g-drag"),
        ]
        owner.restoreTopologies([ScreenTopology.key(for: pinScreens()): try JSONEncoder().encode(saved)])
    } else {
        owner.load(force: true)
    }
    let composer = owner.placements["composer"]?.rect.cgRect ?? CGRect(x: 260, y: 340, width: 470, height: 130)
    let quota = owner.placements["quota"]?.rect.cgRect ?? CGRect(x: 260, y: 312, width: 470, height: 28)
    let source = WKWebView()
    owner.install(ModulePanel(view: source), id: "composer", frame: composer, name: "输入框")
    owner.install(ModulePanel(view: NSView()), id: "quota", frame: quota, name: "额度")
    owner.web = WKWebView()
    return (owner, source)
}

/// 只让被测这个 owner 走失焦路（照 ModuleWindows 观察者的 deactivating 分支），
/// 不发全局通知，免得波及并行跑的别的套件。
@MainActor
private func loseFocus(_ owner: ModuleWindows) {
    owner.composerOrb.handleFocusLoss(resignedID: nil, deactivating: true)
}

@Suite("Floating Pin", .serialized) @MainActor
struct FloatingPinTests {
    @Test("钉住后失焦不缩，再点一下立刻缩回圆图标")
    func pinnedSurvivesFocusLossAndUnpinCollapses() throws {
        let name = "floatpin-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = try pinOwner(defaults)
        defer { owner.teardown() }
        let web = try #require(owner.web)
        let composer = try #require(owner.panels["composer"])

        loseFocus(owner)
        #expect(owner.composerOrb.collapsed)
        owner.composerOrb.expand(focus: false, animated: false)
        #expect(!owner.composerOrb.collapsed && owner.composerOrb.canCollapse)

        owner.receive(["id": "status", "command": "floatPin", "pinned": true], source: web)
        #expect(owner.floatingPin.pinned && defaults.bool(forKey: FloatingPin.preferenceKey))
        owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 40, y: 40), window: nil)
        #expect(!owner.composerOrb.collapsed, "钉住时点别处不缩")
        #expect(owner.shadow(of: "composer")?.level == .floating)
        loseFocus(owner)
        #expect(!owner.composerOrb.collapsed && composer.alphaValue == 1)
        owner.composerOrb.handleFocusLoss(resignedID: ObjectIdentifier(composer), deactivating: false)
        #expect(!owner.composerOrb.collapsed)

        owner.receive(["id": "status", "command": "floatPin", "pinned": false], source: web)
        #expect(!owner.floatingPin.pinned)
        #expect(owner.composerOrb.collapsed && composer.alphaValue == 0)
        #expect(owner.shadow(of: "composer")?.level == FloatingPin.restingLevel)
    }

    @Test("钉住状态重开照旧，层级跟着恢复")
    func pinnedStatePersistsAcrossReopen() throws {
        let name = "floatpin-keep-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let first = try pinOwner(defaults)
        first.receive(["id": "status", "command": "floatPin", "pinned": true], source: try #require(first.web))
        first.teardown()

        let reopened = try pinOwner(defaults)
        defer { reopened.teardown() }
        #expect(reopened.floatingPin.pinned)
        #expect(reopened.panels["composer"]?.level == .floating)
        loseFocus(reopened)
        #expect(!reopened.composerOrb.collapsed)
    }

    @Test("钉住后：Esc 主动收起照常缩回、钉住状态不变；点别处、失焦都不缩")
    func pinnedEscapeStillCollapsesWhileAutomaticPathsDoNot() throws {
        let name = "floatpin-esc-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = try pinOwner(defaults)
        defer { owner.teardown() }
        let composer = try #require(owner.panels["composer"])
        owner.composerOrb.expand(focus: false, animated: false)
        owner.receive(["id": "status", "command": "floatPin", "pinned": true], source: try #require(owner.web))

        owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 40, y: 40), window: nil)
        #expect(!owner.composerOrb.collapsed, "点别处不缩")
        loseFocus(owner)
        #expect(!owner.composerOrb.collapsed && composer.alphaValue == 1, "失焦不缩")
        owner.handleEscape(in: nil)
        #expect(owner.composerOrb.collapsed && composer.alphaValue == 0, "Esc 主动收起照常缩回")
        #expect(owner.floatingPin.pinned && defaults.bool(forKey: FloatingPin.preferenceKey), "钉住状态不变")

        owner.composerOrb.expand(focus: false, animated: false)
        owner.receive(["id": "status", "command": "floatPin", "pinned": false], source: try #require(owner.web))
        #expect(!owner.floatingPin.pinned && owner.composerOrb.collapsed, "取消钉住立刻缩回")
    }

    @Test("指针拉出屏外，面板夹在可见区；松手后结束")
    func dragClampsToVisibleScreen() throws {
        let name = "floatdrag-clamp-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = Pointer(CGPoint(x: 500, y: 400))
        let (owner, source) = try dragOwner(defaults, pointer: pointer)
        defer { owner.teardown() }
        let composer = try #require(owner.panels["composer"])
        let visible = pinScreens()[0].visible

        pointer.point = CGPoint(x: -500, y: -500)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        #expect(owner.floatingDrag.active)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "move"], source: source)
        #expect(visible.contains(composer.frame), "指针在屏外，面板夹在可见区")
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "end"], source: source)
        #expect(!owner.floatingDrag.active)
    }

    @Test("弹窗空白处拖：整组一起走，摆法记住，重开照旧")
    func dragMovesWholeGroupAndRemembersPlacement() throws {
        let name = "floatdrag-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = Pointer(CGPoint(x: 500, y: 400))
        let (owner, source) = try dragOwner(defaults, pointer: pointer)
        let composer = try #require(owner.panels["composer"])
        let quota = try #require(owner.panels["quota"])
        let composerBefore = composer.frame
        let quotaBefore = quota.frame

        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        pointer.point = CGPoint(x: 580, y: 450)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "move"], source: source)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "end"], source: source)
        #expect(!owner.floatingDrag.active)
        let moved = composer.frame
        #expect(moved.origin == CGPoint(x: composerBefore.minX + 80, y: composerBefore.minY + 50))
        #expect(quota.frame == quotaBefore.offsetBy(dx: 80, dy: 50), "同组额度条一起走")
        #expect(owner.placements["composer"]?.rect.cgRect == moved, "摆法记住")
        #expect(owner.placements["quota"]?.rect.cgRect == quota.frame)
        owner.teardown()

        let (reopened, _) = try dragOwner(defaults, pointer: pointer, seed: false)
        defer { reopened.teardown() }
        #expect(reopened.placements["composer"]?.rect.cgRect == moved, "重开照上次摆法")
        #expect(reopened.panels["composer"]?.frame == moved)
    }

    @Test("不是本面板的网页、编辑模式下，拖动命令一律不理")
    func dragIgnoresForeignSourceAndEditing() throws {
        let name = "floatdrag-ignore-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = Pointer(CGPoint(x: 500, y: 400))
        let (owner, source) = try dragOwner(defaults, pointer: pointer)
        defer { owner.teardown() }
        let composer = try #require(owner.panels["composer"])
        let before = composer.frame

        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: WKWebView())
        #expect(!owner.floatingDrag.active)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: try #require(owner.web))
        #expect(!owner.floatingDrag.active)
        owner.editing = true
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        #expect(!owner.floatingDrag.active)
        owner.editing = false
        owner.receive(["id": "quota", "command": "floatDrag", "phase": "start"], source: source)
        #expect(!owner.floatingDrag.active)
        pointer.point = CGPoint(x: 580, y: 450)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "move"], source: source)
        #expect(composer.frame == before, "没 start 过的 move 不动面板")
    }

    @Test("真网页：输入框和纸飞机上按下不拖，空白处拖走面板；钉住后点别处仍展开，取消后缩回（设 FLOATPIN_SHOTS_DIR 才截图）")
    func livePopupDragsOnlyBlankArea() async throws {
        let shots = ProcessInfo.processInfo.environment["FLOATPIN_SHOTS_DIR"]
            .flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0, isDirectory: true) }
        if let shots { try FileManager.default.createDirectory(at: shots, withIntermediateDirectories: true) }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false",
        ])
        var table: [String: [String: Any]] = [:]
        for i in 0..<2 {
            table["m\(i)"] = ["name": "舰长\(i)", "role": "captain", "main": i == 0, "backend": "iterm", "vendor": "claude"]
        }
        try JSONSerialization.data(withJSONObject: table).write(to: env.fleetTable)
        let suite = "floatpin-live-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let screens = pinScreens()
        let mouse = Pointer(CGPoint(x: 600, y: 450))
        let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens }, pointer: { mouse.point })
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        client.modules.drawer = drawer
        drawer.freeEdge = { [weak client] in client?.modules.edgeController(for: $0) }
        drawer.dockActivity = { [weak client] in client?.modules.updateEdgeActivity() }
        drawer.dockAction = { [weak client] action, fields in
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        let activate = FloatingAppActivation.performActivate
        FloatingAppActivation.performActivate = {}
        defer {
            FloatingAppActivation.performActivate = activate
            drawer.teardown()
            feed.stop()
            client.modules.load(reset: true)
            client.teardown()
        }
        var loaded = false
        client.onPageLoaded = { loaded = true }
        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)
        func until(_ predicate: () async throws -> Bool) async throws -> Bool {
            for _ in 0..<120 {
                if try await predicate() { return true }
                try await Task.sleep(for: .milliseconds(50))
            }
            return false
        }
        try #require(try await until { loaded })
        client.setMoveMode(true, language: "zh")
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'m0',name:'舰长0'});true")
        try #require(try await until {
            try await web.evaluateJavaScript("document.querySelector('[data-module=composer]').getBoundingClientRect().width > 1") as? Bool == true
        })
        // 移动模式里把输入框把手合成拖出主窗，拆成桌面浮块（照 ModuleWindowsTests 的做法）
        _ = try await web.evaluateJavaScript("""
            const h=document.querySelector('[data-module=composer]');
            h.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:7,clientX:60,clientY:60}));
            for (const t of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(t,{pointerId:7,clientX:innerWidth+40,clientY:60}));
            true
            """)
        try #require(try await until { client.modules.panels["composer"]?.isVisible == true })
        let composer = try #require(client.modules.panels["composer"])
        let input = try #require(composer.moduleView as? WKWebView)
        client.setMoveMode(false, language: "zh")
        // 拆出来时落在右屏边、贴着边；清掉贴边，挪到测试屏上半区、离真实指针远一点，等布局稳住
        client.modules.screenEdge.reset()
        let pointer = NSEvent.mouseLocation
        composer.setFrame(
            CGRect(x: pointer.x < 500 ? 520 : 30, y: 480, width: composer.frame.width, height: composer.frame.height), display: true)
        // 等布局稳：连续 6 次（每次 50ms）框都没变才算稳；最多等 6 秒，别用固定长睡眠凑。
        // 76 组并行时网页异步测高可能晚到，只等一次 50ms 不变会把改高前的框当起点。
        let calmNeeded = 6
        var settled = composer.frame
        var calm = 0
        for _ in 0..<120 {
            try await Task.sleep(for: .milliseconds(50))
            if composer.frame == settled { calm += 1 } else { settled = composer.frame; calm = 0 }
            if calm == calmNeeded { break }
        }
        let before = composer.frame
        mouse.point = CGPoint(x: before.midX, y: before.midY)
        func shot(_ name: String, _ windows: [NSWindow]) {
            guard let shots else { return }
            let visible = windows.filter { $0.isVisible && $0.windowNumber > 0 }
            #expect(!visible.isEmpty, "截图前窗要在屏上：\(windows.map { "\($0.isVisible)/\($0.windowNumber)" })")
            let url = shots.appendingPathComponent(name)
            PreviewCapture.captureOwnWindowsComposite(visible, to: url)
            #expect(FileManager.default.fileExists(atPath: url.path), "screencapture 没出文件：\(name)")
        }
        shot("01-drag-before.png", [composer])
        // 输入框、纸飞机上按下：不拖。抬起前查一次、抬开后再查一次，两头都没进拖动才算。
        _ = try await input.evaluateJavaScript("""
            (() => {
              const fire = (el, type, x, y) => (el || document).dispatchEvent(new PointerEvent(type, {bubbles:true, button:0, pointerId:9, clientX:x, clientY:y, screenX:x, screenY:y, isPrimary:true}));
              for (const sel of ['textarea', '.send-btn']) {
                const el = document.querySelector(sel); if (!el) continue;
                const r = el.getBoundingClientRect();
                fire(el, 'pointerdown', r.left + 3, r.top + 3);
              }
              return true;
            })()
            """)
        try await Task.sleep(for: .milliseconds(50))
        #expect(!client.modules.floatingDrag.active, "输入框、纸飞机上按下：抬起前没进入拖动")
        _ = try await input.evaluateJavaScript("""
            (() => {
              const fire = (type, x, y) => document.dispatchEvent(new PointerEvent(type, {bubbles:true, button:0, pointerId:9, clientX:x, clientY:y, screenX:x, screenY:y, isPrimary:true}));
              for (const sel of ['textarea', '.send-btn']) {
                const el = document.querySelector(sel); if (!el) continue;
                const r = el.getBoundingClientRect();
                fire('pointermove', r.left + 40, r.top + 30);
                fire('pointerup', r.left + 40, r.top + 30);
              }
              return true;
            })()
            """)
        try await Task.sleep(for: .milliseconds(150))
        #expect(!client.modules.floatingDrag.active, "输入框、纸飞机上按下：抬开后没进入拖动")
        // 高允许被网页异步测高改（按上沿收 1 点）；左沿、上沿、宽不能动。
        #expect(composer.frame.minX == before.minX && composer.frame.maxY == before.maxY && composer.frame.width == before.width,
            "输入框、纸飞机上按下不拖：\(composer.frame) 对 \(before)")
        // 空白处按下拖
        func fire(_ script: String) async throws {
            _ = try await input.evaluateJavaScript("""
                (() => {
                  const body = document.body; const r = body.getBoundingClientRect();
                  const fire = (type, x, y) => (type === 'pointerdown' ? body : document).dispatchEvent(new PointerEvent(type, {bubbles:true, button:0, pointerId:9, clientX:x, clientY:y, screenX:x, screenY:y, isPrimary:true}));
                  \(script); return true;
                })()
                """)
        }
        // 起点取拖之前那一刻的框：网页异步测高改过高之后，拖动按改高后的位置走。
        // 位移＝现指针−按下时指针：按下前先把指针记成 grab，拖时从 grab 加位移。
        // 不能拿 start.midY 当基准：before 和 start 之间高变了的话 midY 差半个高差，位移就偏半点。
        let start = composer.frame
        let grab = mouse.point
        try await fire("fire('pointerdown', r.left + 3, r.top + 3); fire('pointermove', r.left + 23, r.top + 13)")
        try await Task.sleep(for: .milliseconds(100))
        #expect(client.modules.floatingDrag.active, "空白处按下拖：进入拖动")
        let dx: CGFloat = start.midX > 500 ? -120 : 120
        mouse.point = CGPoint(x: grab.x + dx, y: grab.y + 40)
        try await fire("fire('pointermove', r.left + 83, r.top + 53); fire('pointerup', r.left + 83, r.top + 53)")
        try await Task.sleep(for: .milliseconds(150))
        #expect(!client.modules.floatingDrag.active)
        // 按上沿算，高不参与比较（异步测高按上沿收）。
        #expect(composer.frame.minX == start.minX + dx && composer.frame.maxY == start.maxY + 40,
            "空白处拖：面板跟着走：\(composer.frame) 对 \(start)")
        shot("02-drag-after.png", [composer])
        // 钉住 → 点别处、失焦都仍展开
        client.modules.receive(["id": "status", "command": "floatPin", "pinned": true], source: web)
        #expect(client.modules.floatingPin.pinned)
        client.modules.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 40, y: 40), window: nil)
        client.modules.composerOrb.handleFocusLoss(resignedID: nil, deactivating: true)
        try await Task.sleep(for: .milliseconds(150))
        #expect(!client.modules.composerOrb.collapsed && composer.alphaValue == 1, "钉住后点别处、失焦都仍展开")
        shot("03-pinned-stays-open.png", [composer])
        // 取消钉住 → 立刻缩回圆图标
        client.modules.receive(["id": "status", "command": "floatPin", "pinned": false], source: web)
        try await Task.sleep(for: .milliseconds(400))
        #expect(client.modules.composerOrb.collapsed && composer.alphaValue == 0, "取消钉住立刻缩回")
        shot("04-unpinned-collapsed.png", [client.modules.composerOrb.panel].compactMap { $0 })
    }

    @Test("拖动中途隐藏、进编辑模式或重新按下拖动，状态都能干净收敛且不卡死后续拖动")
    func interruptedDragRecoversCleanly() throws {
        let name = "floatdrag-recover-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = Pointer(CGPoint(x: 500, y: 400))
        let (owner, source) = try dragOwner(defaults, pointer: pointer)
        defer { owner.teardown() }
        let composer = try #require(owner.panels["composer"])

        // 1) 拖动中途面板暂时隐藏，迟到的 end 仍须结清状态
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        #expect(owner.floatingDrag.active && composer.dragging)
        composer.alphaValue = 0
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "end"], source: source)
        #expect(!owner.floatingDrag.active && !composer.dragging, "隐藏后到达的 end 仍结清拖动状态")
        composer.alphaValue = 1

        // 2) 未收到 end 时进入编辑模式，自动取消残留拖动
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        #expect(owner.floatingDrag.active)
        owner.editing = true
        #expect(!owner.floatingDrag.active && !composer.dragging, "进编辑模式自动收尾残留拖动")
        owner.editing = false

        // 3) 丢了上一次 end 后再次按下 start，新一次拖动正常走通
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        pointer.point = CGPoint(x: 540, y: 420)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "move"], source: source)
        let midFrame = composer.frame
        pointer.point = CGPoint(x: 540, y: 420)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "start"], source: source)
        pointer.point = CGPoint(x: 570, y: 440)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "move"], source: source)
        owner.receive(["id": "composer", "command": "floatDrag", "phase": "end"], source: source)
        #expect(!owner.floatingDrag.active && !composer.dragging)
        #expect(composer.frame.origin == CGPoint(x: midFrame.minX + 30, y: midFrame.minY + 20), "新一轮拖动不再被旧 active 锁死")
    }

    @Test("图钉置顶时：附属成员栏、问题弹层、气泡、飞机层与详情弹层均保持在匹配或更高窗口层级")
    func pinnedSyncsDrawerAndDetailWindowLevels() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false",
        ])
        let name = "floatpin-levels-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let prefs = DisplayPreferences(defaults)
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: prefs)
        let owner = try pinOwner(defaults)
        owner.drawer = drawer
        drawer.dock(to: owner.panels["composer"])
        drawer.setDockDetail(WKWebView())
        drawer.setBubbleView(WKWebView())
        drawer.setPlaneView(WKWebView())
        defer {
            drawer.teardown()
            feed.stop()
            owner.teardown()
        }

        // 默认未置顶：面板与停靠栏为 restingLevel，纸飞机层压在 .floating 之上
        #expect(drawer.level == FloatingPin.restingLevel)
        #expect(drawer.dockDetailPanel?.level == FloatingPin.restingLevel)
        #expect(drawer.bubblePanel?.level == FloatingPin.restingLevel)
        #expect((drawer.planeOverlay?.level.rawValue ?? 0) > NSWindow.Level.floating.rawValue)

        // 钉住：停靠栏、问题层、气泡升到 pinnedLevel，详情层与纸飞机层严格高于置顶浮块
        owner.receive(["id": "status", "command": "floatPin", "pinned": true], source: try #require(owner.web))
        #expect(drawer.level == FloatingPin.pinnedLevel)
        #expect(drawer.dockDetailPanel?.level == FloatingPin.pinnedLevel)
        #expect(drawer.bubblePanel?.level == FloatingPin.pinnedLevel)
        #expect(owner.floatingPin.detailLevel.rawValue > FloatingPin.pinnedLevel.rawValue)
        #expect((drawer.planeOverlay?.level.rawValue ?? 0) > FloatingPin.pinnedLevel.rawValue)

        // 取消钉住：附属窗口回落到 restingLevel
        owner.receive(["id": "status", "command": "floatPin", "pinned": false], source: try #require(owner.web))
        #expect(drawer.level == FloatingPin.restingLevel)
        #expect(drawer.dockDetailPanel?.level == FloatingPin.restingLevel)
        #expect(drawer.bubblePanel?.level == FloatingPin.restingLevel)
    }

    @Test("外置输入框宽度尚未追上面板时，fitHeight 触发单次目标宽度重测通知")
    func mismatchedComposerWidthRequestsRemeasure() throws {
        let name = "floatfit-width-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = Pointer(CGPoint(x: 500, y: 400))
        let (owner, _) = try dragOwner(defaults, pointer: pointer)
        defer { owner.teardown() }
        var remeasuredWidth: Double?
        owner.invoke = { method, arg in
            if method == "remeasureComposer" { remeasuredWidth = arg as? Double }
        }
        let actualWidth = try #require(owner.panels["composer"]?.moduleView.bounds.width)
        owner.receive([
            "id": "composer",
            "command": "fitHeight",
            "height": CGFloat(180),
            "minimumHeight": CGFloat(90),
            "measuredWidth": actualWidth - 40,
        ], source: try #require(owner.web))
        #expect(remeasuredWidth == Double(actualWidth))
    }
}
