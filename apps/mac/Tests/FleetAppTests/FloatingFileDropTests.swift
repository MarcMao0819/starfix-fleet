import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

private final class FileDrag: NSObject, NSDraggingInfo {
    let draggingPasteboard = NSPasteboard.withUniqueName()
    let draggingDestinationWindow: NSWindow?
    private let screenPoint: NSPoint
    // A stationary Finder drag stays at its screen position when the destination window resizes.
    @MainActor var draggingLocation: NSPoint {
        draggingDestinationWindow?.convertPoint(fromScreen: screenPoint) ?? .zero
    }
    let draggingSourceOperationMask: NSDragOperation = [.copy, .generic]
    var draggingSource: Any? { nil }
    @MainActor private static var lastSequence = 0
    let draggingSequenceNumber: Int
    @MainActor var draggedImageLocation: NSPoint { draggingLocation }
    var draggedImage: NSImage? { nil }
    var draggingFormation: NSDraggingFormation = .none
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 1
    var springLoadingHighlight: NSSpringLoadingHighlight { .none }

    @MainActor init(_ url: URL, atScreenPoint screenPoint: NSPoint, in window: NSWindow) {
        Self.lastSequence += 1
        draggingSequenceNumber = Self.lastSequence
        draggingDestinationWindow = window
        self.screenPoint = screenPoint
        super.init()
        let item = NSPasteboardItem()
        item.setString(url.absoluteString, forType: .fileURL)
        draggingPasteboard.writeObjects([item])
    }

    func slideDraggedImage(to screenPoint: NSPoint) {}
    override func namesOfPromisedFilesDropped(atDestination dropDestination: URL) -> [String]? { nil }
    func resetSpringLoading() {}
    func enumerateDraggingItems(options: NSDraggingItemEnumerationOptions = [], for view: NSView?,
                                classes classArray: [AnyClass], searchOptions: [NSPasteboard.ReadingOptionKey: Any] = [:],
                                using block: (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void) {
        var stop = ObjCBool(false)
        for (i, item) in (draggingPasteboard.pasteboardItems ?? []).enumerated() {
            block(NSDraggingItem(pasteboardWriter: item), i, &stop)
            if stop.boolValue { break }
        }
    }
}

@MainActor
@Suite(.serialized)
struct FloatingFileDropTests {
    private func waitFor(_ condition: @MainActor () async throws -> Bool) async throws -> Bool {
        try await AppTestWait.until(condition)
    }

    /// Reads the compositor's front-to-back order until consecutive reads agree, so the
    /// occlusion check sees the settled stacking instead of a window still being ordered.
    private func settledWindowOrder(stableReads: Int = 3) async throws -> (order: [Int], settled: Bool) {
        var previous: [Int]?
        var agreeing = 0
        let settled = try await waitFor {
            let order = (NSWindow.windowNumbers(options: []) ?? []).map(\.intValue)
            agreeing = order == previous ? agreeing + 1 : 1
            previous = order
            return agreeing >= stableReads
        }
        return (previous ?? [], settled)
    }

