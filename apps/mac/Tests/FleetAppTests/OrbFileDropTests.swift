import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

private final class FinderDrag: NSObject, NSDraggingInfo {
    let draggingPasteboard = NSPasteboard.withUniqueName()
    var draggingDestinationWindow: NSWindow?
    var draggingLocation: NSPoint
    var draggingSourceOperationMask: NSDragOperation { .copy }
    var draggingSource: Any? { nil }
    let draggingSequenceNumber: Int
    var draggedImageLocation: NSPoint { .zero }
    var draggedImage: NSImage? { nil }
    var draggingFormation: NSDraggingFormation = .none
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 0
    var springLoadingHighlight: NSSpringLoadingHighlight = .none

    @MainActor init(window: NSWindow, files: [URL], sequence: Int, location: NSPoint = .zero) {
        draggingLocation = location
        draggingDestinationWindow = window
        draggingSequenceNumber = sequence
        super.init()
        if files.isEmpty { draggingPasteboard.setString("plain text", forType: .string) }
        else { draggingPasteboard.writeObjects(files as [NSURL]) }
    }
    func slideDraggedImage(to screenPoint: NSPoint) {}
    func resetSpringLoading() {}
    func enumerateDraggingItems(options: NSDraggingItemEnumerationOptions = [], for view: NSView?,
                                classes: [AnyClass], searchOptions: [NSPasteboard.ReadingOptionKey: Any] = [:],
                                using block: (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void) {
        var stop = ObjCBool(false)
        for (index, item) in (draggingPasteboard.pasteboardItems ?? []).enumerated() {
            block(NSDraggingItem(pasteboardWriter: item), index, &stop)
            if stop.boolValue { break }
        }
    }
}

@MainActor
@Suite(.serialized)
struct OrbFileDropTests {
    private func waitFor(_ predicate: @MainActor () async throws -> Bool) async throws -> Bool {
        try await AppTestWait.until(predicate)
    }

    private var demo: Bool {
        ProcessInfo.processInfo.environment["FLEET_PREFERENCES_SUITE"] == "file-drop-preview" && PreviewCapture.outputDirectory != nil
    }

    private func withMemberComposer(_ check: @MainActor (ClientWindow, ModulePanel, WKWebView, FleetEnv) async throws -> Void) async throws {
        let parent = ProcessInfo.processInfo.environment["FLEET_HOME"].map { URL(fileURLWithPath: $0) } ?? FileManager.default.temporaryDirectory
        let root = parent.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        try Data(#"{"lead":{"name":"Lead","role":"captain","main":true,"backend":"tmux"},"crew":{"name":"Crew","backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        let suite = "orb-drop-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        try #require(InterfaceStyleStore(defaults).switchStyle(to: .minimal, screens: DisplayEnvironment.screens.map(\.display)))
        if demo { NSApplication.shared.setActivationPolicy(.prohibited) }
        let client = ClientWindow(env: env, moduleDefaults: defaults)
        defer { client.teardown() }
        let modules = client.modules
        try #require(try await waitFor { client.bridge.pageLoaded && modules.composerGroup.count == 3 })
        client.presentPreferredSurface()
        client.openMemberSurface(key: "crew", name: "Crew")
        let composer = try #require(modules.panels["composer"])
        let web = try #require(composer.moduleView as? WKWebView)
        try #require(try await waitFor {
            try await web.evaluateJavaScript("!!document.querySelector('#memberInput')?.getClientRects().length") as? Bool == true
        })
        try await check(client, composer, web, env)
    }

