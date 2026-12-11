import AppKit
import FleetCore
import Testing
import WebKit

@testable import FleetApp

private func testScreens(external: Int) -> [RailDisplay] {
    let main = CGRect(x:0,y:0,width:1000,height:800)
    let builtIn = RailDisplay(frame:main,visible:main,id:"built-in")
    guard external != 0 else { return [builtIn] }
    let second = CGRect(x:external < 0 ? -1440 : main.maxX,y:0,width:1440,height:900)
    return [builtIn,RailDisplay(frame:second,visible:second,id:"external")]
}

/// Floating composer plus the quota strip glued underneath, away from every screen edge.
@MainActor
private func installFloatingComposer(
    _ owner: ModuleWindows, composer: ModulePanel, quota: ModulePanel, origin: CGPoint
) throws {
    let composerFrame = CGRect(x: origin.x, y: origin.y, width: 470, height: 130)
    let quotaFrame = CGRect(x: origin.x, y: origin.y - 28, width: 470, height: 28)
    let saved: [String: ModulePlacement] = [
        "composer": ModulePlacement(composerFrame, desktop: true, group: "g-orb-pos"),
        "quota": ModulePlacement(quotaFrame, desktop: true, group: "g-orb-pos"),
    ]
    let screens = owner.displayProvider()
    owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
    owner.install(composer, id: "composer", frame: composerFrame, name: "Message")
    owner.install(quota, id: "quota", frame: quotaFrame, name: "Quotas")
}

/// Park the collapsed orb just inside a screen edge, outside the 12-point snap zone.
@MainActor
private func parkOrb(_ owner: ModuleWindows, origin: CGPoint) throws -> CGRect {
    owner.composerOrb.dragOrb(to: origin)
    owner.composerOrb.finishOrbDrag(moved: true)
    #expect(owner.composerOrb.collapsed && owner.screenEdge.edge == nil)
    return try #require(owner.composerOrb.panel).frame
}