    private func inputCenter(_ inputID: String, in view: WKWebView) async throws -> NSPoint {
        let center = try #require(try await view.evaluateJavaScript("""
            (() => {
                const input = document.getElementById('\(inputID)');
                const r = input.getBoundingClientRect();
                const x = r.x + r.width / 2, y = r.y + r.height / 2;
                return [x, y, innerWidth, innerHeight, document.elementFromPoint(x,y)?.id || ''];
            })()
            """) as? [Any])
        let target = center[4] as? String
        #expect(target == inputID)
        let x = try #require(center[0] as? CGFloat) * view.bounds.width / (try #require(center[2] as? CGFloat))
        let top = try #require(center[1] as? CGFloat) * view.bounds.height / (try #require(center[3] as? CGFloat))
        return NSPoint(x: x, y: view.isFlipped ? top : view.bounds.height - top)
    }

    private func checkDrop(_ inputID: String, view: WKWebView, drawer: MemberDrawer, env: FleetEnv, sample: String) async throws {
        let window = try #require(view.window)
        let root = try #require(window.contentView)
        let panel = try #require(window as? ModulePanel)
        // 刷新命中区时也可能移动面板。只比较同一帧、同一指针位置的结果。
        var pointerOnPiece = false
        try #require(try await waitFor {
            guard window.isVisible, window.alphaValue > 0, !panel.edgeTransition, !panel.dragging else { return false }
            let point = NSEvent.mouseLocation
            let frame = window.frame
            drawer.seamsChanged?()
            guard window.frame == frame, NSEvent.mouseLocation == point else { return false }
            pointerOnPiece = panel.containsComponent(window.convertPoint(fromScreen: point))
            return true
        })
        #expect(window.ignoresMouseEvents == !pointerOnPiece)
        if let plane = drawer.planeOverlay, plane.isVisible {
            let point = try await inputCenter(inputID, in: view)
            let screenPoint = window.convertPoint(toScreen: view.convert(point, to: nil))
            let x = screenPoint.x - plane.frame.minX
            let y = plane.frame.maxY - screenPoint.y
            #expect(try await plane.view.evaluateJavaScript("Boolean(window.__planeNear?.(\(x),\(y)))") as? Bool == false)
            plane.pointerMoved(at: screenPoint)
            try #require(try await waitFor { !plane.takesMouse })
        }
        #expect(window.isVisible && window.alphaValue > 0)
        let file = env.fleetHome.appendingPathComponent("\(sample)-native.txt")
        try Data("native file contents".utf8).write(to: file)
        _ = try await view.evaluateJavaScript("""
            (() => {
                window.dropFileProbe?.listeners.abort();
                const probe = {listeners:new AbortController(), over:false, received:[]};
                window.dropFileProbe = probe;
                window.addEventListener('dragover', e => {
                    probe.over = e.defaultPrevented && e.target.id === '\(inputID)';
                }, {signal:probe.listeners.signal});
                window.addEventListener('drop', e => {
                    probe.received = [...e.dataTransfer.files].map(f => f.name);
                }, {signal:probe.listeners.signal});
            })(); true
            """)
        // Sample the text center after the asynchronous overlay and DOM checks, just before AppKit enters.
        root.layoutSubtreeIfNeeded()
        let point = try await inputCenter(inputID, in: view)
        let hit = try #require(root.hitTest(view.convert(point, to: root.superview)))
        let chain = Array(sequence(first: hit, next: { $0.superview }))
        let windowPoint = view.convert(point, to: nil)
        let screenPoint = window.convertPoint(toScreen: windowPoint)
        #expect(panel.containsComponent(windowPoint))
        let drag = FileDrag(file, atScreenPoint: screenPoint, in: window)
        defer { drag.draggingPasteboard.releaseGlobally() }
        let board = drag.draggingPasteboard
        let receiver = try #require(chain.first { board.availableType(from: $0.registeredDraggedTypes) != nil })
        let matched = try #require(board.availableType(from: receiver.registeredDraggedTypes))
        print("AppKit source/destination match: \(matched.rawValue)")
        #expect(receiver === view || receiver.isDescendant(of: view))
        _ = receiver.draggingEntered(drag)
        let accepted = try await waitFor {
            let operation = receiver.draggingUpdated(drag)
            let over = try await view.evaluateJavaScript("window.dropFileProbe.over") as? Bool
            return !operation.isEmpty && over == true
        }
        let delivered = accepted && receiver.prepareForDragOperation(drag) && receiver.performDragOperation(drag)
        #expect(delivered)
        let nativeSaved = delivered ? try await waitFor {
            try await view.evaluateJavaScript("""
                [...document.querySelectorAll('.attach-chip:not(.saving):not(.failed) .attach-name')]
                    .some(el => el.textContent === '\(sample)-native.txt')
                """) as? Bool == true
        } : false
        if delivered { receiver.concludeDragOperation(drag) } else { receiver.draggingExited(drag) }
        let seen = try await view.evaluateJavaScript("dropFileProbe.received") as? [String]
        #expect(seen == [file.lastPathComponent])
        let folder = Attachments.directory(env)
        let received = try? Data(contentsOf: folder.appendingPathComponent(file.lastPathComponent))
        #expect(received == Data("native file contents".utf8))
        #expect(nativeSaved)
        print("Native file \(inputID): accepted=\(accepted), performed=\(delivered), saved=\(nativeSaved)")

        let cancelled = try await view.evaluateJavaScript("""
            (() => {
                const input = document.getElementById('\(inputID)'), r = input.getBoundingClientRect();
                const target = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
                const data = new DataTransfer();
                data.items.add(new File(['drop sample'], '\(sample).txt', {type:'text/plain'}));
                return ['dragover','drop'].map(type => !target.dispatchEvent(
                    new DragEvent(type, {bubbles:true, cancelable:true, dataTransfer:data})));
            })()
            """) as? [Bool]
        #expect(cancelled == [true, true])
        let saved = try await waitFor {
            try await view.evaluateJavaScript("""
                [...document.getElementById('\(inputID)').closest('.composer')
                    .querySelectorAll('.attach-tray:not([hidden]) .attach-chip:not(.saving):not(.failed) .attach-name')]
                    .some(el => el.textContent === '\(sample).txt')
                """) as? Bool == true
        }
        #expect(saved)
        let pageFile = try? Data(contentsOf: folder.appendingPathComponent("\(sample).txt"))
        #expect(pageFile == Data("drop sample".utf8))
        print("File drop \(inputID): dragover/drop=\(cancelled ?? []), saved=\(saved)")
    }

    @Test func fileAtComposerCenter() async throws {
        let process = ProcessInfo.processInfo.environment
        let demo = process["FLEET_PREFERENCES_SUITE"] == "file-drop-preview" && PreviewCapture.outputDirectory != nil
        if demo { NSApplication.shared.setActivationPolicy(.prohibited) }
        let parent = process["FLEET_HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        let root = parent.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path,
                                     "FLEET_TMUX": "/usr/bin/false"])
        try Data(#"{"s":{"name":"Secretary","role":"secretary","backend":"tmux"},"crew":{"name":"Crew","role":"crew","backend":"tmux"}}"#.utf8)
            .write(to: env.fleetTable)
        let suite = "floating-file-drop-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: DisplayPreferences(defaults))
        client.modules.drawer = drawer
        drawer.freeEdge = { [weak client] in client?.modules.edgeController(for: $0) }
        drawer.dockAction = { [weak client] action, fields in
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        defer { client.teardown(); drawer.teardown(); feed.stop() }
        client.orderFrontRegardless()
        let main = try #require(client.bridge.webView)
        try #require(try await waitFor { client.bridge.pageLoaded })
        client.setMoveMode(true, language: "en")
        try #require(try await waitFor {
            try await main.evaluateJavaScript("document.body.classList.contains('editing-modules')") as? Bool == true
        })
        _ = try await main.evaluateJavaScript("""
            document.getElementById('clientTitle').click();
            FleetModules.pullPart({id:'composer',rect:{x:180,y:240,width:460,height:150}});
            true
            """)
        try #require(try await waitFor { client.modules.panels["composer"] != nil })
        let panel = try #require(client.modules.panels["composer"])
        let web = try #require(panel.moduleView as? WKWebView)
        client.setMoveMode(false, language: "en")
        client.orderOut(nil)
        try await checkDrop("sayInput", view: web, drawer: drawer, env: env, sample: "overview")

        _ = try await main.evaluateJavaScript("FleetClient.openMember({key:'crew',name:'Crew'});true")
        try #require(try await waitFor {
            try await web.evaluateJavaScript("!!document.getElementById('memberInput')") as? Bool == true
        })
        // The side rail and external conversation show the roster and transcript.
        // Exercise the adjacent input with both companion windows installed.
        client.setMoveMode(true, language: "en")
        try #require(try await waitFor {
            try await main.evaluateJavaScript("document.body.classList.contains('editing-modules')") as? Bool == true
        })
        _ = try await main.evaluateJavaScript("""
            FleetModules.pullPart({id:'member',rect:{x:180,y:40,width:460,height:180}}); true
            """)
        try #require(try await waitFor { client.modules.panels["member"] != nil })
        client.setMoveMode(false, language: "en")
        drawer.attachMembersToSide(.left)
        drawer.receiveDock(["mode": "members", "membersVisible": true])
        let chat = try #require(client.modules.panels["member"]?.moduleView as? WKWebView)
        #expect(try await chat.evaluateJavaScript("!!document.querySelector('textarea.composer-input')") as? Bool == false)
        let rail = try #require(drawer.dockBar.memberView)
        #expect(try await rail.evaluateJavaScript("!!document.querySelector('textarea.composer-input')") as? Bool == false)
        #expect(drawer.isVisible)
        // Hold a synthetic send on its way to the bridge, so the production plane
        // is above the left-docked composer without contacting any terminal.
        _ = try await main.evaluateJavaScript("""
            (() => {
                const post = Fleet.postNative;
                Fleet.postNative = message => {
                    if (message.type !== 'say') return post(message);
                    Fleet.postNative = post;
                    queueMicrotask(() => window.__onFleetDeliveryResult(message.id, 'queued', ''));
                    return true;
                };
                const input = FleetModules.find('memberInput');
                input.value = 'Fixture'; input.dispatchEvent(new Event('input', {bubbles:true}));
                FleetModules.find('memberSend').click();
            })(); true
            """)
        try #require(try await waitFor {
            guard let plane = drawer.planeOverlay, plane.isVisible else { return false }
            return try await plane.view.evaluateJavaScript("!!document.querySelector('.pp-plane[data-phase=queued]')") as? Bool == true
        })
        try await checkDrop("memberInput", view: web, drawer: drawer, env: env, sample: "member")
        if demo, let directory = PreviewCapture.outputDirectory {
            PreviewCapture.captureOwnWindowsComposite([panel], to: directory.appendingPathComponent("composer.png"))
        }

        let orb = client.modules.composerOrb
        try #require(orb.canCollapse)
        orb.handleOutsideClick(screenPoint: CGPoint(x: panel.frame.maxX + 2000, y: panel.frame.maxY + 2000), window: nil)
        #expect(orb.collapsed && panel.alphaValue == 0 && panel.ignoresMouseEvents)
        print("Outside click: collapsed=\(orb.collapsed), hidden=\(panel.alphaValue == 0)")
        orb.expand(focus: false, animated: false)
        // 两屏接缝不能吸附。选最右一块屏的外沿，保持右侧收起和唤醒的断言。
        let displays = client.modules.displayProvider()
        let host = try #require(displays.max { $0.frame.maxX < $1.frame.maxX })
        try #require(!SeamDetector.isSharedEdge(host.frame, edge: .right, among: displays.map(\.frame)))
        let visible = host.visible
        panel.setFrameOrigin(CGPoint(x: visible.maxX - panel.frame.width, y: visible.midY))
        client.modules.screenEdge.landed()
        try #require(client.modules.screenEdge.edge == .right)
        client.modules.screenEdge.escape()
        try #require(try await waitFor { client.modules.screenEdge.tucked && panel.alphaValue == 0 })
        client.modules.screenEdge.wake()
        try #require(try await waitFor { !client.modules.screenEdge.tucked && panel.alphaValue == 1 && !panel.edgeTransition })
        try await checkDrop("memberInput", view: web, drawer: drawer, env: env, sample: "edge")
    }
}

extension FloatingFileDropTests {
    @Test func minimalGroupedComposerAfterRevealAndFocusLoss() async throws {
        let process = ProcessInfo.processInfo.environment
        let parent = process["FLEET_HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        let env = try FleetEnv.load(["FLEET_HOME": parent.appendingPathComponent(UUID().uuidString).path,
                                     "FLEET_SCRIPTS_DIR": parent.path, "FLEET_TMUX": "/usr/bin/false"])
        try FileManager.default.createDirectory(at: env.fleetHome, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        try Data(#"{"captain":{"name":"Captain","role":"captain","main":true,"backend":"tmux"},"crew":{"name":"Crew","role":"crew","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let suite = "minimal-group-drop-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        try #require(InterfaceStyleStore(defaults).switchStyle(to: .minimal, screens: DisplayEnvironment.screens.map(\.display)))
        let demo = process["FLEET_PREFERENCES_SUITE"] == "file-drop-preview" && PreviewCapture.outputDirectory != nil
        if demo { NSApplication.shared.setActivationPolicy(.prohibited) }

        let client = ClientWindow(env: env, moduleDefaults: defaults)
        let modules = client.modules
        let feed = FleetFeed(env: env)
        let drawer = MemberDrawer(env: env, feed: feed, preferences: DisplayPreferences(defaults))
        modules.drawer = drawer
        drawer.freeEdge = { [weak modules] in modules?.edgeController(for: $0) }
        drawer.dockAction = { [weak client] action, fields in
            client?.bridge.invoke("FleetClient", "dockAction", fields.merging(["action": action]) { _, next in next })
        }
        defer { client.teardown(); drawer.teardown(); feed.stop() }
        try #require(try await waitFor {
            client.bridge.pageLoaded && Set(modules.composerGroup.keys) == ["composer", "member", "quota"]
        })
        try #require(modules.prefersFloatingSurface)
        try #require(modules.placements["composer"]?.group == MinimalLayoutTemplate.composerGroupID)
        let composer = try #require(modules.panels["composer"])
        let chat = try #require(modules.panels["member"])
        let web = try #require(composer.moduleView as? WKWebView)
        let main = try #require(client.bridge.webView)

        func checkGroupedInput(_ inputID: String, sample: String) async throws {
            let (order, settled) = try await settledWindowOrder()
            let center = try #require(try await web.evaluateJavaScript("""
                (() => {
                    const r = document.getElementById('\(inputID)').getBoundingClientRect();
                    return [(r.x+r.width/2)/innerWidth, (r.y+r.height/2)/innerHeight];
                })()
                """) as? [CGFloat])
            let point = CGPoint(x: web.bounds.width * center[0],
                                y: web.bounds.height * (web.isFlipped ? center[1] : 1 - center[1]))
            let screen = composer.convertPoint(toScreen: web.convert(point, to: nil))
            try #require(composer.parent != nil && composer.parent === chat.parent)
            #expect(composer.parent?.ignoresMouseEvents == true)
            if let index = order.firstIndex(of: composer.windowNumber) {
                let above = Set(order.prefix(index))
                // Every window this test opened can block the input: the client, the drawer,
                // the group's mask and each module panel, plus their child windows. Other
                // suites in this process run the same Minimal template on the same display, so
                // their windows land on identical frames but are not reachable from these objects.
                var ours = Set<ObjectIdentifier>()
                func collect(_ window: NSWindow?) {
                    guard let window, ours.insert(ObjectIdentifier(window)).inserted else { return }
                    for child in window.childWindows ?? [] { collect(child) }
                }
                collect(client); collect(drawer); collect(composer.parent)
                for panel in modules.panels.values { collect(panel) }
                let footprint = CGRect(x: screen.x - 2, y: screen.y - 2, width: 4, height: 4)
                let blockers = NSApp.windows.filter {
                    ours.contains(ObjectIdentifier($0))
                        && above.contains($0.windowNumber) && $0.alphaValue > 0
                        && $0.frame.intersects(footprint) && !$0.ignoresMouseEvents
                }
                let names = blockers.map {
                    "\(type(of: $0))#\($0.windowNumber) level=\($0.level.rawValue) frame=\($0.frame)"
                }
                #expect(names.isEmpty)
                print("Minimal \(sample): window order available, settled=\(settled), blockers=\(names)")
            } else {
                #expect(!demo)
                print("Minimal \(sample): quiet window absent from compositor list, settled=\(settled), ordered=\(order.count) windows; occlusion check skipped")
            }
            try await checkDrop(inputID, view: web, drawer: drawer, env: env, sample: sample)
        }

        client.presentPreferredSurface()
        let firstInput = try #require(try await web.evaluateJavaScript("document.querySelector('textarea')?.id") as? String)
        try await checkGroupedInput(firstInput, sample: "minimal-initial")
        client.openMemberSurface(key: "crew", name: "Crew")
        try #require(try await waitFor {
            let shown = try await web.evaluateJavaScript("!!document.querySelector('#memberInput')?.getClientRects().length") as? Bool
            let joined = try await main.evaluateJavaScript("FleetModules.memberJoined() && FleetModules.memberChatExpanded()") as? Bool
            return shown == true && joined == true && !chat.frame.intersects(composer.frame)
        })
        #expect(!client.isVisible)
        #expect(drawer.dockSide == MinimalLayoutTemplate.defaultRailSide)
        #expect(modules.screenEdge.edge == nil)
        print("Minimal: joined chat/composer/quota, default dock, main hidden=\(!client.isVisible)")
        try await checkGroupedInput("memberInput", sample: "minimal-open")
        if demo, let directory = PreviewCapture.outputDirectory {
            PreviewCapture.captureOwnWindowsComposite([composer], to: directory.appendingPathComponent("minimal-composer.png"))
        }

        // Starting in an external file window can deactivate the client before a drag enters it.
        let orb = modules.composerOrb
        orb.handleFocusLoss(resignedID: nil, deactivating: true)
        try #require(orb.collapsed && orb.panel?.isVisible == true)
        #expect(modules.composerGroup.values.allSatisfy { $0.alphaValue == 0 && $0.ignoresMouseEvents })
        let orbView = try #require(orb.panel?.orbView)
        let orbHit = try #require(orbView.hitTest(orbView.convert(CGPoint(x: orbView.bounds.midX, y: orbView.bounds.midY), to: orbView.superview)))
        let orbRoute = Array(sequence(first: orbHit, next: { $0.superview }))
        print("Minimal blur: group hidden, orb file types=\(orbRoute.flatMap(\.registeredDraggedTypes).map(\.rawValue))")
        client.presentPreferredSurface()
        try #require(!orb.collapsed && !client.isVisible)
        try #require(try await waitFor { composer.alphaValue == 1 && chat.alphaValue == 1 && !composer.edgeTransition })
        try await checkGroupedInput("memberInput", sample: "minimal-reopened")
    }
}