    @Test(arguments: [false, true]) func droppedFilesFollowTheCurrentDraft(edgeHandle: Bool) async throws {
        try await withMemberComposer { client, composer, web, env in
            let root = env.fleetHome
            let modules = client.modules
            let orb = modules.composerOrb, edge = modules.screenEdge
            @MainActor func hide() async throws -> NSWindow {
                if edgeHandle {
                    if edge.edge == nil {
                        let screen = try #require(composer.screen).visibleFrame
                        composer.setFrameOrigin(CGPoint(x: screen.maxX - composer.frame.width, y: screen.midY))
                        edge.landed()
                    }
                    edge.escape()
                    try #require(try await waitFor { edge.tucked && edge.slideSettled })
                    return try #require(edge.handle)
                }
                orb.handleFocusLoss(resignedID: nil, deactivating: true)
                try #require(orb.collapsed)
                return try #require(orb.panel)
            }
            let window = try await hide()
            let target = try #require(window.contentView)
            let text = FinderDrag(window: window, files: [], sequence: 1)
            defer { text.draggingPasteboard.releaseGlobally() }
            #expect(target.draggingEntered(text).isEmpty)
            #expect(!target.performDragOperation(text))
            #expect(edgeHandle ? edge.tucked : orb.collapsed)

            let files = ["first.txt", "second.txt"].map { root.appendingPathComponent($0) }
            for file in files { try Data(file.lastPathComponent.utf8).write(to: file) }
            let handoff = root.appendingPathComponent("hover.txt")
            try Data("hover".utf8).write(to: handoff)
            let drag = FinderDrag(window: window, files: [handoff], sequence: 2)
            defer { drag.draggingPasteboard.releaseGlobally() }
            try #require(target.registeredDraggedTypes.contains(.fileURL))
            if edgeHandle {
                edge.activity(at: CGPoint(x: window.frame.midX, y: window.frame.midY), draggingFiles: true)
                #expect(window.isVisible && edge.tucked)
            }
            #expect(target.draggingEntered(drag) == .copy)
            #expect(edgeHandle ? !edge.tucked : !orb.collapsed)
            #expect(window.isVisible)
            target.draggingExited(drag)
            #expect(!window.isVisible)
            #expect(!FileManager.default.fileExists(atPath: Attachments.directory(env).path))
            try #require(try await waitFor { composer.alphaValue == 1 && !composer.edgeTransition })

            try await enterEditor(drag, web: web)
            try #require(web.prepareForDragOperation(drag) && web.performDragOperation(drag))
            web.concludeDragOperation(drag)
            try #require(try await waitFor {
                try await web.evaluateJavaScript("document.querySelector('.attach-chip:not(.saving) .attach-name')?.textContent === 'hover.txt'") as? Bool == true
            })
            #expect(try Data(contentsOf: Attachments.directory(env).appendingPathComponent("hover.txt")) == Data("hover".utf8))
            _ = try await web.evaluateJavaScript("document.querySelector('.attach-x').click();true")