@Suite @MainActor
struct ModuleWindowsTests {
    /// Wake from the handle and accept the restored state as soon as the slide commits.
    /// A parallel test can resign the app and tuck the edge again; poke the handle once more.
    private func wakeEdge(_ edge: ComposerScreenEdge, ready: () -> Bool) async -> Bool {
        for _ in 0..<6 {
            if edge.tucked, let handle = edge.handle {
                edge.activity(at: CGPoint(x: handle.frame.midX, y: handle.frame.midY))
            }
            for _ in 0..<40 {
                if edge.slideSettled && !edge.tucked && ready() { return true }
                if edge.slideSettled && edge.tucked { break }
                try? await Task.sleep(for: .milliseconds(16))
            }
        }
        return edge.slideSettled && !edge.tucked && ready()
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["DOCKRAIL_TIME_DRAWER"] == "1"))
    func drawerExitMeasurements() async throws {
        let screens = testScreens(external:1)
        let name = "drawer-timing-" + UUID().uuidString
        let prefs = try #require(UserDefaults(suiteName:name))
        var point = CGPoint(x:950,y:460)
        let owner = ModuleWindows(defaults:prefs,displays:{screens},pointer:{point})
        defer { owner.teardown(); prefs.removePersistentDomain(forName:name) }
        owner.load()
        let panel = ModulePanel(view:NSView())
        owner.install(panel,id:"tokens",frame:CGRect(x:0,y:400,width:140,height:80),name:"tokens")
        panel.setFrameOrigin(CGPoint(x:0,y:400))
        let edge=owner.edgeController(for:"tokens")
        edge.landed()
        for trial in 0...22 {
            edge.restoreForLayout()
            point = CGPoint(x:panel.frame.midX,y:panel.frame.midY)
            edge.activity()
            let start = CACurrentMediaTime()
            point = CGPoint(x:trial == 21 ? 1400 : 850,y:440)
            if trial == 22 {
                NotificationCenter.default.post(name:NSApplication.didResignActiveNotification,object:NSApp)
            } else if trial == 0 { edge.activity() }
            let limit = trial == 0 ? 3.8 : 0.65
            while !edge.tucked && CACurrentMediaTime()-start < limit { try await Task.sleep(for:.milliseconds(5)) }
            #expect(edge.tucked && CACurrentMediaTime()-start <= 0.6)
            print("drawer-exit trial=\(trial) milliseconds=\(Int((CACurrentMediaTime()-start)*1000)) hidden=\(edge.tucked)")
        }
    }

    @Test(arguments:[-1,0,1]) func composerDockUsesOuterEdgesAndKeepsTheExactWidth(external: Int) {
        let screens = testScreens(external:external)
        for host in screens {
            for side: SeamDetector.Edge in [.left,.right,.top,.bottom] {
                var frame = CGRect(x:host.visible.midX-150,y:host.visible.midY-50,width:300,height:100)
                switch side {
                case .left: frame.origin.x = host.visible.minX
                case .right: frame.origin.x = host.visible.maxX-frame.width
                case .top: frame.origin.y = host.visible.maxY-frame.height
                case .bottom: frame.origin.y = host.visible.minY
                }
                let seam = external != 0 && ((side == .left && frame.minX == (external < 0 ? 0 : 1000))
                    || (side == .right && frame.maxX == (external < 0 ? 0 : 1000)))
                #expect(ComposerScreenEdge.attachment(frame,on:host,among:screens) == (seam ? nil : side))
                let rail = DockedMemberBar.frame(above:frame)
                #expect(rail.width == frame.width && rail.minX == frame.minX && rail.minY == frame.maxY)
            }
        }
    }

    @Test(arguments:[-1,0,1]) func separateModulesUseIndependentDrawersAndReserveHandleSlots(external:Int) async throws {
        let name = "dockrail-edges-" + UUID().uuidString
        let prefs = try #require(UserDefaults(suiteName:name))
        let screens = testScreens(external:external)
        let modules = ModuleWindows(defaults:prefs,displays:{ screens },pointer:{ CGPoint(x:510,y:30) })
        defer { modules.teardown(); prefs.removePersistentDomain(forName:name) }
        modules.load()
        let v = try #require(screens.last).visible
        let panels = ["tokens","quota"].map { id in
            let panel = ModulePanel(view:NSView())
            modules.install(panel,id:id,frame:CGRect(x:v.midX,y:v.midY,width:180,height:50),name:id)
            return panel
        }
        let right = external >= 0
        for panel in panels {
            panel.setFrameOrigin(CGPoint(x:right ? v.maxX-panel.frame.width : v.minX,y:v.midY))
            modules.edgeController(for:panel.moduleID).landed()
        }
        let a = modules.edgeController(for:"tokens"), b = modules.edgeController(for:"quota")
        #expect(a !== b && a.edge != nil && a.edge == b.edge)
        modules.editing = true
        try await Task.sleep(for:.seconds(3.2))
        #expect(!a.tucked && !b.tucked)
        modules.editing = false
        try await Task.sleep(for:.seconds(3.6))
        #expect(a.tucked && b.tucked)
        let first = try #require(a.handle), second = try #require(b.handle)
        #expect(first.isVisible && second.isVisible && !first.frame.intersects(second.frame))
        a.activity(at:CGPoint(x:first.frame.midX,y:first.frame.midY))
        // Wake commits on the next animation turn. A fixed 280ms sleep lets a parallel
        // test's app-resign notification tuck this edge again before the check.
        var woke = false
        for _ in 0..<40 {
            woke = !a.tucked && b.tucked && !first.isVisible && second.isVisible
                && panels[0].alphaValue == 1 && panels[1].alphaValue == 0
            if woke || (a.slideSettled && a.tucked) { break }
            try await Task.sleep(for: .milliseconds(16))
        }
        #expect(woke)
        fleetFeatures.edgeTuck.set(false,in:prefs)
        modules.applyMotionSettings()
        #expect(!a.hasIdleTask && !b.tucked && !second.isVisible && panels[1].alphaValue == 1)
    }

    @Test func joinedNonComposerModulesShareOneDrawerAndRestoreTheirSeam() async throws {
        let name = "dockrail-group-" + UUID().uuidString
        let prefs = try #require(UserDefaults(suiteName:name))
        let screens = testScreens(external:-1)
        let owner = ModuleWindows(defaults:prefs,displays:{ screens },pointer:{ CGPoint(x:300,y:100) })
        defer { owner.teardown(); prefs.removePersistentDomain(forName:name) }
        let left = try #require(screens.last).visible.minX
        var saved: [String:ModulePlacement] = [:]
        for (offset,key) in ["tokens","modelRow"].enumerated() {
            var entry = ModulePlacement(CGRect(x:left,y:240+48*CGFloat(offset),width:200,height:40),desktop:true,group:"test-group")
            entry.screenEdge = "left"; entry.tucked = true
            saved[key] = entry
        }
        owner.restoreTopologies([ScreenTopology.key(for:screens):try JSONEncoder().encode(saved)])
        for (id,entry) in saved { owner.install(ModulePanel(view:NSView()),id:id,frame:entry.rect.cgRect,name:id) }
        let edge = owner.edgeController(for:"tokens")
        #expect(edge === owner.edgeController(for:"modelRow"))
        for _ in 0..<100 where owner.panels.values.contains(where: { $0.alphaValue != 0 }) {
            try await Task.sleep(for:.milliseconds(20))
        }
        #expect(edge.tucked && owner.panels.values.allSatisfy { $0.alphaValue == 0 })
        #expect(edge.handle != nil)
        let restored = await wakeEdge(edge) {
            saved.allSatisfy { id, entry in
                owner.panels[id]?.frame == entry.rect.cgRect && owner.panels[id]?.alphaValue == 1
            }
        }
        #expect(restored)
    }

    @Test func memberColumnFollowsOnlyTouchingPanelsAlongItsEdge() {
        let composer = CGRect(x: 200, y: 300, width: 540, height: 186)
        let quota = CGRect(x: 200, y: 272, width: 540, height: 28)
        let extra = CGRect(x: 200, y: 250, width: 160, height: 22)
        let loose = CGRect(x: 200, y: 100, width: 540, height: 40)
        let above = CGRect(x: 200, y: 486, width: 540, height: 40)
        let stack = [extra, loose, above, quota]
        #expect(ModuleWindows.columnFrame(composer, neighbors: stack, side: .left)
                == CGRect(x: 200, y: 250, width: 540, height: 276))
        #expect(ModuleWindows.columnFrame(composer, neighbors: stack, side: .right)
                == composer.union(quota).union(above))
        #expect(ModuleWindows.columnFrame(composer, neighbors: [extra, loose], side: .left) == composer)
    }

    @Test func sidebarUsesMatchingLengthOnEverySide() {
        for height in [CGFloat(92), CGFloat(310)] {
            let input=CGRect(x:200,y:230,width:510,height:height)
            for side: SeamDetector.Edge in [.left,.right,.bottom,.top] {
                let bar=DockedMemberBar.frame(above:input,side:side)
                #expect(DockedMemberBar.side(at:CGPoint(x:bar.midX,y:bar.midY),around:input)==side)
                if side == .left || side == .right {
                    #expect(bar.height==height && bar.minY==input.minY)
                } else { #expect(bar.width==input.width && bar.minX==input.minX) }
            }
        }
    }

    @Test(arguments:[-1,0,1]) func missingDisplayMovesWholeGroupAndOldLayoutRepairsOnlyMove(external:Int) throws {
        // A layout saved on an external display, restored with and without it.
        let original = testScreens(external:external == 0 ? 1 : external)
        let screens = testScreens(external:external)
        let x: CGFloat = external < 0 ? -900 : 1800
        var input = ModulePlacement(CGRect(x:x,y:230,width:410,height:140),desktop:true,group:"joined")
        input.screenEdge = external < 0 ? "left" : "right"
        input.tucked = true
        let quota = ModulePlacement(CGRect(x:x,y:202,width:410,height:20),desktop:true,group:"joined")
        let move = ModulePlacement(CGRect(x:x+50,y:260,width:32,height:22),desktop:true)
        let name = "dockrail-upgrade-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName:name))
        defer { defaults.removePersistentDomain(forName:name) }
        defaults.set([ScreenTopology.key(for:original):try JSONEncoder().encode(["composer":input,"quota":quota,"move":move])],forKey:"fleet.modules.byTopology")
        let owner = ModuleWindows(defaults:defaults,displays:{ screens })
        defer { owner.teardown() }
        owner.load()
        #expect(Set(owner.placements.keys) == ["composer","quota"])
        let restored = try #require(owner.placements["composer"])
        let under = try #require(owner.placements["quota"])
        let available = try #require(screens.last).visible
        #expect(available.contains(restored.rect.cgRect) && available.contains(under.rect.cgRect))
        let expectedX: Double = external == 0 ? 590 : Double(x)
        #expect(restored.rect.x == expectedX)
        #expect(restored.rect.x == under.rect.x && restored.rect.y - under.rect.cgRect.maxY == 8)
        #expect(restored.tucked == true && restored.screenEdge == input.screenEdge && restored.group == under.group)
    }

    @Test func statusGroupedWithComposerSurvivesLoadAndStaysIntrinsicWidth() throws {
        let screens = testScreens(external: 0)
        let composer = ModulePlacement(CGRect(x: 200, y: 300, width: 460, height: 140), desktop: true, group: "g1")
        let quota = ModulePlacement(CGRect(x: 200, y: 272, width: 460, height: 28), desktop: true, group: "g1")
        let status = ModulePlacement(CGRect(x: 200, y: 440, width: 160, height: 24), desktop: true, group: "g1")
        let name = "composer-status-keep-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        defaults.set(
            [ScreenTopology.key(for: screens): try JSONEncoder().encode(["composer": composer, "quota": quota, "status": status])],
            forKey: "fleet.modules.byTopology"
        )
        let owner = ModuleWindows(defaults: defaults, displays: { screens })
        defer { owner.teardown() }
        owner.load()
        #expect(owner.placements["composer"]?.group == "g1")
        #expect(owner.placements["quota"]?.group == "g1")
        #expect(owner.placements["status"]?.group == "g1")
        let compPanel = ModulePanel(view: NSView())
        let quotaPanel = ModulePanel(view: NSView())
        let statusPanel = ModulePanel(view: NSView())
        owner.install(compPanel, id: "composer", frame: composer.rect.cgRect, name: "Message")
        owner.install(quotaPanel, id: "quota", frame: quota.rect.cgRect, name: "Quotas")
        owner.install(statusPanel, id: "status", frame: status.rect.cgRect, name: "Fleet status")
        #expect(abs(statusPanel.frame.width - 160) < 1)
        #expect(abs(quotaPanel.frame.width - 460) < 1)
    }

    @Test func tuckedComposerResizesSilentlyWithoutFlashingOrWaking() async throws {
        let screens = testScreens(external: 0)
        let name = "composer-tuck-silent-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 500, y: 400) })
        defer { owner.teardown() }
        var saved: [String: ModulePlacement] = [:]
        var comp = ModulePlacement(CGRect(x: 540, y: 300, width: 460, height: 120), desktop: true, group: "g-tuck")
        comp.screenEdge = "right"; comp.tucked = true
        var quota = ModulePlacement(CGRect(x: 540, y: 272, width: 460, height: 28), desktop: true, group: "g-tuck")
        quota.screenEdge = "right"; quota.tucked = true
        saved["composer"] = comp
        saved["quota"] = quota
        owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
        let composerPanel = ModulePanel(view: NSView())
        let quotaPanel = ModulePanel(view: NSView())
        owner.install(composerPanel, id: "composer", frame: comp.rect.cgRect, name: "Message")
        owner.install(quotaPanel, id: "quota", frame: quota.rect.cgRect, name: "Quotas")
        let edge = owner.screenEdge
        for _ in 0..<100 where composerPanel.alphaValue != 0 || quotaPanel.alphaValue != 0 {
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(edge.tucked)
        #expect(composerPanel.alphaValue == 0 && quotaPanel.alphaValue == 0)
        #expect(owner.shadow(of: "composer")?.alphaValue == 0)

        // Simulate 10 consecutive member switches changing composer height while tucked.
        for step in 0..<10 {
            let nextHeight: CGFloat = 110 + CGFloat((step % 4) * 18)
            owner.fitContent("composer", size: CGSize(width: 460, height: nextHeight))
            #expect(edge.tucked)
            #expect(composerPanel.alphaValue == 0 && quotaPanel.alphaValue == 0)
            #expect(composerPanel.ignoresMouseEvents && quotaPanel.ignoresMouseEvents)
            #expect(owner.shadow(of: "composer")?.alphaValue == 0)
        }

        // When woken up via the edge handle, the new height and flush quota seam appear intact.
        #expect(edge.handle != nil)
        let restored = await wakeEdge(edge) {
            !edge.tucked && composerPanel.alphaValue == 1 && quotaPanel.alphaValue == 1
        }
        #expect(restored)
        #expect(!edge.tucked)
        #expect(composerPanel.alphaValue == 1 && quotaPanel.alphaValue == 1)
        #expect(abs(composerPanel.frame.height - 128) < 1)
        #expect(abs(composerPanel.frame.minY - quotaPanel.frame.maxY) < 1)
        #expect(abs(composerPanel.frame.width - quotaPanel.frame.width) < 1)
    }

    @Test func composerAccessoryPreferencesRoundTripIndependently() throws {
        let suite = "dockrail-tests-" + UUID().uuidString
        let d = try #require(UserDefaults(suiteName:suite))
        defer { d.removePersistentDomain(forName:suite) }
        #expect(ComposerAccessory.allCases.allSatisfy { $0.visible(in:d) })
        ComposerAccessory.settings.set(false,in:d)
        let reopened = try #require(UserDefaults(suiteName:suite))
        #expect(!ComposerAccessory.settings.visible(in:reopened))
        #expect(ComposerAccessory.handoff.visible(in:reopened))
        #expect(!reopened.bool(forKey:DockedMemberBar.returnPreference))
    }
    @Test func growingTokenRateStaysInsideOriginalVisibleDisplay() {
        let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let visible = CGRect(x: 0, y: 40, width: 1000, height: 735)
        let display = RailDisplay(frame: screen, visible: visible, id: "main")
        let other = RailDisplay(frame: screen.offsetBy(dx: 1000, dy: 0), visible: visible.offsetBy(dx: 1000, dy: 0), id: "next")
        let short = CGRect(x: 916, y: 40, width: 84, height: 20)
        let long = CGRect(x: 916, y: 15, width: 210, height: 45)
        let result = ModuleLayout.visibleFrame(long, anchoredAt: short, screens: [display, other])
        #expect(result == CGRect(x: 790, y: 40, width: 210, height: 45))
        let oversized = CGRect(x: 1400, y: 780, width: 1900, height: 900)
        #expect(ModuleLayout.visibleFrame(oversized, anchoredAt: oversized, screens: [display]) == visible)
    }

    @Test func snapRequiresTouchingParallelSpan() {
        let screen = CGRect(x: 0, y: 0, width: 600, height: 500)
        let other = CGRect(x: 200, y: 100, width: 120, height: 70)
        let touching = CGRect(x: 201, y: 176, width: 85, height: 40)
        let snap = ModuleLayout.snap(touching, against: ["other": other], screen: screen)
        #expect(snap.neighbor == "other" && snap.origin == CGPoint(x: 200, y: 178))
        let far = CGRect(x: 402, y: 176, width: 85, height: 40)
        #expect(ModuleLayout.snap(far, against: ["other": other], screen: screen).neighbor == nil)
        #expect(
            ModuleLayout.snap(CGRect(x: 5, y: 4, width: 80, height: 60), against: [:], screen: screen).origin == CGPoint(x: 8, y: 8))
    }

    @Test func statusBarSnapsWithinThreshold() {
        let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let threshold: CGFloat = 10
        let gap: CGFloat = 8
        let overlap: CGFloat = 12
        let bar = { (x: CGFloat, y: CGFloat) in CGRect(x: x, y: y, width: 260, height: 24) }
        let top = ModuleLayout.align(["status": bar(120, 765)], against: [:], screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        #expect(top.dy == 3 && top.neighbor == nil)
        let left = ModuleLayout.align(["status": bar(5, 400)], against: [:], screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        #expect(left.dx == 3 && left.neighbor == nil)
        let rightEdge = bar(1000 - gap - 260 + 4, 400)
        let right = ModuleLayout.align(["status": rightEdge], against: [:], screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        #expect(right.dx == -4 && right.neighbor == nil)
        let tokens = CGRect(x: 500, y: 360, width: 150, height: 40)
        let beside = bar(500 + 150 + gap - 4, 368)
        let side = ModuleLayout.align(["status": beside], against: ["tokens": tokens], screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        #expect(side.dx == 4 && side.neighbor == "tokens")
        let composer = CGRect(x: 180, y: 220, width: 460, height: 140)
        let above = bar(184, 220 + 140 + gap - 5)
        let over = ModuleLayout.align(["status": above], against: ["composer": composer], screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        #expect(over.dy == 5 && over.neighbor == "composer")
        let loose = ModuleLayout.align(
            ["status": bar(184, 220 + 140 + gap + 11)], against: ["composer": composer], screen: screen,
            threshold: threshold, gap: gap, overlap: overlap)
        #expect(loose.dy == 0 && loose.neighbor == nil)
    }

    @Test func dockQuestionsKeepOptionIdentityAndDisableUnreachableAskers() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path])
        try #"{"a":{"role":"captain","name":"Alpha","backend":"tmux"},"gone":{"role":"crew","name":"Gone","backend":"iterm"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let feed = FleetFeed(env:env)
        let questions = ["a","gone","absent"].map { key in
            ["qid": "matter:" + key, "question": "Which version?", "source": "matter", "asker_key": key,
             "options": ["First","Second"], "unanswered": true] as [String:Any]
        }
        feed.receiveBoard(try JSONSerialization.data(withJSONObject: ["questions":questions]))
        let rows = feed.dockQuestionRows()
        let active = try #require(rows.first { $0["id"] as? String == "matter:a" })
        #expect(active["member"] as? String == "a" && active["unavailable"] as? String == "")
        #expect((active["choices"] as? [[String:String]])?.map { $0["value"] } == ["0","1","other"])
        #expect(rows.first { $0["id"] as? String == "matter:gone" }?["unavailable"] as? String == "提题人的会话已关闭")
        let absent = try #require(rows.first { $0["id"] as? String == "matter:absent" })
        #expect(absent["member"] as? String == "" && absent["unavailable"] as? String != "")
    }

    @Test func detachedComposerKeepsDraftAndTargetsSelectedMemberWithClientOrderedOut() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let tmux = ProcessInfo.processInfo.environment["FLEET_MODULE_TEST_TMUX"]
        let socket = root.appendingPathComponent("sock").path
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let scripts = tmux == nil ? root : repo.appendingPathComponent("scripts")
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": scripts.path,
            "FLEET_TMUX": tmux ?? "/usr/bin/false", "FLEET_TMUX_SOCKET": socket,
        ])
        func isolatedTmux(_ args: [String]) throws -> String {
            let process = Process()
            let pipe = Pipe()
            process.executableURL = URL(fileURLWithPath: try #require(tmux))
            process.arguments = ["-S", socket, "-f", "/dev/null"] + args
            process.standardOutput = pipe
            try process.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            return String(decoding: data, as: UTF8.self)
        }
        if tmux != nil {
            _ = try isolatedTmux([
                "new-session", "-d", "-s", "b", "/usr/bin/python3",
                scripts.appendingPathComponent("tmux/demo-agent.py").path,
            ])
        }
        defer { if tmux != nil { _ = try? isolatedTmux(["kill-server"]) } }
        try
            #"{"a":{"name":"Alpha","backend":"tmux","role":"crew"},"b":{"name":"Beta","backend":"tmux","role":"crew"},"s":{"name":"Secretary","role":"secretary","backend":"tmux"},"cloud":{"name":"Cloud demo","role":"crew","backend":"codex-desktop","agent_session":"\#(UUID().uuidString.lowercased())","execution_location":"cloud"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        // Capture the real bridge's send arguments without dialing any terminal.
        try "printf '%s\\n' \"$@\" > \"$FLEET_HOME/sent\"\necho DELIVERED\n".write(
            to: root.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)
        let suite = "module-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let window = ClientWindow(env: env, moduleDefaults: defaults)
        defer {
            window.modules.load(reset: true)
            window.teardown()
        }
        var pageLoaded = false
        window.onPageLoaded = { pageLoaded = true }
        window.orderFrontRegardless()
        let web = try #require(window.bridge.webView)
        // Ordering the client out retains its data model while the independent panel accepts input.
        func until(_ predicate: () async throws -> Bool) async throws -> Bool {
            for _ in 0..<120 {
                if try await predicate() { return true }
                try await Task.sleep(for: .milliseconds(50))
            }
            return false
        }
        try #require(try await until { pageLoaded })
        window.setMoveMode(true, language: "en")
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'a',name:'Alpha'})")
        try #require(try await until {
            try await web.evaluateJavaScript("""
                document.body.classList.contains('editing-modules') &&
                !document.querySelector('#memberPane').hidden &&
                document.querySelector('[data-module=composer]').getBoundingClientRect().width > 1
                """) as? Bool == true
        })
        _ = try await web.evaluateJavaScript(
            """
            const input=FleetModules.find('memberInput'); input.value='unfinished'; input.dispatchEvent(new Event('input'));
            const h=document.querySelector('[data-module=composer]');
            h.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:3,clientX:60,clientY:60}));
            for (const type of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(type,{pointerId:3,clientX:innerWidth+35,clientY:60}));
            """)
        try #require(try await until { window.modules.panels["composer"] != nil })
        let panel = try #require(window.modules.panels["composer"])
        let view = try #require(panel.moduleView as? WKWebView)
        #expect(
            try await view.evaluateJavaScript("document.querySelector('textarea').value") as? String == "unfinished")
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'b',name:'Beta'})")
        window.setMoveMode(false, language: "en")
        window.close()
        #expect(panel.isVisible && !window.isVisible)
        let label =
            try await view.evaluateJavaScript("document.querySelector('textarea').placeholder") as? String
        #expect(label?.contains("Beta") == true)
        _ = try await view.evaluateJavaScript(
            """
            const input=document.querySelector('textarea');
            input.value='module receipt'; input.dispatchEvent(new Event('input',{bubbles:true}));
            document.querySelector('#memberSend').click();
            """)
        if tmux != nil {
            try #require(
                try await until {
                    (try isolatedTmux(["capture-pane", "-p", "-t", "=b:"])).contains("收到：module receipt")
                })
            try #require(
                try await until { (try? String(contentsOf: env.ownerChat, encoding: .utf8))?.contains("Beta") == true })
            print("Detached composer delivered to isolated tmux b and received its echo")
        } else {
            let sent = root.appendingPathComponent("sent")
            try #require(try await until { FileManager.default.fileExists(atPath: sent.path) })
            let args = try String(contentsOf: sent, encoding: .utf8).components(separatedBy: "\n")
            #expect(args.contains("b") && args.contains("module receipt") && !args.contains("a"))
        }
        if tmux == nil {
            // Exercise both WebKit documents with a registered asker and a closed session.
            // A supplement must leave both users' normal drafts intact and close the answered card.
            let drawer = MemberDrawer(env:env,feed:FleetFeed(env:env))
            window.modules.drawer = drawer
            drawer.dock(to:panel)
            defer { drawer.teardown() }
            window.bridge.supplementQuestion = { id, key in
                guard id == "review-1", key == "a" else { return nil }
                return PendingQuestion(qid:id,stem:"Review batch?",options:[],askerKey:key)
            }
            _ = try await web.evaluateJavaScript("""
                FleetClient.dockQuestionRows([
                  {id:'review-1',member:'a',who:'Alpha',title:'Review batch?',choices:[{value:'1',title:'Yes'}],unavailable:''},
                  {id:'review-2',member:'s',who:'Secretary',title:'Closed session',choices:[],unavailable:'提题人的会话已关闭'}
                ]);
                true
                """)
            _ = try await view.evaluateJavaScript("""
                input.value='draft for Beta';input.dispatchEvent(new Event('input'));
                const openQuestions=()=>document.querySelector('.dock-question-open').click();openQuestions();true
                """)
            try #require(try await until { drawer.dockDetailPanel?.isVisible == true })
            let questions = try #require(drawer.dockDetailPanel?.contentView as? WKWebView)
            let addNote = "document.querySelector('[data-question=review-1] .supplement').click();true"
            #expect(try await questions.evaluateJavaScript("""
                document.querySelector('[data-question=review-2] .supplement').disabled &&
                document.body.textContent.includes('提题人的会话已关闭')
                """) as? Bool == true)
            _ = try await web.evaluateJavaScript("Fleet.setFeatures({...Fleet.state.features, supplement:false});true")
            #expect(try await questions.evaluateJavaScript("!document.querySelector('.supplement') && !document.querySelector('.opts button').disabled") as? Bool == true)
            _ = try await web.evaluateJavaScript("Fleet.setFeatures({...Fleet.state.features, supplement:true});true")
            _ = try await questions.evaluateJavaScript(addNote)
            _ = try await view.evaluateJavaScript("input.value='paused note';true")
            _ = try await web.evaluateJavaScript("Fleet.setFeatures({...Fleet.state.features, supplement:false});true")
            #expect(try await view.evaluateJavaScript("input.value") as? String == "draft for Beta")
            _ = try await web.evaluateJavaScript("Fleet.setFeatures({...Fleet.state.features, supplement:true});true")
            _ = try await view.evaluateJavaScript("openQuestions();true")
            _ = try await questions.evaluateJavaScript(addNote)
            // Alpha's half-typed draft stays. Replacing the box stores that text as the note, and resuming appends it.
            #expect(try await view.evaluateJavaScript("input.value") as? String == "unfinishedpaused note")
            #expect(try await view.evaluateJavaScript("input.placeholder") as? String == "补充给 Alpha…")
            #expect(try await view.evaluateJavaScript("document.querySelector('.supplement-ref span').textContent") as? String == "补充给 Alpha · Review batch?（review-1）")
            let sendLog = root.appendingPathComponent("sent")
            let beforeCancel = try Data(contentsOf:sendLog)
            _ = try await view.evaluateJavaScript("""
                input.value='cancel this';input.dispatchEvent(new Event('input'));
                input.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));true
                """)
            #expect(try Data(contentsOf:sendLog) == beforeCancel)
            #expect(try await view.evaluateJavaScript("input.value") as? String == "draft for Beta")
            _ = try await view.evaluateJavaScript("openQuestions();true")
            _ = try await questions.evaluateJavaScript(addNote)
            _ = try await view.evaluateJavaScript("""
                input.value='include the log';input.dispatchEvent(new Event('input'));
                input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));true
                """)
            let returned = try await until { try await view.evaluateJavaScript("input.placeholder.includes('Beta') && input.value==='draft for Beta'") as? Bool == true }
            try #require(returned)
            let args = try String(contentsOf:sendLog,encoding:.utf8).components(separatedBy:"\n")
            #expect(args.contains("a") && args.contains("关于你提的『Review batch?』（review-1）：include the log"))
            #expect(try await questions.evaluateJavaScript("!document.querySelector('[data-question=review-1]') && document.querySelectorAll('[data-question]').length===1") as? Bool == true)
            #expect(try await view.evaluateJavaScript("document.querySelector('.dock-question-open').textContent.trim()") as? String == "1 题等你定")
            let journal = try String(contentsOf:root.appendingPathComponent("matters/owner.jsonl"),encoding:.utf8)
            let records = try journal.split(separator:"\n").compactMap { try JSONSerialization.jsonObject(with:Data($0.utf8)) as? [String:Any] }
            let answers = records.filter { $0["kind"] as? String == "answer" }
            #expect(answers.count == 1 && answers[0]["text"] as? String == "include the log")
            #expect(answers.first?["message"] as? String == "【负责人答】Review batch? → include the log")
            _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'a',name:'Alpha'});true")
            #expect(try await view.evaluateJavaScript("input.value") as? String == "unfinished")
            try """
                import json, os, sys
                from pathlib import Path
                Path(os.environ["FLEET_HOME"], "cloud-args").write_text(json.dumps(sys.argv[1:]))
                print("DELIVERED")
                """.write(to: root.appendingPathComponent("send-desktop.py"), atomically:true, encoding:.utf8)
            _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'a',name:'Alpha'});true")
            _ = try await view.evaluateJavaScript("""
                (()=>{const data=new DataTransfer();data.items.add(new File(['fixture'],'private-fixture.txt'));
                const e=new Event('drop',{bubbles:true,cancelable:true});Object.defineProperty(e,'dataTransfer',{value:data});
                document.querySelector('.composer-well').dispatchEvent(e);return true})()
                """)
            try #require(try await until { try await view.evaluateJavaScript("!!document.querySelector('.attach-chip:not(.saving)')") as? Bool == true })
            _ = try await view.evaluateJavaScript("input.value='typed only';input.dispatchEvent(new Event('input'));true")
            _ = try await web.evaluateJavaScript("FleetClient.dockAction({action:'pick',key:'cloud'});true")
            try #require(try await until { window.modules.detail?.isVisible == true })
            let confirm = try #require(window.modules.detail?.moduleView as? WKWebView)
            #expect(try await confirm.evaluateJavaScript("document.querySelector('dialog[open] [data-message]').textContent") as? String == "typed only")
            #expect(!FileManager.default.fileExists(atPath:root.appendingPathComponent("cloud-args").path))
            _ = try await confirm.evaluateJavaScript("document.querySelector('button[value=send]').click();true")
            try #require(try await until { FileManager.default.fileExists(atPath:root.appendingPathComponent("cloud-args").path) })
            let arguments=try JSONDecoder().decode([String].self,from:Data(contentsOf:root.appendingPathComponent("cloud-args")))
            #expect(arguments.count == 5 && arguments[2] == "typed only" && arguments.last == "--confirm-cloud")
            #expect(!arguments.joined().contains("private-fixture"))
            // Use the production WK handlers with the client still ordered out.
            // A failed redirected send must return Alpha's draft, leaving Beta's untouched.
            _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'b',name:'Beta'});true")
            _ = try await view.evaluateJavaScript("input.value='Beta saved';input.dispatchEvent(new Event('input'));true")
            _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'a',name:'Alpha'});true")
            _ = try await view.evaluateJavaScript("input.value='Alpha redirect';input.dispatchEvent(new Event('input'));true")
            try "echo FAILED; exit 1\n".write(to: root.appendingPathComponent("send-to-tmux.sh"),atomically:true,encoding:.utf8)
            _ = try await web.evaluateJavaScript("FleetClient.dockAction({action:'pick',key:'b'});true")
            #expect(try await view.evaluateJavaScript("input.value") as? String == "Beta saved")
            try #require(try await until {
                try await web.evaluateJavaScript("FleetModules.find('memberNote').textContent.includes('失败') || FleetModules.find('memberNote').textContent.includes('failed')") as? Bool == true
            })
            _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'a',name:'Alpha'});true")
            #expect(try await view.evaluateJavaScript("input.value") as? String == "Alpha redirect")
            _ = try await view.evaluateJavaScript("input.value='';input.dispatchEvent(new Event('input'));true")
            _ = try await web.evaluateJavaScript("FleetClient.dockAction({action:'pick',key:'b'});true")
            #expect(try await view.evaluateJavaScript("input.value") as? String == "Beta saved")
            #expect(!window.isVisible)
        }
        // A new client in locked mode should reopen its independent panel at the exact saved frame.
        let stored = window.modules.placements["composer"]
        try #require(stored?.desktop == true)
        window.teardown()
        let reopened = ClientWindow(env: env, moduleDefaults: defaults)
        defer { reopened.teardown() }
        try #require(try await until { reopened.modules.panels["composer"] != nil })
        let savedFrame = try #require(stored?.rect.cgRect)
        let reopenedFrame = try #require(reopened.modules.placements["composer"]?.rect.cgRect)
        #expect(reopenedFrame.minX == savedFrame.minX && reopenedFrame.width == savedFrame.width)
        #expect(reopenedFrame.maxY == savedFrame.maxY) // The row count follows the current recipient.
        let recovered = try #require(reopened.modules.panels["composer"])
        reopened.setMoveMode(true, language: "en")
        reopened.orderFrontRegardless()
        let point = CGPoint(x: reopened.frame.midX, y: reopened.frame.midY)
        recovered.startDrag?(false)
        recovered.endDrag?(point, false)
        try #require(try await until { reopened.modules.panels["composer"] == nil })
        #expect(reopened.modules.placements["composer"]?.desktop == false)
        reopened.modules.load(reset: true)
        #expect(reopened.modules.placements.isEmpty)
        #expect(
            try await reopened.bridge.webView?.evaluateJavaScript(
                "!!document.querySelector('#memberPane #memberInput')") as? Bool == true)
    }

    @Test func switchingTenMembersInSidebarNeverFlashesTuckedFloatingComposer() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false",
        ])
        var table: [String: [String: Any]] = [:]
        for i in 0..<10 {
            table["m\(i)"] = [
                "name": "舰长\(i)", "role": i == 0 ? "secretary" : "captain",
                "main": i == 1, "backend": "iterm", "vendor": i % 2 == 0 ? "claude" : "codex",
            ]
        }
        try JSONSerialization.data(withJSONObject: table).write(to: env.fleetTable)
        let suite = "tuck-switch-10-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let screens = testScreens(external: 0)
        let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens })
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed)
        client.modules.drawer = drawer
        drawer.freeEdge = { [weak client] in client?.modules.edgeController(for: $0) }
        drawer.dockActivity = { [weak client] in client?.modules.updateEdgeActivity() }
        drawer.dockAction = { [weak client] action, fields in
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        defer {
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
        _ = try await web.evaluateJavaScript("""
            const h=document.querySelector('[data-module=composer]');
            h.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:7,clientX:60,clientY:60}));
            for (const t of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(t,{pointerId:7,clientX:innerWidth+40,clientY:60}));
            true
            """)
        try #require(try await until { client.modules.panels["composer"] != nil })
        let composer = try #require(client.modules.panels["composer"])
        let inputWeb = try #require(composer.moduleView as? WKWebView)
        client.setMoveMode(false, language: "zh")
        // Park flush at the right edge of the test screen and tuck.
        let v = try #require(screens.first).visible
        composer.setFrame(CGRect(x: v.maxX - 460, y: 300, width: 460, height: composer.frame.height), display: true)
        client.modules.screenEdge.landed()
        _ = try await inputWeb.evaluateJavaScript("document.querySelector('textarea')?.blur();true")
        client.modules.screenEdge.escape()
        try #require(try await until { client.modules.screenEdge.tucked && composer.alphaValue == 0 })

        // Click 10 different members in the main window sidebar with varying drafts and heights.
        for i in 0..<10 {
            let draftLines = Array(repeating: "第\(i)位成员草稿行", count: (i % 4) + 1).joined(separator: "\\n")
            _ = try await web.evaluateJavaScript("""
                (() => {
                  FleetClient.openMember({key:'m\(i)',name:'舰长\(i)'});
                  const box = FleetModules.find('memberInput');
                  if (box) { box.value = '\(draftLines)'; box.dispatchEvent(new Event('input', {bubbles:false})); }
                  return true;
                })()
                """)
            for _ in 0..<8 {
                try await Task.sleep(for: .milliseconds(25))
                #expect(client.modules.screenEdge.tucked)
                #expect(composer.alphaValue == 0)
                #expect(!drawer.isVisible)
                #expect(client.modules.shadow(of: "composer")?.alphaValue ?? 0 == 0)
            }
        }
        let finalPlaceholder = try await inputWeb.evaluateJavaScript("document.querySelector('textarea').placeholder") as? String
        #expect(finalPlaceholder?.contains("舰长9") == true)
    }

    @Test func centerFloatingComposerCollapsesToOrbExpandsClampedAndSnapsToEdge() throws {
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        let name = "composer-orb-geometry-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 500, y: 400) })
        defer { owner.teardown() }

        let comp = ModulePanel(view: NSView())
        let quota = ModulePanel(view: NSView())
        let saved: [String: ModulePlacement] = [
            "composer": ModulePlacement(CGRect(x: 260, y: 340, width: 470, height: 130), desktop: true, group: "g-orb"),
            "quota": ModulePlacement(CGRect(x: 260, y: 312, width: 470, height: 28), desktop: true, group: "g-orb"),
        ]
        owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
        owner.install(comp, id: "composer", frame: saved["composer"]!.rect.cgRect, name: "Message")
        owner.install(quota, id: "quota", frame: saved["quota"]!.rect.cgRect, name: "Quotas")
        #expect(owner.screenEdge.edge == nil)
        #expect(!owner.composerOrb.collapsed)

        // Clicking outside collapses immediately into a 48x48 centered orb.
        owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 20, y: 20), window: nil)
        #expect(owner.composerOrb.collapsed)
        #expect(comp.alphaValue == 0 && quota.alphaValue == 0)
        let orb = try #require(owner.composerOrb.panel)
        #expect(orb.isVisible && orb.frame.size == CGSize(width: ComposerOrb.diameter, height: ComposerOrb.diameter))

        // Resizing silently while collapsed never flashes or wakes the composer.
        owner.fitContent("composer", size: CGSize(width: 470, height: 150))
        #expect(owner.composerOrb.collapsed && comp.alphaValue == 0 && quota.alphaValue == 0)

        // Dragging orb near the top-right corner (outside 12pt snap zone) and expanding clamps fully inside visible screen.
        owner.composerOrb.dragOrb(to: CGPoint(x: visible.maxX - 90, y: visible.maxY - 90))
        owner.composerOrb.finishOrbDrag(moved: true)
        #expect(owner.composerOrb.collapsed && owner.screenEdge.edge == nil)
        owner.composerOrb.expand(focus: false, animated: false)
        #expect(!owner.composerOrb.collapsed && !orb.isVisible)
        #expect(comp.alphaValue == 1 && quota.alphaValue == 1)
        let expandedUnion = comp.frame.union(quota.frame)
        #expect(visible.contains(expandedUnion))
        #expect(abs(comp.frame.minY - quota.frame.maxY) < 1)

        // Collapse again, then drag orb flush to the right screen edge -> hands off to ComposerScreenEdge!
        owner.composerOrb.collapse(animated: false)
        #expect(owner.composerOrb.collapsed)
        owner.composerOrb.dragOrb(to: CGPoint(x: visible.maxX - ComposerOrb.diameter, y: 360))
        owner.composerOrb.finishOrbDrag(moved: true)
        #expect(!owner.composerOrb.collapsed && !orb.isVisible)
        #expect(owner.screenEdge.edge == .right)
        #expect(abs(comp.frame.maxX - visible.maxX) < 1)
        #expect(abs(quota.frame.maxX - visible.maxX) < 1)
        #expect(abs(comp.frame.minY - quota.frame.maxY) < 1)

        // Once edge-docked, clicking outside does NOT re-enter orb mode (screen-edge behavior takes over).
        owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 20, y: 20), window: nil)
        #expect(!owner.composerOrb.collapsed)
        _ = saved
    }

    @Test(arguments: ["report", "matters"]) func composingInSiblingPanelKeepsGroupOpen(id: String) throws {
        let screens = testScreens(external: 0)
        let name = "sibling-editor-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens })
        defer { owner.teardown() }
        let editor = NSTextView(), opener = WKWebView()
        owner.web = opener
        let rect = CGRect(x: 260, y: 340, width: 470, height: 130)
        let saved = ["composer": ModulePlacement(rect, desktop: true, group: "edit"),
                     id: ModulePlacement(rect.offsetBy(dx: 0, dy: 130), desktop: true, group: "edit")]
        owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
        owner.install(ModulePanel(view: NSView()), id: "composer", frame: rect, name: "Message")
        let sibling = ModulePanel(view: editor)
        owner.install(sibling, id: id, frame: rect.offsetBy(dx: 0, dy: 130), name: id)
        owner.receive(["id":id, "command":"moduleFocus", "typing":true], source: opener)
        #expect(owner.protectsEditor(in: id, key: true))
        #expect(!owner.protectsEditor(in: id, key: false))
        #expect(!owner.protectsEditor(in: "composer", key: true))
        owner.receive(["id":id, "command":"moduleFocus", "typing":false], source: opener)
        #expect(!owner.protectsEditor(in: id, key: true))
        try #require(sibling.makeFirstResponder(editor))
        editor.setMarkedText("候", selectedRange: NSRange(location: 1, length: 0),
                             replacementRange: NSRange(location: NSNotFound, length: 0))
        owner.composerOrb.handleOutsideClick(screenPoint: .zero, window: nil)
        #expect(!owner.composerOrb.collapsed)
        let outside = NSWindow(contentRect: .zero, styleMask: .titled, backing: .buffered, defer: false)
        owner.composerOrb.handleOutsideClick(screenPoint: .zero, window: outside)
        #expect(!owner.composerOrb.collapsed)
        owner.composerOrb.handleFocusLoss(resignedID: ObjectIdentifier(sibling), deactivating: true)
        #expect(!owner.composerOrb.collapsed)
        editor.unmarkText()
        owner.composerOrb.handleOutsideClick(screenPoint: .zero, window: nil)
        #expect(owner.composerOrb.collapsed)
    }

    @Test func orbParkedAtBottomReturnsThereAfterClampedExpand() throws {
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        let name = "orb-bottom-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        defer { owner.teardown() }
        let comp = ModulePanel(view: NSView())
        let quota = ModulePanel(view: NSView())
        try installFloatingComposer(owner, composer: comp, quota: quota, origin: CGPoint(x: 260, y: 340))

        owner.composerOrb.collapse(animated: false)
        let parked = try parkOrb(owner, origin: CGPoint(x: 400, y: visible.minY + 20))
        owner.composerOrb.expand(focus: false, animated: false)
        let expandedUnion = comp.frame.union(quota.frame)
        #expect(visible.contains(expandedUnion))
        // The assembly is taller than the room under the orb, so the expanded composer is pushed up.
        #expect(comp.frame.midY > parked.midY + 20)

        owner.composerOrb.collapse(animated: false)
        let returned = try #require(owner.composerOrb.panel).frame
        #expect(abs(returned.minX - parked.minX) < 1)
        #expect(abs(returned.minY - parked.minY) < 1)
    }

    @Test func orbFollowsComposerDraggedWhileExpanded() throws {
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        let name = "orb-drag-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        defer { owner.teardown() }
        let comp = ModulePanel(view: NSView())
        let quota = ModulePanel(view: NSView())
        try installFloatingComposer(owner, composer: comp, quota: quota, origin: CGPoint(x: 260, y: 340))

        owner.composerOrb.collapse(animated: false)
        let parked = try parkOrb(owner, origin: CGPoint(x: 400, y: visible.minY + 20))
        owner.composerOrb.expand(focus: false, animated: false)
        comp.startDrag?(false)
        comp.drag?(CGPoint(x: 180, y: 260))
        comp.endDrag?(CGPoint(x: comp.frame.midX, y: comp.frame.midY), false)
        #expect(hypot(comp.frame.minX - 260, comp.frame.minY - 340) > 80)

        let dragged = comp.frame
        owner.teardown()

        let reopened = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        defer { reopened.teardown() }
        reopened.load()
        let savedComposer = try #require(reopened.placements["composer"]).rect.cgRect
        let savedQuota = try #require(reopened.placements["quota"]).rect.cgRect
        let comp2 = ModulePanel(view: NSView())
        let quota2 = ModulePanel(view: NSView())
        reopened.install(comp2, id: "composer", frame: savedComposer, name: "Message")
        reopened.install(quota2, id: "quota", frame: savedQuota, name: "Quotas")
        reopened.composerOrb.collapse(animated: false)
        let returned = try #require(reopened.composerOrb.panel).frame
        #expect(abs(returned.midX - dragged.midX) < 1.5)
        #expect(abs(returned.midY - dragged.midY) < 1.5)
        #expect(abs(returned.minY - parked.minY) > 40)
    }

    @Test func orbDropSurvivesRelaunchAndFollowsItsDisplay() throws {
        var screens = testScreens(external: 1)
        let external = screens[1]
        let name = "orb-reopen-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        let comp = ModulePanel(view: NSView())
        let quota = ModulePanel(view: NSView())
        try installFloatingComposer(owner, composer: comp, quota: quota, origin: CGPoint(x: 1200, y: 420))
        owner.composerOrb.collapse(animated: false)
        let parked = try parkOrb(owner, origin: CGPoint(x: 1500, y: external.visible.minY + 20))
        owner.teardown()

        let reopened = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        reopened.load()
        let savedComposer = try #require(reopened.placements["composer"]).rect.cgRect
        let savedQuota = try #require(reopened.placements["quota"]).rect.cgRect
        let comp2 = ModulePanel(view: NSView())
        let quota2 = ModulePanel(view: NSView())
        reopened.install(comp2, id: "composer", frame: savedComposer, name: "Message")
        reopened.install(quota2, id: "quota", frame: savedQuota, name: "Quotas")
        #expect(abs(comp2.frame.midY - parked.midY) > 20)
        reopened.composerOrb.collapse(animated: false)
        let restored = try #require(reopened.composerOrb.panel).frame
        #expect(abs(restored.minX - parked.minX) < 1)
        #expect(abs(restored.minY - parked.minY) < 1)
        reopened.teardown()

        let moved = RailDisplay(
            frame: external.frame.offsetBy(dx: 320, dy: 160),
            visible: external.visible.offsetBy(dx: 320, dy: 160),
            id: external.id
        )
        screens = [screens[0], moved]
        let followed = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        followed.load()
        let movedComposer = try #require(followed.placements["composer"]).rect.cgRect
        let movedQuota = try #require(followed.placements["quota"]).rect.cgRect
        let comp3 = ModulePanel(view: NSView())
        let quota3 = ModulePanel(view: NSView())
        followed.install(comp3, id: "composer", frame: movedComposer, name: "Message")
        followed.install(quota3, id: "quota", frame: movedQuota, name: "Quotas")
        followed.composerOrb.collapse(animated: false)
        let followedOrb = try #require(followed.composerOrb.panel).frame
        let expectedX = moved.visible.minX + (parked.minX - external.visible.minX)
        let expectedY = moved.visible.minY + (parked.minY - external.visible.minY)
        #expect(abs(followedOrb.minX - expectedX) < 1)
        #expect(abs(followedOrb.minY - expectedY) < 1)
        followed.teardown()

        let kept = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        defer { kept.teardown() }
        kept.load()
        let keptComposer = try #require(kept.placements["composer"]).rect.cgRect
        let keptQuota = try #require(kept.placements["quota"]).rect.cgRect
        let comp4 = ModulePanel(view: NSView())
        let quota4 = ModulePanel(view: NSView())
        kept.install(comp4, id: "composer", frame: keptComposer, name: "Message")
        kept.install(quota4, id: "quota", frame: keptQuota, name: "Quotas")
        kept.composerOrb.collapse(animated: false)
        let keptOrb = try #require(kept.composerOrb.panel).frame
        #expect(abs(keptOrb.minX - expectedX) < 1)
        #expect(abs(keptOrb.minY - expectedY) < 1)
    }

    @Test func detachedPanelsAndComposerAcceptDirectKeyboardInputWithoutKeyRefusal() throws {
        // Every interactive detached module (including usage detail, remote, matters, member, composer)
        // must be key-capable with becomesKeyOnlyIfNeeded == false so first-click typing works immediately
        // and AppKit never refuses makeKeyWindow.
        for id in ["composer", "dialog", "usage", "report", "terminal", "member", "matters", "board", "remote"] {
            let panel = ModulePanel(view: NSView())
            panel.moduleID = id
            #expect(panel.canBecomeKey, "Module \(id) must allow key focus")
            #expect(!panel.becomesKeyOnlyIfNeeded, "Module \(id) must accept direct keyboard focus on first click")
        }
        // Toolbar/display badges stay non-intrusive until needed, yet can still receive focus safely when requested.
        for id in ["quota", "tokens", "status", "team", "tree"] {
            let panel = ModulePanel(view: NSView())
            panel.moduleID = id
            #expect(panel.canBecomeKey)
            #expect(panel.becomesKeyOnlyIfNeeded)
        }
        // Non-key glass/overlay panels must never request key focus on click and must safely no-op makeKey().
        let orbPanel = ComposerOrbPanel(size: ComposerOrb.diameter)
        #expect(!orbPanel.canBecomeKey && orbPanel.becomesKeyOnlyIfNeeded)
        orbPanel.makeKey()
        let banner = MoveModeBannerPanel(language: "zh", hostScreen: nil, onExit: {}, onReset: {})
        #expect(!banner.canBecomeKey && banner.becomesKeyOnlyIfNeeded)
        banner.makeKey()

        // First-run intro window uses compact height (~380pt) instead of 560pt half-blank shell.
        let intro = FirstRunController(startAt: .intro)
        #expect((intro.window.contentView?.bounds.height ?? 0) <= 400)
        intro.window.orderOut(nil)
    }

    @Test func openingQuestionsWakesTuckedEdgeAndCollapsedOrbComposer() async throws {
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        let name = "composer-questions-wake-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        defer { owner.teardown() }

        let comp = ModulePanel(view: NSView())
        let quota = ModulePanel(view: NSView())
        let saved: [String: ModulePlacement] = [
            "composer": ModulePlacement(CGRect(x: 260, y: 340, width: 470, height: 130), desktop: true, group: "g-q"),
            "quota": ModulePlacement(CGRect(x: 260, y: 312, width: 470, height: 28), desktop: true, group: "g-q"),
        ]
        owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
        owner.install(comp, id: "composer", frame: saved["composer"]!.rect.cgRect, name: "Message")
        owner.install(quota, id: "quota", frame: saved["quota"]!.rect.cgRect, name: "Quotas")

        // 1. Collapsed into centered orb -> opening questions expands the composer first.
        owner.composerOrb.collapse(animated: false)
        #expect(owner.composerOrb.collapsed && comp.alphaValue == 0)
        owner.wakeComposerForDock()
        #expect(!owner.composerOrb.collapsed && comp.alphaValue == 1 && quota.alphaValue == 1)

        // 2. Tucked at screen edge -> opening questions wakes the composer back onto screen first.
        comp.setFrameOrigin(CGPoint(x: visible.maxX - comp.frame.width, y: 340))
        quota.setFrameOrigin(CGPoint(x: visible.maxX - quota.frame.width, y: 312))
        owner.screenEdge.landed()
        #expect(owner.screenEdge.edge == .right)
        owner.screenEdge.escape()
        #expect(owner.screenEdge.tucked)
        owner.wakeComposerForDock()
        #expect(!owner.screenEdge.tucked)
        try await Task.sleep(for: .milliseconds(320))
        #expect(comp.alphaValue == 1 && visible.contains(comp.frame))
    }

    @Test func questionTimestampFormatsFractionalUTCAndModuleLanguagePropagatesToPanels() throws {
        // : ISO-8601 UTC with fractional seconds must convert to local HH:mm instead of raw UTC string.
        let sg = try #require(TimeZone(identifier: "Asia/Singapore"))
        var utcCal = Calendar(identifier: .gregorian)
        utcCal.timeZone = try #require(TimeZone(secondsFromGMT: 0))
        let asked = try #require(utcCal.date(from: DateComponents(year: 2020, month: 3, day: 14, hour: 13, minute: 33, second: 40)))
        let sameDayNow = asked.addingTimeInterval(3600)
        let nextDayNow = asked.addingTimeInterval(12 * 3600)
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime]
        let plainISO = iso.string(from: asked)
        let fracISO = plainISO.replacingOccurrences(of: "Z", with: ".420Z")
        #expect(FleetFeed.formatAskedAt(fracISO, now: sameDayNow, timeZone: sg) == "21:33")
        #expect(FleetFeed.formatAskedAt(plainISO, now: sameDayNow, timeZone: sg) == "21:33")
        #expect(FleetFeed.formatAskedAt(fracISO, now: nextDayNow, timeZone: sg) == "03-14 21:33")

        // : Switching ModuleWindows.language updates already-installed panels immediately.
        let screens = testScreens(external: 0)
        let name = "module-lang-sync-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { .zero })
        defer { owner.teardown() }
        let comp = ModulePanel(view: NSView())
        owner.install(comp, id: "composer", frame: CGRect(x: 200, y: 200, width: 460, height: 120), name: "输入框")
        owner.language = "en"
        #expect(comp.language == "en")
        owner.language = "zh"
        #expect(comp.language == "zh")
    }

    @Test func filePickerOpensFiveConsecutiveTimesSurvivesCancelAndGuardsFloatingComposer() async throws {
        let screens = testScreens(external: 0)
        let visible = screens[0].visible
        let name = "file-picker-ui24-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let pointer = CGPoint(x: 100, y: 100)
        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { pointer })
        defer { owner.teardown() }

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let web = FirstClickWebView(frame: CGRect(x: 0, y: 0, width: 460, height: 140), configuration: config)
        web.uiDelegate = owner
        owner.web = web
        let comp = ModulePanel(view: web)
        owner.install(comp, id: "composer", frame: CGRect(x: 260, y: 340, width: 460, height: 140), name: "Message")

        let nav = TestNavDelegate()
        web.navigationDelegate = nav
        web.loadHTMLString("""
        <html><body>
          <button id="fileBtn" type="button">File</button>
          <input id="fileIn" type="file" hidden>
          <button id="imgBtn" type="button">Img</button>
          <input id="imgIn" type="file" accept="image/*" hidden>
          <script>
            window.picked = [];
            for (const [bId, iId] of [['fileBtn', 'fileIn'], ['imgBtn', 'imgIn']]) {
              const btn = document.getElementById(bId);
              const inp = document.getElementById(iId);
              btn.addEventListener('click', () => {
                inp.value = '';
                inp.click();
              });
              inp.addEventListener('change', () => {
                window.picked.push(Array.from(inp.files || []).map(f => f.name));
              });
            }
          </script>
        </body></html>
        """, baseURL: nil)
        let loadDeadline = ContinuousClock.now + .seconds(8)
        while !nav.loaded && ContinuousClock.now < loadDeadline {
            try await Task.sleep(for: .milliseconds(25))
        }
        try #require(nav.loaded, "WebKit page did not finish loading within 8 s: \(nav.diagnosis)")

        let tempFile = FileManager.default.temporaryDirectory.appendingPathComponent("ui24-\(UUID().uuidString).txt")
        try Data("hello".utf8).write(to: tempFile)
        defer { try? FileManager.default.removeItem(at: tempFile) }

        var requests: [ModuleWindows.FilePickerRequest] = []
        var pendingFinish: (@MainActor ([URL]?) -> Void)?
        var dismissedCount = 0
        owner.presentOpenPanel = { request, finish in
            requests.append(request)
            pendingFinish = finish
            return {
                dismissedCount += 1
            }
        }

        // 1. Five consecutive clicks (mix of file & image, cancel & pick) must open every single time.
        for round in 0..<5 {
            let isImage = round % 2 == 1
            owner.receive(["id": "composer", "command": "prepareFilePick", "imagesOnly": isImage], source: web)
            let btn = isImage ? "imgBtn" : "fileBtn"
            _ = try await web.evaluateJavaScript("document.getElementById('\(btn)').click(); true")
            let wait = ContinuousClock.now + .seconds(3)
            while requests.count <= round && ContinuousClock.now < wait {
                try await Task.sleep(for: .milliseconds(20))
            }
            try #require(requests.count == round + 1)
            #expect(requests[round].imagesOnly == isImage)
            #expect(owner.openPanelActive)

            // While picker is open, losing focus or clicking outside must NOT collapse centered composer into orb.
            owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 10, y: 10), window: nil)
            owner.composerOrb.handleFocusLoss(resignedID: ObjectIdentifier(comp), deactivating: true)
            #expect(!owner.composerOrb.collapsed && comp.alphaValue == 1)

            // Alternate cancel (nil) and choosing a real file.
            let chosen: [URL]? = (round == 4) ? [tempFile] : nil
            pendingFinish?(chosen)
            pendingFinish = nil
            #expect(!owner.openPanelActive)
        }
        try await Task.sleep(for: .milliseconds(120))
        let picked = try await web.evaluateJavaScript("window.picked") as? [[String]]
        #expect(picked == [[tempFile.lastPathComponent]])

        // 2. If a stale picker is still open and user clicks Upload again, prepareFilePick cancels it cleanly
        //    so WebKit's open-panel gate unlocks and the next picker opens immediately.
        owner.receive(["id": "composer", "command": "prepareFilePick", "imagesOnly": false], source: web)
        _ = try await web.evaluateJavaScript("document.getElementById('fileBtn').click(); true")
        let waitStale = ContinuousClock.now + .seconds(3)
        while requests.count < 6 && ContinuousClock.now < waitStale {
            try await Task.sleep(for: .milliseconds(20))
        }
        try #require(requests.count == 6 && owner.openPanelActive)
        owner.receive(["id": "composer", "command": "prepareFilePick", "imagesOnly": true], source: web)
        #expect(dismissedCount == 1 && !owner.openPanelActive)
        _ = try await web.evaluateJavaScript("document.getElementById('imgBtn').click(); true")
        let waitReopen = ContinuousClock.now + .seconds(3)
        while requests.count < 7 && ContinuousClock.now < waitReopen {
            try await Task.sleep(for: .milliseconds(20))
        }
        try #require(requests.count == 7 && requests[6].imagesOnly)
        pendingFinish?(nil)
        pendingFinish = nil

        // 3. Collapsed orb -> triggering file picker expands composer first and keeps it open while picking.
        owner.composerOrb.collapse(animated: false)
        #expect(owner.composerOrb.collapsed && comp.alphaValue == 0)
        owner.receive(["id": "composer", "command": "prepareFilePick", "imagesOnly": false], source: web)
        #expect(!owner.composerOrb.collapsed && comp.alphaValue == 1)
        _ = try await web.evaluateJavaScript("document.getElementById('fileBtn').click(); true")
        let waitOrb = ContinuousClock.now + .seconds(3)
        while requests.count < 8 && ContinuousClock.now < waitOrb {
            try await Task.sleep(for: .milliseconds(20))
        }
        try #require(requests.count == 8 && owner.openPanelActive)
        pendingFinish?(nil)
        pendingFinish = nil

        // 4. Edge-tucked composer -> triggering file picker wakes composer and resists escape/tuck while active.
        comp.setFrameOrigin(CGPoint(x: visible.maxX - comp.frame.width, y: 340))
        owner.screenEdge.landed()
        #expect(owner.screenEdge.edge == .right)
        owner.screenEdge.escape()
        #expect(owner.screenEdge.tucked)
        owner.receive(["id": "composer", "command": "prepareFilePick", "imagesOnly": false], source: web)
        #expect(!owner.screenEdge.tucked)
        _ = try await web.evaluateJavaScript("document.getElementById('fileBtn').click(); true")
        let waitEdge = ContinuousClock.now + .seconds(3)
        while requests.count < 9 && ContinuousClock.now < waitEdge {
            try await Task.sleep(for: .milliseconds(20))
        }
        try #require(requests.count == 9 && owner.openPanelActive)
        owner.screenEdge.escape()
        #expect(!owner.screenEdge.tucked)
        pendingFinish?(nil)
        pendingFinish = nil
        #expect(!owner.openPanelActive)
    }

    @Test func clientComposerButtonsTriggerFileAndImagePickersFiveTimesAndKeepPasteWorking() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("ui24-client-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
        ])
        try Data(#"{"crew-a":{"backend":"tmux","name":"演示舰员","role":"crew","vendor":"Codex"}}"#.utf8)
            .write(to: env.fleetTable)

        let suite = "ui24-client-suite-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let screens = testScreens(external: 0)
        let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens })
        defer { client.teardown() }

        let loadedDeadline = ContinuousClock.now + .seconds(8)
        while !client.bridge.pageLoaded && ContinuousClock.now < loadedDeadline {
            try await Task.sleep(for: .milliseconds(40))
        }
        try #require(client.bridge.pageLoaded)
        let web = try #require(client.bridge.webView)

        let sampleFile = root.appendingPathComponent("report-sample.txt")
        try Data("batch4-file-ok".utf8).write(to: sampleFile)
        // Minimal valid 1x1 PNG
        let pngBase64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        let sampleImage = root.appendingPathComponent("shot-sample.png")
        try Data(base64Encoded: pngBase64)!.write(to: sampleImage)

        var seen: [ModuleWindows.FilePickerRequest] = []
        client.modules.presentOpenPanel = { request, finish in
            seen.append(request)
            let round = seen.count
            Task { @MainActor in
                switch round {
                case 2: finish([sampleFile])
                case 4: finish([sampleImage])
                default: finish(nil)
                }
            }
            return {}
        }

        // Open member pane and click file/image buttons 5 consecutive times (cancel, pick file, cancel, pick img, cancel).
        client.selectChat(key: "crew-a", name: "演示舰员")
        try await Task.sleep(for: .milliseconds(150))
        let sequence = ["memberFileBtn", "memberFileBtn", "memberImgBtn", "memberImgBtn", "memberFileBtn"]
        for (idx, btnID) in sequence.enumerated() {
            _ = try await web.evaluateJavaScript("window.FleetModules.find('\(btnID)')?.click(); true")
            let wait = ContinuousClock.now + .seconds(3)
            while (seen.count <= idx || client.modules.openPanelActive) && ContinuousClock.now < wait {
                try await Task.sleep(for: .milliseconds(25))
            }
            try #require(seen.count == idx + 1)
            // Give WebKit a brief beat to deliver the previous completion to WebContent.
            try await Task.sleep(for: .milliseconds(30))
        }
        #expect(seen.map(\.imagesOnly) == [false, false, true, true, false])

        // Also verify clicking while a prior picker is still open cancels the old picker and reopens cleanly.
        var staleDismissed = false
        var reopenedRequest: ModuleWindows.FilePickerRequest?
        client.modules.presentOpenPanel = { request, finish in
            if !staleDismissed {
                return {
                    staleDismissed = true
                }
            }
            reopenedRequest = request
            Task { @MainActor in finish(nil) }
            return {}
        }
        _ = try await web.evaluateJavaScript("window.FleetModules.find('memberFileBtn')?.click(); true")
        let waitStaleOpen = ContinuousClock.now + .seconds(3)
        while !client.modules.openPanelActive && ContinuousClock.now < waitStaleOpen {
            try await Task.sleep(for: .milliseconds(25))
        }
        try #require(client.modules.openPanelActive)
        _ = try await web.evaluateJavaScript("window.FleetModules.find('memberImgBtn')?.click(); true")
        let waitStaleReopen = ContinuousClock.now + .seconds(3)
        while reopenedRequest == nil && ContinuousClock.now < waitStaleReopen {
            try await Task.sleep(for: .milliseconds(25))
        }
        try #require(staleDismissed && reopenedRequest?.imagesOnly == true)

        // Wait for both picked attachments to finish saving through native saveAttachment bridge.
        let saveDeadline = ContinuousClock.now + .seconds(5)
        var chipNames: [String] = []
        while ContinuousClock.now < saveDeadline {
            chipNames = (try? await web.evaluateJavaScript(
                "[...window.FleetModules.find('memberComposer').querySelectorAll('.attach-chip:not(.saving):not(.failed) .attach-name')].map(el => el.textContent)"
            )) as? [String] ?? []
            if chipNames.count >= 2 { break }
            try await Task.sleep(for: .milliseconds(40))
        }
        #expect(chipNames == ["report-sample.txt", "shot-sample.png"])

        // Verify paste path still works without regression.
        let pasteCount = try await web.evaluateJavaScript("""
        (() => {
          const dt = new DataTransfer();
          dt.items.add(new File(['pasted'], 'pasted-note.txt', { type: 'text/plain' }));
          return window.FleetAttach.filesFrom(dt).map(f => f.name);
        })()
        """) as? [String]
        #expect(pasteCount == ["pasted-note.txt"])
    }

    @Test func dockMemberBarStaysVisibleOnTopWithDetailAndFollowsComposerHideAndReturn() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("dock-member-follow-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false",
        ])
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        let suite = "dock-member-follow-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 20, y: 20) })
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: DisplayPreferences(defaults))
        owner.drawer = drawer
        drawer.freeEdge = { [weak owner] in owner?.edgeController(for: $0) }
        drawer.dockActivity = { [weak owner] in owner?.updateEdgeActivity() }
        drawer.isComposerAssemblyWindow = { [weak owner] win in owner?.isComposerAssemblyWindow(win) == true }
        drawer.show()
        defer {
            drawer.teardown()
            feed.stop()
            owner.teardown()
        }

        let comp = ModulePanel(view: NSView())
        let status = ModulePanel(view: NSView())
        let member = ModulePanel(view: NSView())
        owner.install(comp, id: "composer", frame: CGRect(x: 240, y: 180, width: 480, height: 114), name: "Message")
        owner.install(status, id: "status", frame: CGRect(x: 240, y: 120, width: 220, height: 24), name: "Status")
        owner.install(member, id: "member", frame: CGRect(x: 780, y: 200, width: 420, height: 360), name: "Chat")
        let detailWeb = WKWebView(frame: .zero)
        drawer.setDockDetail(detailWeb)
        drawer.setDockSide(.top)
        drawer.receiveDock(["mode": "members", "membersVisible": true])

        let compBefore = comp.frame
        let statusBefore = status.frame
        let memberBefore = member.frame
        let drawerBefore = drawer.frame
        #expect(drawer.isVisible)
        #expect(!drawer.dockExpanded, "persistent member bar alone must not block edge auto-tuck")

        // Opening conversation detail while member bar is on top must keep member bar visible & unmoved and stack detail above it.
        drawer.receiveDock(["mode": "conversation", "membersVisible": true, "height": CGFloat(240)])
        #expect(drawer.isVisible, "top member bar must stay visible when conversation detail opens")
        #expect(drawer.frame == drawerBefore)
        #expect(comp.frame == compBefore)
        #expect(status.frame == statusBefore)
        #expect(member.frame == memberBefore)
        let detail = try #require(drawer.dockDetailPanel)
        #expect(detail.isVisible)
        #expect(detail.frame.minY >= drawer.frame.maxY - 0.5, "conversation detail must sit above top member bar without covering it")

        func until(_ predicate: () -> Bool) async throws -> Bool {
            for _ in 0..<60 {
                if predicate() { return true }
                try await Task.sleep(for: .milliseconds(30))
            }
            return predicate()
        }

        // Closing conversation detail leaves top member bar intact.
        drawer.receiveDock(["mode": "members", "membersVisible": true])
        #expect(!detail.isVisible)
        #expect(drawer.isVisible)
        #expect(drawer.frame == drawerBefore)

        // User setting disabling member bar hides it, and re-enabling brings it back.
        ComposerAccessory.members.set(false, in: defaults)
        owner.syncAccessories()
        #expect(try await until { !drawer.isVisible }, "disabling members accessory must still hide member bar")
        ComposerAccessory.members.set(true, in: defaults)
        owner.syncAccessories()
        #expect(try await until { drawer.isVisible && drawer.alphaValue > 0.99 }, "re-enabling members accessory must restore member bar")

        // Centered composer collapses to orb -> member bar hides with composer; expands -> member bar returns.
        owner.composerOrb.collapse(animated: false)
        #expect(owner.composerOrb.collapsed)
        #expect(!drawer.isVisible, "member bar must hide when composer collapses to orb")
        owner.composerOrb.expand(focus: false, animated: false)
        #expect(!owner.composerOrb.collapsed)
        #expect(drawer.isVisible && drawer.alphaValue > 0.99, "member bar must return when composer expands from orb")

        // Edge-docked composer tucks -> member bar hides with composer; wakes -> member bar returns.
        comp.setFrameOrigin(CGPoint(x: visible.maxX - comp.frame.width, y: 180))
        owner.screenEdge.landed()
        #expect(owner.screenEdge.edge == .right)
        owner.screenEdge.escape()
        #expect(owner.screenEdge.tucked)
        #expect(try await until { !drawer.isVisible }, "member bar must hide when composer tucks to screen edge")
        owner.screenEdge.wake()
        #expect(try await until { !owner.screenEdge.tucked && drawer.isVisible && drawer.alphaValue > 0.99 }, "member bar must return when composer wakes from screen edge")
    }

    @Test func detachedStatusSnapsAndJoinsComposerAtIntrinsicWidthAndFollowsLifecycle() throws {
        let (owner, defaults, screens) = try statusSnapOwner()
        defer { owner.teardown(); defaults.removePersistentDomain(forName: defaultsSuite(defaults)) }
        let composer = ModulePanel(view: NSView())
        let tokens = ModulePanel(view: NSView())
        let status = ModulePanel(view: NSView())
        owner.install(composer, id: "composer", frame: CGRect(x: 180, y: 220, width: 460, height: 140), name: "Message")
        owner.install(tokens, id: "tokens", frame: CGRect(x: 40, y: 80, width: 150, height: 40), name: "Tokens")
        owner.install(status, id: "status", frame: CGRect(x: 300, y: 400, width: 260, height: 24), name: "Fleet status")
        for panel in [composer, tokens, status] { panel.joinMotion = false }
        #expect(composer.isVisible && tokens.isVisible && status.isVisible)

        let screen = try #require(screens.first).visible
        move(status, to: CGPoint(x: 300, y: screen.maxY - 8 - 24 - 3))
        let topped = try #require(owner.placements["status"]).rect.cgRect
        #expect(abs(topped.maxY - screen.maxY) < 1.5)
        #expect(owner.placements["status"]?.screenEdge == "top")

        let composerFrame = composer.frame
        owner.editing = true
        move(status, to: CGPoint(x: composerFrame.midX - 130, y: composerFrame.maxY + 8 - 5))
        let group = try #require(owner.placements["composer"]?.group)
        #expect(owner.placements["status"]?.group == group)
        #expect(abs(status.frame.width - 260) < 1)
        #expect(abs(status.frame.midX - composer.frame.midX) < 1.5)
        #expect(owner.joint(between: "composer", "status") != nil)
        owner.editing = false
        #expect(abs(status.frame.minY - composer.frame.maxY) < 1)
        #expect(abs(status.frame.width - 260) < 1)

        // Follows orb collapse and expand at intrinsic width.
        owner.composerOrb.collapse(animated: false)
        #expect(owner.composerOrb.collapsed && composer.alphaValue == 0 && status.alphaValue == 0)
        owner.composerOrb.expand(focus: false, animated: false)
        #expect(!owner.composerOrb.collapsed && composer.alphaValue == 1 && status.alphaValue == 1)
        #expect(abs(status.frame.width - 260) < 1)
        #expect(abs(status.frame.minY - composer.frame.maxY) < 1)

        // Multi-line draft growth from bottom lifts status and clearing returns it cleanly.
        owner.fitContent("composer", size: CGSize(width: 460, height: 190), fromBottom: true)
        #expect(abs(status.frame.minY - (composerFrame.minY + 190)) < 1)
        #expect(abs(status.frame.width - 260) < 1)
        #expect(owner.placements["status"]?.group == group)
        owner.fitContent("composer", size: CGSize(width: 460, height: 140), fromBottom: true)
        #expect(abs(status.frame.minY - composerFrame.maxY) < 1)
        #expect(owner.placements["status"]?.group == group)

        // Peeling status away detaches it cleanly.
        status.startDrag?(true)
        status.drag?(CGPoint(x: 160, y: 120))
        status.endDrag?(CGPoint(x: 4, y: 4), false)
        #expect(owner.placements["status"]?.group == nil)

        let tokenFrame = tokens.frame
        move(status, to: CGPoint(x: tokenFrame.maxX + 8 - 4, y: tokenFrame.minY + 8))
        let beside = try #require(owner.placements["status"]).rect.cgRect
        #expect(abs(beside.minX - (tokenFrame.maxX + 8)) < 1.5)
        #expect(owner.placements["status"]?.group != nil && owner.placements["status"]?.group == owner.placements["tokens"]?.group)
        #expect(owner.placements["composer"]?.group == nil)

        let remembered = beside
        owner.teardown()
        let again = ModuleWindows(defaults: defaults, displays: { screens })
        defer { again.teardown() }
        again.load()
        let restored = try #require(again.placements["status"]).rect.cgRect
        #expect(abs(restored.minX - remembered.minX) < 1.5 && abs(restored.minY - remembered.minY) < 1.5)
    }

    @Test func draggingComposerSnapsOntoStatusBidirectionally() throws {
        let (owner, defaults, _) = try statusSnapOwner()
        defer { owner.teardown(); defaults.removePersistentDomain(forName: defaultsSuite(defaults)) }
        let composer = ModulePanel(view: NSView())
        let status = ModulePanel(view: NSView())
        owner.install(composer, id: "composer", frame: CGRect(x: 200, y: 200, width: 460, height: 140), name: "Message")
        owner.install(status, id: "status", frame: CGRect(x: 200, y: 500, width: 240, height: 24), name: "Fleet status")
        composer.joinMotion = false
        status.joinMotion = false
        let proposed = CGPoint(x: 200, y: 500 - 8 - 140 + 5)
        move(composer, to: proposed)
        let group = try #require(owner.placements["composer"]?.group)
        #expect(owner.placements["status"]?.group == group)
        #expect(abs(status.frame.width - 240) < 1)
        #expect(abs(composer.frame.maxY - status.frame.minY) < 1)
    }

    @Test func compactCapsulesJoinComposerWithoutStretchingAndContainerDropsSnapCleanly() throws {
        let (owner, defaults, _) = try statusSnapOwner()
        defer { owner.teardown(); defaults.removePersistentDomain(forName: defaultsSuite(defaults)) }
        let composer = ModulePanel(view: NSView())
        let tokens = ModulePanel(view: NSView())
        let language = ModulePanel(view: NSView())
        let quotaCell = ModulePanel(view: NSView())
        let quotaStrip = ModulePanel(view: NSView())
        let board = ModulePanel(view: NSView())
        let modelRow = ModulePanel(view: NSView())
        owner.install(composer, id: "composer", frame: CGRect(x: 220, y: 220, width: 460, height: 140), name: "Message")
        owner.install(tokens, id: "tokens", frame: CGRect(x: 60, y: 420, width: 150, height: 40), name: "Tokens")
        owner.install(language, id: "language", frame: CGRect(x: 60, y: 480, width: 64, height: 28), name: "Language")
        owner.install(quotaCell, id: "quota-Claude", frame: CGRect(x: 60, y: 530, width: 112, height: 24), name: "Claude")
        owner.install(quotaStrip, id: "quota", frame: CGRect(x: 60, y: 120, width: 220, height: 28), name: "Quotas")
        owner.install(board, id: "board", frame: CGRect(x: 560, y: 420, width: 380, height: 300), name: "Overview")
        owner.install(modelRow, id: "modelRow", frame: CGRect(x: 60, y: 600, width: 200, height: 28), name: "Model")
        for panel in [composer, tokens, language, quotaCell, quotaStrip, board, modelRow] { panel.joinMotion = false }

        // : compact capsules keep intrinsic width when joining composer; full-width quota strip matches composer.
        move(tokens, to: CGPoint(x: composer.frame.minX, y: composer.frame.maxY + 8 - 4))
        move(quotaStrip, to: CGPoint(x: composer.frame.minX, y: composer.frame.minY - 28 - 8 + 4))
        move(language, to: CGPoint(x: composer.frame.maxX + 8 - 3, y: composer.frame.minY + 12))
        let compGroup = try #require(owner.placements["composer"]?.group)
        #expect(owner.placements["tokens"]?.group == compGroup)
        #expect(owner.placements["quota"]?.group == compGroup)
        #expect(owner.placements["language"]?.group == compGroup)
        #expect(abs(tokens.frame.width - 150) < 1)
        #expect(abs(language.frame.width - 64) < 1)
        #expect(abs(quotaStrip.frame.width - composer.frame.width) < 1)

        // : dropping modelRow inside detached composer embeds it back; dropping a capsule inside composer or board snaps to outer seam.
        modelRow.startDrag?(false)
        modelRow.drag?(CGPoint(x: composer.frame.midX - modelRow.frame.midX, y: composer.frame.midY - modelRow.frame.midY))
        modelRow.endDrag?(CGPoint(x: composer.frame.midX, y: composer.frame.midY), false)
        #expect(owner.placements["modelRow"] == nil)

        // Even if drag started overlapping composer, dropping quotaCell inside composer snaps outside instead of kicking home.
        quotaCell.setFrameOrigin(CGPoint(x: composer.frame.midX - 50, y: composer.frame.midY - 12))
        quotaCell.startDrag?(false)
        quotaCell.drag?(CGPoint(x: 6, y: 10))
        quotaCell.endDrag?(CGPoint(x: composer.frame.midX, y: composer.frame.maxY - 12), false)
        #expect(owner.placements["quota-Claude"]?.desktop == true)
        #expect(owner.placements["quota-Claude"]?.group == compGroup)
        #expect(abs(quotaCell.frame.width - 112) < 1)
        #expect(!quotaCell.frame.intersects(composer.frame.insetBy(dx: 1, dy: 1)))

        // Dropping quotaCell inside detached board snaps to board's outer seam and joins board's group.
        board.setFrame(CGRect(x: 560, y: 180, width: 380, height: 300), display: true)
        quotaCell.startDrag?(true)
        quotaCell.drag?(CGPoint(x: board.frame.midX - quotaCell.frame.midX, y: board.frame.maxY - 30 - quotaCell.frame.minY))
        quotaCell.endDrag?(CGPoint(x: board.frame.midX, y: board.frame.maxY - 20), false)
        let boardGroup = try #require(owner.placements["board"]?.group)
        #expect(owner.placements["quota-Claude"]?.group == boardGroup)
        #expect(abs(quotaCell.frame.minY - board.frame.maxY) <= 8.5)
    }

    @Test func nonComposerJoinedGroupCollapsesToOrbAndPushesNeighborsOnHeightChange() throws {
        let (owner, defaults, _) = try statusSnapOwner()
        defer { owner.teardown(); defaults.removePersistentDomain(forName: defaultsSuite(defaults)) }
        let matters = ModulePanel(view: NSView())
        let tokens = ModulePanel(view: NSView())
        owner.install(matters, id: "matters", frame: CGRect(x: 240, y: 200, width: 420, height: 300), name: "Matters")
        owner.install(tokens, id: "tokens", frame: CGRect(x: 240, y: 540, width: 150, height: 40), name: "Tokens")
        matters.joinMotion = false
        tokens.joinMotion = false

        move(tokens, to: CGPoint(x: matters.frame.minX, y: matters.frame.maxY + 8 - 3))
        let group = try #require(owner.placements["matters"]?.group)
        #expect(owner.placements["tokens"]?.group == group)
        let mattersTopBefore = matters.frame.maxY
        #expect(abs(tokens.frame.minY - (mattersTopBefore + 8)) < 1.5)

        // Growing tokens upward from its bottom seam leaves matters undisturbed; resizing matters shifts tokens.
        owner.fitContent("tokens", size: CGSize(width: 170, height: 58))
        #expect(abs(matters.frame.maxY - mattersTopBefore) < 1)
        #expect(abs(tokens.frame.minY - (mattersTopBefore + 8)) < 1.5)
        #expect(abs(tokens.frame.height - 58) < 1)

        let oldMatters = matters.frame
        matters.startDrag?(false)
        matters.setFrame(CGRect(x: oldMatters.minX, y: oldMatters.minY, width: oldMatters.width, height: 340), display: true)
        matters.endDrag?(CGPoint(x: oldMatters.midX, y: oldMatters.maxY), true)
        #expect(owner.placements["matters"]?.group == group)
        #expect(owner.placements["tokens"]?.group == group)
        #expect(abs(tokens.frame.minY - (matters.frame.maxY + 8)) < 1.5)

        // Non-composer group collapses into an orb on outside click and expands back cleanly.
        let orb = owner.orbController(for: "matters")
        orb.handleOutsideClick(screenPoint: CGPoint(x: 10, y: 10), window: nil)
        #expect(orb.collapsed && matters.alphaValue == 0 && tokens.alphaValue == 0)
        #expect(orb.panel?.isVisible == true)
        orb.expand(focus: false, animated: false)
        #expect(!orb.collapsed && matters.alphaValue == 1 && tokens.alphaValue == 1)
        #expect(abs(tokens.frame.minY - (matters.frame.maxY + 8)) < 1.5)
    }

    @Test func multiPieceComposerGroupSurvivesRepeatedOrbCollapseExpandAndEdgeSnap() throws {
        let screens = testScreens(external: 0)
        let visible = try #require(screens.first).visible
        for round in 0..<10 {
            let name = "composer-orb-batch-\(round)-" + UUID().uuidString
            let defaults = try #require(UserDefaults(suiteName: name))
            defer { defaults.removePersistentDomain(forName: name) }
            let owner = ModuleWindows(defaults: defaults, displays: { screens }, pointer: { CGPoint(x: 500, y: 400) })
            defer { owner.teardown() }

            let comp = ModulePanel(view: NSView())
            let quota = ModulePanel(view: NSView())
            let status = ModulePanel(view: NSView())
            let saved: [String: ModulePlacement] = [
                "composer": ModulePlacement(CGRect(x: 260, y: 340, width: 470, height: 130), desktop: true, group: "g-batch"),
                "quota": ModulePlacement(CGRect(x: 260, y: 312, width: 470, height: 28), desktop: true, group: "g-batch"),
                "status": ModulePlacement(CGRect(x: 260, y: 470, width: 220, height: 24), desktop: true, group: "g-batch"),
            ]
            owner.restoreTopologies([ScreenTopology.key(for: screens): try JSONEncoder().encode(saved)])
            owner.install(comp, id: "composer", frame: saved["composer"]!.rect.cgRect, name: "Message")
            owner.install(quota, id: "quota", frame: saved["quota"]!.rect.cgRect, name: "Quotas")
            owner.install(status, id: "status", frame: saved["status"]!.rect.cgRect, name: "Fleet status")

            owner.composerOrb.handleOutsideClick(screenPoint: CGPoint(x: 20, y: 20), window: nil)
            owner.fitContent("composer", size: CGSize(width: 470, height: 150))
            owner.composerOrb.dragOrb(to: CGPoint(x: visible.maxX - 90, y: visible.maxY - 90))
            owner.composerOrb.finishOrbDrag(moved: true)
            owner.composerOrb.expand(focus: false, animated: false)
            #expect(abs(comp.frame.minY - quota.frame.maxY) < 1)
            #expect(abs(status.frame.minY - comp.frame.maxY) < 1)
            #expect(abs(status.frame.width - 220) < 1)

            owner.composerOrb.collapse(animated: false)
            owner.composerOrb.dragOrb(to: CGPoint(x: visible.maxX - ComposerOrb.diameter, y: 360))
            owner.composerOrb.finishOrbDrag(moved: true)
            #expect(owner.screenEdge.edge == .right)
            #expect(abs(comp.frame.maxX - visible.maxX) < 1)
            #expect(abs(quota.frame.maxX - visible.maxX) < 1)
            #expect(abs(comp.frame.minY - quota.frame.maxY) < 1)
            #expect(abs(status.frame.minY - comp.frame.maxY) < 1)
            #expect(abs(status.frame.width - 220) < 1)
        }
    }

    @Test func statusShadowContoursStayOnThePillsWhenTheMenuBarPushesTheShadowDown() throws {
        let screen = try #require(NSScreen.main).visibleFrame
        let effects = ModuleEffects()
        let panel = ModulePanel(view: NSView())
        panel.moduleID = "status"
        panel.silhouette = [
            CGRect(x: 0, y: 0, width: 40, height: 24),
            CGRect(x: 46, y: 0, width: 40, height: 24),
        ]
        panel.setFrame(CGRect(x: screen.midX - 43, y: screen.maxY - 24, width: 86, height: 24), display: false)
        panel.orderFrontRegardless()
        defer {
            effects.clear()
            panel.orderOut(nil)
        }
        effects.sync(["status": panel], groups: [:], editing: false)
        let shadow = try #require(effects.shadow(group: "piece:status"))
        #expect(abs(panel.frame.maxY - screen.maxY) < 1.5)
        #expect(shadow.frame.maxY <= panel.frame.maxY + 0.5)
        let drawn = effects.contourFrames(group: "piece:status")
        #expect(drawn.count == panel.silhouette.count)
        for (part, got) in zip(panel.silhouette, drawn) {
            let expected = part.offsetBy(dx: panel.frame.minX, dy: panel.frame.minY)
            #expect(abs(got.minX - expected.minX) < 1 && abs(got.minY - expected.minY) < 1)
            #expect(abs(got.width - expected.width) < 1 && abs(got.height - expected.height) < 1)
        }
    }
    @Test func detachedMemberChatShowsOnlyDialogueAndWorkingVerbWithRealWebKit() async throws {
        var repo = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { repo.deleteLastPathComponent() }
        let root = repo.appendingPathComponent(".detachchat-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path,
            "FLEET_SCRIPTS_DIR": root.path,
            "FLEET_TMUX": "/usr/bin/false",
        ])
        try Data(#"{"crew-a":{"backend":"tmux","name":"演示舰员","role":"crew","vendor":"Codex"}}"#.utf8)
            .write(to: env.fleetTable)

        let suite = "detachchat-suite-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let screens = testScreens(external: 0)
        let client = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens })
        defer {
            client.modules.load(reset: true)
            client.teardown()
        }

        var loaded = false
        client.onPageLoaded = { loaded = true }
        client.orderFrontRegardless()
        let web = try #require(client.bridge.webView)

        func until(_ predicate: () async throws -> Bool) async throws -> Bool {
            for _ in 0..<200 {
                if try await predicate() { return true }
                try await Task.sleep(for: .milliseconds(40))
            }
            return false
        }

        try #require(try await until { loaded })
        try #require(try await until {
            try await web.evaluateJavaScript("Boolean(window.FleetChat && Array.isArray(window.Fleet?.state?.members) && window.Fleet.state.members.some(m => m.key === 'crew-a'))") as? Bool == true
        })

        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'crew-a',name:'演示舰员'});true")
        try #require(try await until {
            try await web.evaluateJavaScript("!document.getElementById('memberPane').hidden") as? Bool == true
        })
        client.orderFrontRegardless()
        client.setMoveMode(true, language: "zh")
        try #require(try await until {
            try await web.evaluateJavaScript("""
                document.body.classList.contains('editing-modules') &&
                !document.getElementById('memberPane').hidden &&
                document.querySelector('[data-module=composer]').getBoundingClientRect().width > 1 &&
                document.querySelector('[data-module=member]').getBoundingClientRect().width > 1
                """) as? Bool == true
        })

        // Populate a working member transcript with dialogue, thinking, tool call/result, and activity.
        _ = try await web.evaluateJavaScript("""
        (() => {
          const originalFetch = window.fetch;
          Fleet.state.boardUrl = 'http://localhost/api/board';
          window.chatFixture = [
            { id: 'u1', role: 'user', type: 'text', text: '帮我查一下构建日志' },
            { id: 'th1', role: 'assistant', type: 'thinking', text: '先检查最近的日志输出。' },
            { id: 'tc1', role: 'tool', type: 'tool_call', text: '', tool: { call_id: 'c1', name: 'Bash', summary: '跑命令 ls -la', status: 'pending', preview: '' } },
            { id: 'tr1', role: 'tool', type: 'tool_result', text: '', tool: { call_id: 'c1', name: 'Bash', summary: '跑命令 ls -la', status: 'ok', preview: 'total 0' } },
            { id: 'a1', role: 'assistant', type: 'text', text: '正在核对，马上给你结论。' },
          ];
          const since = Date.now() / 1000 - 85;
          window.fetch = (url, ...args) => {
            const request = new URL(url, location.href);
            if (request.pathname !== '/api/transcripts') return originalFetch(url, ...args);
            const item = JSON.parse(request.searchParams.get('batch'))[0];
            const messages = chatFixture.slice(Number(item.after) || 0);
            return Promise.resolve({ok:true, json:async () => ({members:{'crew-a':{
              messages, after:String(chatFixture.length), activity:{working:true, since, tokens:32000}
            }}})});
          };
          FleetLive.setCovered({covered:false});
          return true;
        })()
        """)

        let inspectJS = """
        (() => {
          const v = document.querySelector('#chatWorking .verb');
          const f = document.querySelector('#chatWorking .facts');
          const w = document.getElementById('chatWorking');
          const sv = v ? getComputedStyle(v) : null;
          const toggle = document.getElementById('memberDrawerToggle');
          const content = document.getElementById('memberContent');
          const items = document.querySelector('#memberTranscript .chat-items');
          const csContent = content ? getComputedStyle(content) : null;
          const csToggle = toggle ? getComputedStyle(toggle) : null;
          const csWorking = w ? getComputedStyle(w) : null;
          const csItems = items ? getComputedStyle(items) : null;
          return {
            thinking: document.querySelectorAll('.chat-thinking').length,
            tools: document.querySelectorAll('.chat-tool-group').length,
            articles: document.querySelectorAll('article.chat-message').length,
            workingHidden: w ? w.hidden : true,
            workingDisplay: csWorking ? csWorking.display : 'none',
            itemsDisplay: csItems ? csItems.display : 'none',
            verbText: v ? v.textContent : '',
            factsText: f ? f.textContent : '',
            verbBgImage: sv ? sv.backgroundImage : '',
            verbColor: sv ? sv.color : '',
            toggleHidden: toggle ? toggle.hidden : true,
            toggleDisplay: csToggle ? csToggle.display : 'none',
            toggleExpanded: toggle ? toggle.getAttribute('aria-expanded') : '',
            toggleArrow: toggle ? (toggle.dataset.arrow || '') : '',
            dividerBottomWidth: csContent ? csContent.borderBottomWidth : '',
            dividerBottomColor: csContent ? csContent.borderBottomColor : '',
          };
        })()
        """

        try #require(try await until {
            try await web.evaluateJavaScript("!!document.querySelector('#memberTranscript .chat-tool')") as? Bool == true
        })
        let inMain = try #require(try await web.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(inMain["thinking"] as? Int == 1)
        #expect(inMain["tools"] as? Int == 1)
        #expect(inMain["articles"] as? Int == 2)
        #expect(inMain["workingHidden"] as? Bool == false)
        #expect(inMain["verbText"] as? String == "干活中…")
        #expect((inMain["verbBgImage"] as? String ?? "").contains("linear-gradient"))
        #expect(inMain["toggleHidden"] as? Bool == true)

        let shotsDir = ProcessInfo.processInfo.environment["FLEET_DETACHCHAT_SHOTS_DIR"]
        if let shotsDir, !shotsDir.isEmpty {
            let dir = URL(fileURLWithPath: shotsDir, isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            if let img = try? await web.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("01-main.png"))
            }
        }

        // Detach composer first (member stays in main window) -> main window must keep full display.
        _ = try await web.evaluateJavaScript("""
        (() => {
          const h = document.querySelector('[data-module=composer]');
          h.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, pointerId: 11, clientX: 40, clientY: 40 }));
          for (const type of ['pointermove', 'pointerup']) {
            window.dispatchEvent(new PointerEvent(type, { pointerId: 11, clientX: innerWidth + 60, clientY: 220 }));
          }
          return true;
        })()
        """)
        try #require(try await until { client.modules.panels["composer"] != nil })
        let mainWhileOnlyComposerOut = try #require(try await web.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(mainWhileOnlyComposerOut["thinking"] as? Int == 1)
        #expect(mainWhileOnlyComposerOut["tools"] as? Int == 1)

        // Measure only the WebContent processes backing these test windows (popups can share a PID).
        func webContentRSS(_ views: [WKWebView]) throws -> Int {
            let ids = Set(views.compactMap { view -> Int? in
                guard view.responds(to: NSSelectorFromString("_webProcessIdentifier")) else { return nil }
                return (view.value(forKey: "_webProcessIdentifier") as? NSNumber)?.intValue
            })
            guard !ids.isEmpty else { return 0 }
            let sample = Process(), output = Pipe()
            sample.executableURL = URL(fileURLWithPath: "/bin/ps")
            sample.arguments = ["-o", "rss=", "-p", ids.map(String.init).joined(separator: ",")]
            sample.standardOutput = output
            try sample.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            sample.waitUntilExit()
            return String(decoding: data, as: UTF8.self).split(whereSeparator: { $0.isWhitespace })
                .compactMap { Int($0) }.reduce(0, +)
        }
        let composerWeb = try #require(client.modules.panels["composer"]?.moduleView as? WKWebView)
        let beforeRSS = try webContentRSS([web, composerWeb])

        // Now detach member chat box onto desktop and snap/join it with composer.
        _ = try await web.evaluateJavaScript("""
        (() => {
          const h = document.querySelector('[data-module=member]');
          h.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, pointerId: 12, clientX: 40, clientY: 40 }));
          for (const type of ['pointermove', 'pointerup']) {
            window.dispatchEvent(new PointerEvent(type, { pointerId: 12, clientX: innerWidth + 60, clientY: 60 }));
          }
          return true;
        })()
        """)
        try #require(try await until { client.modules.panels["member"] != nil })
        let memberPanel = try #require(client.modules.panels["member"])
        let composerPanel = try #require(client.modules.panels["composer"])
        let memberWeb = try #require(memberPanel.moduleView as? WKWebView)

        let afterRSS = try webContentRSS([web, composerWeb, memberWeb])
        print("KEEPCHAT WebContent RSS KiB before=\(beforeRSS) after=\(afterRSS)")
        let retained = try #require(try await web.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(retained["thinking"] as? Int == 1)
        #expect(retained["tools"] as? Int == 1)
        #expect(retained["articles"] as? Int == 2)
        #expect(try await web.evaluateJavaScript("document.querySelector('#memberTranscript').getBoundingClientRect().height > 0 && !document.querySelector('#memberInput')") as? Bool == true)

        // Standalone detached member (not yet joined to composer) must NOT show the drawer toggle or divider.
        let unjoined = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(unjoined["toggleHidden"] as? Bool == true)
        #expect(unjoined["dividerBottomWidth"] as? String == "0px")

        // Snap member right above composer so they join in composerGroup, then exit Move Mode.
        client.orderOut(nil)
        composerPanel.setFrameOrigin(CGPoint(x: 160, y: 60))
        memberPanel.setFrameOrigin(CGPoint(x: 160, y: 300))
        let origin = memberPanel.frame.origin
        memberPanel.startDrag?(false)
        memberPanel.drag?(CGPoint(x: composerPanel.frame.minX - origin.x, y: composerPanel.frame.maxY + 8 - origin.y))
        memberPanel.endDrag?(CGPoint(x: composerPanel.frame.midX, y: composerPanel.frame.maxY + 40), false)
        #expect(client.modules.placements["composer"]?.group != nil)
        #expect(client.modules.placements["member"]?.group == client.modules.placements["composer"]?.group)
        client.setMoveMode(false, language: "zh")
        try #require(try await until {
            let state = try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any]
            return state?["toggleHidden"] as? Bool == false && state?["dividerBottomWidth"] as? String == "1px"
        })

        let expandedHeight = memberPanel.frame.height
        let composerOriginBeforeCollapse = composerPanel.frame.origin

        if let shotsDir, !shotsDir.isEmpty {
            let dir = URL(fileURLWithPath: shotsDir, isDirectory: true)
            if let img = try? await memberWeb.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("02-detached-zh-expanded.png"))
            }
        }

        let detachedZh = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(detachedZh["thinking"] as? Int == 0)
        #expect(detachedZh["tools"] as? Int == 0)
        #expect(detachedZh["articles"] as? Int == 2)
        #expect(detachedZh["workingHidden"] as? Bool == false)
        #expect(detachedZh["verbText"] as? String == "干活中…")
        #expect((detachedZh["factsText"] as? String ?? "").contains("3.2万 词元"))
        #expect((detachedZh["verbBgImage"] as? String ?? "").contains("linear-gradient"),
                "Detached #chatWorking .verb lost its gradient: \(detachedZh)")
        #expect(detachedZh["toggleHidden"] as? Bool == false)
        #expect(detachedZh["toggleExpanded"] as? String == "true")
        #expect(detachedZh["toggleArrow"] as? String == "down")
        #expect(detachedZh["dividerBottomWidth"] as? String == "1px")
        #expect(try await web.evaluateJavaScript("window.FleetModules.memberChatExpanded()") as? Bool == true)

        // Click the drawer toggle to collapse -> shrinks to status strip, hides divider, flips arrow, persists.
        _ = try await memberWeb.evaluateJavaScript("document.getElementById('memberDrawerToggle').click(); true")
        try #require(try await until {
            abs(memberPanel.frame.height - ModuleWindows.memberCollapsedHeight) < 1
        })
        let collapsedState = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(collapsedState["toggleHidden"] as? Bool == false)
        #expect(collapsedState["toggleExpanded"] as? String == "false")
        #expect(collapsedState["toggleArrow"] as? String == "up")
        #expect(collapsedState["dividerBottomWidth"] as? String == "0px")
        #expect(collapsedState["itemsDisplay"] as? String == "none")
        #expect(collapsedState["workingDisplay"] as? String != "none")
        #expect(collapsedState["verbText"] as? String == "干活中…")
        #expect(abs(composerPanel.frame.origin.y - composerOriginBeforeCollapse.y) < 1)
        #expect(defaults.bool(forKey: ModuleWindows.memberCollapsedKey) == true)
        #expect(try await web.evaluateJavaScript("window.FleetModules.memberChatExpanded()") as? Bool == false)
        if let shotsDir, !shotsDir.isEmpty {
            let dir = URL(fileURLWithPath: shotsDir, isDirectory: true)
            if let img = try? await memberWeb.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("03-detached-zh-collapsed.png"))
            }
        }

        // Click the drawer toggle again to expand -> restores height, divider, arrow, and expanded state.
        _ = try await memberWeb.evaluateJavaScript("document.getElementById('memberDrawerToggle').click(); true")
        try #require(try await until {
            abs(memberPanel.frame.height - expandedHeight) < 2
        })
        let reexpanded = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(reexpanded["toggleExpanded"] as? String == "true")
        #expect(reexpanded["toggleArrow"] as? String == "down")
        #expect(reexpanded["dividerBottomWidth"] as? String == "1px")
        #expect(reexpanded["itemsDisplay"] as? String != "none")
        #expect(defaults.bool(forKey: ModuleWindows.memberCollapsedKey) == false)
        #expect(try await web.evaluateJavaScript("window.FleetModules.memberChatExpanded()") as? Bool == true)

        // Collapse once more and verify a reopened ClientWindow restores collapsed state from defaults.
        _ = try await memberWeb.evaluateJavaScript("document.getElementById('memberDrawerToggle').click(); true")
        try #require(try await until {
            abs(memberPanel.frame.height - ModuleWindows.memberCollapsedHeight) < 1 &&
            defaults.bool(forKey: ModuleWindows.memberCollapsedKey) == true
        })
        let reopened = ClientWindow(env: env, moduleDefaults: defaults, moduleDisplays: { screens })
        defer { reopened.teardown() }
        var reopenedLoaded = false
        reopened.onPageLoaded = { reopenedLoaded = true }
        reopened.orderFrontRegardless()
        try #require(try await until { reopenedLoaded && reopened.modules.panels["member"] != nil && reopened.modules.panels["composer"] != nil })
        let reopenedMember = try #require(reopened.modules.panels["member"])
        let reopenedMemberWeb = try #require(reopenedMember.moduleView as? WKWebView)
        try #require(try await until {
            let st = try await reopenedMemberWeb.evaluateJavaScript(inspectJS) as? [String: Any]
            return abs(reopenedMember.frame.height - ModuleWindows.memberCollapsedHeight) < 1 &&
                st?["toggleExpanded"] as? String == "false" &&
                st?["dividerBottomWidth"] as? String == "0px"
        })
        reopened.teardown()

        // Expand original window back for the rest of the checks.
        _ = try await memberWeb.evaluateJavaScript("document.getElementById('memberDrawerToggle').click(); true")
        try #require(try await until {
            abs(memberPanel.frame.height - expandedHeight) < 2
        })

        // Incremental thinking/tool rows arriving while detached must stay hidden; dialogue renders.
        _ = try await web.evaluateJavaScript("""
        (() => {
          chatFixture.push(
            { id: 'th2', role: 'assistant', type: 'thinking', text: '拆出期间的第二段思考。' },
            { id: 'tc2', role: 'tool', type: 'tool_call', text: '', tool: { call_id: 'c2', name: 'Read', summary: '读文件 build.sh', status: 'ok', preview: 'echo ok' } },
            { id: 'a2', role: 'assistant', type: 'text', text: '全部核对完成。' },
          );
          FleetLive.setCovered({covered:true});
          return true;
        })()
        """)
        try #require(try await until {
            try await memberWeb.evaluateJavaScript("!!document.querySelector('[data-message-id=a2]')") as? Bool == true
        })
        let afterAppend = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(afterAppend["thinking"] as? Int == 0)
        #expect(afterAppend["tools"] as? Int == 0)
        #expect(afterAppend["articles"] as? Int == 3)

        // English mode while detached must show Working… + elapsed + tokens and keep its gradient.
        _ = try await web.evaluateJavaScript("""
        (() => {
          Fleet.setLang('en', true);
          return true;
        })()
        """)
        let detachedEn = try #require(try await memberWeb.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(detachedEn["verbText"] as? String == "Working…")
        #expect((detachedEn["factsText"] as? String ?? "").contains("32.0k tokens"))
        #expect((detachedEn["verbBgImage"] as? String ?? "").contains("linear-gradient"))

        if let shotsDir, !shotsDir.isEmpty {
            let dir = URL(fileURLWithPath: shotsDir, isDirectory: true)
            if let img = try? await memberWeb.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("03-detached-en.png"))
            }
            _ = try await web.evaluateJavaScript("document.documentElement.dataset.theme = 'dark'; true")
            try await Task.sleep(for: .milliseconds(120))
            if let img = try? await memberWeb.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("04-detached-dark-en.png"))
            }
            _ = try await web.evaluateJavaScript("delete document.documentElement.dataset.theme; true")
        }

        // Return both panels home -> all thinking and tool blocks (including those arrived while detached) reappear.
        client.orderFrontRegardless()
        client.modules.load(reset: true)
        try #require(try await until { client.modules.panels["member"] == nil })
        try #require(try await until {
            try await web.evaluateJavaScript("document.querySelectorAll('#memberTranscript .chat-thinking').length === 2 && FleetModules.all('#memberTranscript').length === 1") as? Bool == true
        })
        let backInMain = try #require(try await web.evaluateJavaScript(inspectJS) as? [String: Any])
        #expect(backInMain["thinking"] as? Int == 2)
        #expect(backInMain["tools"] as? Int == 2)
        #expect(backInMain["articles"] as? Int == 3)
        #expect(backInMain["workingHidden"] as? Bool == false)
        #expect((backInMain["verbBgImage"] as? String ?? "").contains("linear-gradient"))
        #expect(backInMain["toggleHidden"] as? Bool == true)
        if let shotsDir, !shotsDir.isEmpty {
            let dir = URL(fileURLWithPath: shotsDir, isDirectory: true)
            if let img = try? await web.takeSnapshot(configuration: nil),
               let tiff = img.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: dir.appendingPathComponent("05-back-in-main.png"))
            }
        }
    }
}

@MainActor
private func statusSnapOwner() throws -> (ModuleWindows, UserDefaults, [RailDisplay]) {
    let screens = testScreens(external: 0)
    let name = "status-snap-" + UUID().uuidString
    let defaults = try #require(UserDefaults(suiteName: name))
    defaults.set(name, forKey: "statusSnap.suite")
    fleetFeatures.edgeTuck.set(false, in: defaults)
    let owner = ModuleWindows(defaults: defaults, displays: { screens })
    owner.load()
    return (owner, defaults, screens)
}

@MainActor
private func defaultsSuite(_ defaults: UserDefaults) -> String {
    defaults.string(forKey: "statusSnap.suite") ?? ""
}

@MainActor
private func move(_ panel: ModulePanel, to origin: CGPoint) {
    panel.joinMotion = false
    let from = panel.frame.origin
    panel.startDrag?(false)
    panel.drag?(CGPoint(x: origin.x - from.x, y: origin.y - from.y))
    panel.endDrag?(CGPoint(x: 4, y: 4), false)
}

@MainActor
private final class TestNavDelegate: NSObject, WKNavigationDelegate {
    private(set) var loaded = false
    private(set) var started = false
    private(set) var committed = false
    private(set) var terminated = false
    private(set) var failure: String?

    var diagnosis: String {
        "started=\(started) committed=\(committed) terminated=\(terminated) failure=\(failure ?? "nil")"
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        started = true
    }
    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        committed = true
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loaded = true
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failure = "didFail \(error)"
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failure = "didFailProvisionalNavigation \(error)"
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        terminated = true
    }
}
