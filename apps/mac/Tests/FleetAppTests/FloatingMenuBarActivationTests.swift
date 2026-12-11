import AppKit
import FleetCore
import Testing
@testable import FleetApp

@Suite("Floating Window Menu Bar Activation", .serialized) @MainActor
struct FloatingMenuBarActivationTests {
    private func withMockedActivation(_ body: () throws -> Void) rethrows {
        let savedIsAppActive = FloatingAppActivation.isAppActive
        let savedPerformActivate = FloatingAppActivation.performActivate
        let savedContext = FloatingAppActivation.spaceContext
        FloatingAppActivation.spaceContext = { _ in
            .init(targetOnActiveSpace: true, clientOnActiveSpace: true, clientFullScreen: false)
        }
        defer {
            FloatingAppActivation.spaceContext = savedContext
            FloatingAppActivation.isAppActive = savedIsAppActive
            FloatingAppActivation.performActivate = savedPerformActivate
        }
        try body()
    }

    private func click(_ window: NSWindow) throws {
        let event = try #require(NSEvent.mouseEvent(
            with: .leftMouseDown, location: .zero, modifierFlags: [], timestamp: 0,
            windowNumber: window.windowNumber, context: nil, eventNumber: 1, clickCount: 1, pressure: 1))
        window.sendEvent(event)
    }

    @Test("Status surfaces cannot activate the app on click or reveal")
    func nonKeyPanelsStayPassive() throws {
        try withMockedActivation {
            var calls = 0
            FloatingAppActivation.isAppActive = { false }
            FloatingAppActivation.performActivate = { calls += 1 }
            let panel = ModulePanel(view: NSView())
            let banner = MoveModeBannerPanel(language: "en", hostScreen: nil, onExit: {}, onReset: {})
            defer {
                panel.orderOut(nil)
                banner.orderOut(nil)
            }
            #expect(!panel.canBecomeKey && !banner.canBecomeKey)
            try click(panel)
            panel.focusForKeyboard()
            try click(banner)

            let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path,
                                         "FLEET_TMUX": "/usr/bin/true"])
            let drawer = MemberDrawer(env: env, feed: FleetFeed(env: env))
            defer { drawer.teardown() }
            drawer.dock(to: panel)
            #expect(!drawer.canBecomeKey)
            try click(drawer)
            #expect(calls == 0)
        }
    }

    @Test("Activation follows the clicked panel and the main client's Space")
    func activationRequiresCurrentSpaceAndNonFullscreenClient() throws {
        try withMockedActivation {
            var calls = 0
            FloatingAppActivation.isAppActive = { false }
            FloatingAppActivation.performActivate = { calls += 1 }
            let panel = ModulePanel(view: NSView())
            panel.moduleID = "composer"
            defer { panel.orderOut(nil) }
            let cases: [FloatingAppActivation.SpaceContext?] = [
                nil,
                .init(targetOnActiveSpace: true, clientOnActiveSpace: false, clientFullScreen: false),
                .init(targetOnActiveSpace: true, clientOnActiveSpace: true, clientFullScreen: true),
                .init(targetOnActiveSpace: false, clientOnActiveSpace: true, clientFullScreen: false),
            ]
            for context in cases {
                FloatingAppActivation.spaceContext = { target in
                    #expect(target === panel)
                    return context
                }
                try click(panel)
                panel.focusForKeyboard()
                #expect(calls == 0)
            }
        }
    }

    @Test("Activation policy guards avoid redundant or non-interactive activation")
    func shouldActivatePolicyGuards() {
        #expect(
            FloatingAppActivation.shouldActivate(
                isActive: false,
                previewCapture: false,
                floatingPlaneDemo: false,
                railSelfTest: false
            )
        )
        #expect(
            !FloatingAppActivation.shouldActivate(
                isActive: true,
                previewCapture: false,
                floatingPlaneDemo: false,
                railSelfTest: false
            )
        )
        #expect(
            !FloatingAppActivation.shouldActivate(
                isActive: false,
                previewCapture: true,
                floatingPlaneDemo: false,
                railSelfTest: false
            )
        )
        #expect(
            !FloatingAppActivation.shouldActivate(
                isActive: false,
                previewCapture: false,
                floatingPlaneDemo: true,
                railSelfTest: false
            )
        )
        #expect(
            !FloatingAppActivation.shouldActivate(
                isActive: false,
                previewCapture: false,
                floatingPlaneDemo: false,
                railSelfTest: true
            )
        )
    }

    @Test("Clicking or focusing a detached ModulePanel activates Starfix without stealing focus on hover")
    func modulePanelClickAndKeyboardFocusActivateApp() {
        withMockedActivation {
            var activations = 0
            var active = false
            FloatingAppActivation.isAppActive = { active }
            FloatingAppActivation.performActivate = {
                activations += 1
                active = true
            }

            let panel = ModulePanel(view: NSView(frame: NSRect(x: 0, y: 0, width: 240, height: 120)))
            panel.moduleID = "composer"
            defer { panel.orderOut(nil) }

            if let leftDown = NSEvent.mouseEvent(
                with: .leftMouseDown,
                location: NSPoint(x: 20, y: 20),
                modifierFlags: [],
                timestamp: 0,
                windowNumber: panel.windowNumber,
                context: nil,
                eventNumber: 1,
                clickCount: 1,
                pressure: 1
            ) {
                panel.sendEvent(leftDown)
            }
            #expect(activations == 1)

            // Already active: clicking again should not redundantly re-activate.
            if let rightDown = NSEvent.mouseEvent(
                with: .rightMouseDown,
                location: NSPoint(x: 20, y: 20),
                modifierFlags: [],
                timestamp: 0,
                windowNumber: panel.windowNumber,
                context: nil,
                eventNumber: 2,
                clickCount: 1,
                pressure: 1
            ) {
                panel.sendEvent(rightDown)
            }
            #expect(activations == 1)

            // Switching back to another app and focusing via keyboard/orb expansion should activate again.
            active = false
            panel.focusForKeyboard()
            #expect(activations == 2)

            // Passive hover / mouseMoved must not steal activation from another app.
            active = false
            if let moved = NSEvent.mouseEvent(
                with: .mouseMoved,
                location: NSPoint(x: 30, y: 30),
                modifierFlags: [],
                timestamp: 0,
                windowNumber: panel.windowNumber,
                context: nil,
                eventNumber: 3,
                clickCount: 0,
                pressure: 0
            ) {
                panel.sendEvent(moved)
            }
            #expect(activations == 2)
        }
    }

    @Test("Clicking a detached DockContentPanel activates Starfix")
    func dockContentPanelClickActivatesApp() {
        withMockedActivation {
            var activations = 0
            FloatingAppActivation.isAppActive = { false }
            FloatingAppActivation.performActivate = { activations += 1 }

            let panel = DockContentPanel(
                contentRect: NSRect(x: 0, y: 0, width: 220, height: 100),
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: false
            )
            panel.contentView = NSView(frame: NSRect(x: 0, y: 0, width: 220, height: 100))
            defer { panel.orderOut(nil) }

            if let leftDown = NSEvent.mouseEvent(
                with: .leftMouseDown,
                location: NSPoint(x: 16, y: 16),
                modifierFlags: [],
                timestamp: 0,
                windowNumber: panel.windowNumber,
                context: nil,
                eventNumber: 1,
                clickCount: 1,
                pressure: 1
            ) {
                panel.sendEvent(leftDown)
            }
            #expect(activations == 1)
        }
    }
}