            _ = try await hide()
            let drop = FinderDrag(window: window, files: files, sequence: 3)
            defer { drop.draggingPasteboard.releaseGlobally() }
            #expect(target.draggingEntered(drop) == .copy)
            try #require(try await waitFor { !composer.edgeTransition && composer.alphaValue == 1 })
            if !edgeHandle {
                orb.handleFocusLoss(resignedID: nil, deactivating: true)
                #expect(!orb.collapsed && composer.alphaValue == 1)
            }
            #expect(window.isVisible && target.draggingUpdated(drop) == .copy)
            #expect(target.prepareForDragOperation(drop))
            #expect(target.performDragOperation(drop))
            target.concludeDragOperation(drop)
            try #require(try await waitFor {
                try await web.evaluateJavaScript("""
                    [...document.querySelectorAll('#memberComposer .attach-chip:not(.saving):not(.failed) .attach-name')]
                      .map(node => node.textContent).join(',') === 'first.txt,second.txt'
                    """) as? Bool == true
            })
            #expect(!window.isVisible && !orb.collapsed && !edge.tucked)
            for file in files {
                let saved = Attachments.directory(env).appendingPathComponent(file.lastPathComponent)
                #expect(try Data(contentsOf: saved) == Data(file.lastPathComponent.utf8))
            }
            if demo, let directory = PreviewCapture.outputDirectory {
                let filename = edgeHandle ? "edge-handle-drop.png" : "orb-drop.png"
                PreviewCapture.captureOwnWindowsComposite([composer], to: directory.appendingPathComponent(filename))
            }
            client.openMemberSurface(key: "lead", name: "Lead")
            try #require(try await waitFor {
                try await web.evaluateJavaScript("document.querySelectorAll('#memberComposer .attach-chip').length === 0") as? Bool == true
            })
            client.openMemberSurface(key: "crew", name: "Crew")
            try #require(try await waitFor {
                try await web.evaluateJavaScript("document.querySelectorAll('#memberComposer .attach-chip').length === 2") as? Bool == true
            })
        }
    }

    @Test func immediateOrbDropInOverview() async throws {
        try await withMemberComposer { client, _, web, env in
            let main = try #require(client.bridge.webView)
            _ = try await main.evaluateJavaScript("document.getElementById('clientTitle').click();true")
            try #require(try await waitFor {
                try await web.evaluateJavaScript("!!document.querySelector('#sayInput')?.getClientRects().length") as? Bool == true
            })
            let orb = client.modules.composerOrb
            orb.collapse(animated: false)
            let panel = try #require(orb.panel)
            let file = env.fleetHome.appendingPathComponent("overview.txt")
            try Data("overview".utf8).write(to: file)
            let drag = FinderDrag(window: panel, files: [file], sequence: 5)
            defer { drag.draggingPasteboard.releaseGlobally() }
            try #require(panel.orbView.performDragOperation(drag))
            #expect(!orb.collapsed && !panel.isVisible)
            try #require(try await waitFor {
                try await web.evaluateJavaScript("""
                    document.querySelector('#sayInput').closest('.composer')
                        .querySelector('.attach-chip:not(.saving):not(.failed) .attach-name')?.textContent === 'overview.txt'
                    """) as? Bool == true
            })
            #expect(try Data(contentsOf: Attachments.directory(env).appendingPathComponent("overview.txt")) == Data("overview".utf8))
        }
    }

    private func enterEditor(_ drag: FinderDrag, web: WKWebView) async throws {
        let ratios = try #require(try await web.evaluateJavaScript("""
            (() => {
                const input = document.querySelector('#memberInput'), r = input.getBoundingClientRect();
                window.fileOverInput = false;
                input.addEventListener('dragover', () => { window.fileOverInput = true; }, {once:true});
                return [(r.x+r.width/2)/innerWidth, (r.y+r.height/2)/innerHeight];
            })()
            """) as? [CGFloat])
        let local = CGPoint(x: ratios[0] * web.bounds.width,
                            y: (web.isFlipped ? ratios[1] : 1 - ratios[1]) * web.bounds.height)
        drag.draggingDestinationWindow = web.window
        drag.draggingLocation = web.convert(local, to: nil)
        _ = web.draggingEntered(drag)
        try #require(try await waitFor {
            let op = web.draggingUpdated(drag)
            return try await web.evaluateJavaScript("fileOverInput") as? Bool == true && !op.isEmpty
        })
    }

    @Test func heightMeasurementDuringWebKitFileDrop() async throws {
        try await withMemberComposer { client, composer, web, env in
            let main = try #require(client.bridge.webView)
            let name = "during-fit.txt"
            let file = env.fleetHome.appendingPathComponent(name)
            try Data(name.utf8).write(to: file)
            let drag = FinderDrag(window: composer, files: [file], sequence: 4)
            defer { drag.draggingPasteboard.releaseGlobally() }
            try await enterEditor(drag, web: web)
            let frame = composer.frame
            let requested = frame.height - 42
            client.modules.receive(["id":"composer", "command":"fitHeight", "height":requested,
                                    "minimumHeight":requested], source: main)
            #expect(composer.frame == frame)
            _ = web.draggingUpdated(drag)
            try #require(web.prepareForDragOperation(drag) && web.performDragOperation(drag))
            web.concludeDragOperation(drag)
            #expect(composer.frame.height == requested)
            try #require(try await waitFor {
                try await web.evaluateJavaScript("""
                    [...document.querySelectorAll('.attach-chip:not(.saving):not(.failed) .attach-name')]
                      .some(node => node.textContent === 'during-fit.txt')
                    """) as? Bool == true
            })
            #expect(try Data(contentsOf: Attachments.directory(env).appendingPathComponent(name)) == Data(name.utf8))
        }
    }
}
