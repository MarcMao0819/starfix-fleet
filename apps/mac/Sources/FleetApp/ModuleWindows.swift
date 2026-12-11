import AppKit
import FleetCore
import UniformTypeIdentifiers
import WebKit

/// Independent panels share the client's live controls and model. No parent/child
/// window relationship: ordering out the client must leave these panels usable.
@MainActor
final class ModuleWindows: NSObject, WKUIDelegate, WKNavigationDelegate {
    weak var client: NSWindow?
    weak var web: WKWebView?
    weak var bridge: WebBridge?
    private let store: UserDefaults

    let displayProvider: @MainActor () -> [RailDisplay]
    let pointerLocation: @MainActor () -> CGPoint
    init(defaults: UserDefaults = DisplayEnvironment.preferences.defaults,
         displays: @escaping @MainActor () -> [RailDisplay] = { DisplayEnvironment.screens.map(\.display) },
         pointer: @escaping @MainActor () -> CGPoint = { NSEvent.mouseLocation }) {
        displayProvider = displays
        pointerLocation = pointer
        store = defaults
        super.init()
        screenEdge.owner = self
        composerOrb.owner = self
        applyMotionSettings()
        for name in [NSMenu.didBeginTrackingNotification, NSMenu.didEndTrackingNotification] {
            let tracking = name == NSMenu.didBeginTrackingNotification
            appearanceObservers.append(NotificationCenter.default.addObserver(forName:name,object:nil,queue:.main) { [weak self] note in
                MainActor.assumeIsolated {
                    self?.menuTracking = tracking
                    self?.updateEdgeActivity()
                    self?.orbControllers.forEach { $0.syncMonitors() }
                }
            })
        }
        effects.split = { [weak self] a, b in self?.split(a, b) }
        for name in [
            NSApplication.didBecomeActiveNotification, NSApplication.didResignActiveNotification,
            NSWindow.didBecomeKeyNotification, NSWindow.didResignKeyNotification,
        ] {
            let deactivating = name == NSApplication.didResignActiveNotification
            let resigningKey = name == NSWindow.didResignKeyNotification
            appearanceObservers.append(
                NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                    let resignedID = resigningKey ? (note.object as AnyObject?).map(ObjectIdentifier.init) : nil
                    MainActor.assumeIsolated {
                        if deactivating {
                            self?.floatingDrag.cancel(at: self?.pointerLocation() ?? .zero)
                            self?.edgeControllers.forEach { $0.escape() }
                            if self?.floatingPin.suppressesCollapse != true {
                                self?.orbControllers.forEach { $0.handleFocusLoss(resignedID: nil, deactivating: true) }
                            }
                        } else if resigningKey, self?.floatingPin.suppressesCollapse != true {
                            self?.orbControllers.forEach { $0.handleFocusLoss(resignedID: resignedID, deactivating: false) }
                        }
                        self?.updateEdgeActivity()
                        let key = NSApp.keyWindow as? ModulePanel
                        self?.effects.focusChanged(key, group: key.flatMap { self?.placements[$0.moduleID]?.group })
                        self?.pushWindowActivity()
                    }
                })
        }
        appearanceObservers.append(NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in MainActor.assumeIsolated { self?.load() } })
    }
    private func pushWindowActivity() {
        invoke?("activity", ["active": NSApp.isActive, "key": (NSApp.keyWindow as? ModulePanel)?.moduleID ?? ""])
    }

    private let storageKey = "fleet.modules.byTopology"
    static let orbRestKey = "fleet.composerOrb.byTopology"
    static let groupOrbRestKey = "fleet.groupOrbs.byTopology"
    var savedTopologies: [String: Any] { store.dictionary(forKey: storageKey) ?? [:] }
    func restoreTopologies(_ map: [String: Any]) {
        store.set(map, forKey: storageKey)
        load(force: true)
    }
    @discardableResult
    func applyInterfaceStyle(_ style: InterfaceStyle) -> Bool {
        guard InterfaceStyleStore(store).switchStyle(to: style, screens: displayProvider()) else { return false }
        reloadForInterfaceStyle()
        return true
    }
    func reloadForInterfaceStyle() {
        topology = ""
        load(force: true)
    }
    private struct PointerTrack {
        var first: CGPoint
        var point: CGPoint
        var ended: Bool
        var started = false
    }
    private var dragOrigins: [String: [String: CGRect]] = [:]
    private var startingPartFrames: [String:CGRect] = [:]
    private var pointers: [String: PointerTrack] = [:]
    struct FilePickerRequest: Equatable {
        let allowsMultipleSelection: Bool
        let allowsDirectories: Bool
        let imagesOnly: Bool
        let hostWindow: NSWindow?
    }

    private var editingModules = Set<String>()

    func protectsEditor(in id: String, key: Bool) -> Bool {
        key && editingModules.contains(id)
    }
    private(set) var menuTracking = false
    private(set) var openPanelActive = false
    private var pendingFilePickImagesOnly = false
    private var activeOpenPanelToken: UUID?
    private weak var activeOpenPanelWebView: WKWebView?
    private var activeOpenPanelDismiss: (@MainActor () -> Void)?
    /// Test seam for `runOpenPanelWithParameters`; nil presents a standalone `NSOpenPanel`.
    var presentOpenPanel: (@MainActor (FilePickerRequest, @escaping @MainActor ([URL]?) -> Void) -> (@MainActor () -> Void))?
    /// Test seam for external links (`http`/`https`) opened from detached/floating panes.
    var openExternalURL: (URL) -> Bool = { NSWorkspace.shared.open($0) }
    private var escapeMonitor: Any?
    func dismissEdgeAccessories(_ anchor:String) {
        if anchor == "composer" {
            drawer?.dockAction?("dismiss",[:])
            drawer?.renderDock()
        }
        if detailAnchor.map({ edgeWindows(for:anchor)[$0] != nil }) == true { invoke?("dismissUsage",nil) }
    }
    func overEdgeAccessory(_ anchor:String, _ point:CGPoint) -> Bool {
        guard anchor == "composer" else { return false }
        return [drawer,drawer?.dockDetailPanel,drawer?.bubblePanel,detail].contains { window in
            window?.isVisible == true && window?.frame.contains(point) == true
        }
    }
    private var mouseWatch: UUID?
    private func updateHitRegions() {
        updateEdgeActivity()
        let point = NSEvent.mouseLocation
        effects.trackLabel(point)
        for panel in panels.values where !panel.dragging {
            let local = panel.convertPoint(fromScreen: point)
            panel.ignoresMouseEvents = panel.alphaValue == 0 || !panel.containsComponent(local)
        }
    }
    private func track(_ id: String) {
        guard var value = pointers[id], let p = panels[id] else { return }
        if !value.started {
            p.startDrag?(false)
            value.started = true
            pointers[id] = value
        }
        p.drag?(CGPoint(x: value.point.x - value.first.x, y: value.point.y - value.first.y))
        if value.ended {
            pointers[id] = nil
            p.endDrag?(value.point, false)
        }
    }
    private var topology = ""
    private(set) var placements: [String: ModulePlacement] = [:]
    private(set) var panels: [String: ModulePanel] = [:]
    private(set) var detail: ModulePanel?
    private var detailMonitor: Any?
    private let childViews = NSHashTable<WKWebView>.weakObjects()
    private var pending: [ObjectIdentifier: ModulePanel] = [:]
    /// Full-width panes and sub-rows that match the floating composer's width when stacked vertically.
    /// Compact pills/badges (`status`, `tokens`, `quota-*`, `language`, etc.) keep their own intrinsic width.
    static let composerWidthMatchedModules: Set<String> = [
        "quota", "member", "board", "report", "matters", "modelRow", "handoffRow",
    ]
    static let containerModules: [String] = [
        "composer", "member", "board", "matters", "report", "terminal",
    ]
    private static let embeddedPartHost: [String: String] = [
        "modelRow": "composer",
        "importMatters": "matters",
        "readDaily": "board",
    ]
    private static func matchesComposerWidth(_ id: String, sideBySide: Bool) -> Bool {
        !sideBySide && composerWidthMatchedModules.contains(id)
    }
    private static func alignedHorizontalOrigin(
        old: CGRect, width: CGFloat, initialParent: CGRect, targetParent: CGRect, overlap: CGFloat
    ) -> CGFloat {
        let rawX: CGFloat
        if abs(old.minX - initialParent.minX) < 2 {
            rawX = targetParent.minX
        } else if abs(old.maxX - initialParent.maxX) < 2 {
            rawX = targetParent.maxX - width
        } else if abs(old.midX - initialParent.midX) < 2 {
            rawX = (targetParent.midX - width / 2).rounded()
        } else {
            rawX = old.minX + (targetParent.minX - initialParent.minX)
        }
        let minAllowed = targetParent.minX - width + overlap
        let maxAllowed = targetParent.maxX - overlap
        guard minAllowed <= maxAllowed else { return targetParent.minX }
        return min(max(rawX, minAllowed), maxAllowed)
    }
    private static func alignedVerticalOrigin(
        old: CGRect, height: CGFloat, initialParent: CGRect, targetParent: CGRect, overlap: CGFloat
    ) -> CGFloat {
        let rawY: CGFloat
        if abs(old.maxY - initialParent.maxY) < 2 {
            rawY = targetParent.maxY - height
        } else if abs(old.minY - initialParent.minY) < 2 {
            rawY = targetParent.minY
        } else if abs(old.midY - initialParent.midY) < 2 {
            rawY = (targetParent.midY - height / 2).rounded()
        } else {
            rawY = old.minY + (targetParent.maxY - initialParent.maxY)
        }
        let minAllowed = targetParent.minY - height + overlap
        let maxAllowed = targetParent.maxY - overlap
        guard minAllowed <= maxAllowed else { return targetParent.minY }
        return min(max(rawY, minAllowed), maxAllowed)
    }
    private var isLayingOutAssembly = false
    var onToggleMoveMode: (() -> Void)?
    var onOpenSettings: (() -> Void)?
    var terminalChanged: (() -> Void)?
    var onMemberPanelStateChanged: ((ModulePanel?) -> Void)?
    var terminalView: NSView?
    var invoke: ((String, Any?) -> Void)?
    let screenEdge = ComposerScreenEdge()
    let composerOrb = ComposerOrb()
    lazy var floatingPin = FloatingPin(store: store)
    lazy var floatingDrag = FloatingDrag()
    private var otherEdges: [String: ComposerScreenEdge] = [:]
    private var otherOrbs: [String: ComposerOrb] = [:]
    private var edgeControllers: [ComposerScreenEdge] { [screenEdge] + Array(otherEdges.values) }
    private var orbControllers: [ComposerOrb] { [composerOrb] + Array(otherOrbs.values) }
    private var detailAnchor: String?
    func syncDetailLevel() {
        detail?.level = floatingPin.detailLevel
    }
    func moduleGroup(_ id: String) -> [String: ModulePanel] {
        guard panels[id] != nil else { return [:] }
        let group = placements[id]?.group
        return panels.filter { $0.key == id || (group != nil && placements[$0.key]?.group == group) }
    }
    var composerGroup: [String: ModulePanel] { moduleGroup("composer") }
    // Only contiguous panels sharing the rail's edge form one outer column.
    static func columnFrame(_ composer: CGRect, neighbors: [CGRect], side: SeamDetector.Edge) -> CGRect {
        let edge: (CGRect) -> CGFloat = side == .left ? { $0.minX } : { $0.maxX }
        let aligned = neighbors.filter { abs(edge($0) - edge(composer)) < 1 }
        var bottom = composer.minY, top = composer.maxY
        for frame in aligned.sorted(by: { $0.maxY > $1.maxY }) where abs(frame.maxY - bottom) < 1 {
            bottom = frame.minY
        }
        for frame in aligned.sorted(by: { $0.minY < $1.minY }) where abs(frame.minY - top) < 1 {
            top = frame.maxY
        }
        return CGRect(x: composer.minX, y: bottom, width: composer.width, height: top - bottom)
    }

    func edgeWindows(for anchor: String) -> [String: NSWindow] {
        if let window = drawer?.freeWindow(anchor) { return [anchor: window] }
        return moduleGroup(anchor)
    }
    func edgeController(for id: String) -> ComposerScreenEdge {
        let group = moduleGroup(id)
        if id == "composer" || group["composer"] != nil { return screenEdge }
        let anchor = group.keys.min() ?? id
        if let controller = otherEdges[anchor] { return controller }
        let controller = ComposerScreenEdge(anchor:anchor)
        controller.owner = self
        controller.autoHide = fleetFeatures.edgeTuck.enabled(in:store)
        otherEdges[anchor] = controller
        return controller
    }
    func orbController(for id: String) -> ComposerOrb {
        let group = moduleGroup(id)
        if id == "composer" || group["composer"] != nil { return composerOrb }
        let anchor = group.keys.min() ?? id
        if let controller = otherOrbs[anchor] { return controller }
        let controller = ComposerOrb(anchor: anchor)
        controller.owner = self
        otherOrbs[anchor] = controller
        return controller
    }
    private func syncAllOrbMonitors() {
        composerOrb.syncMonitors()
        var validAnchors = Set<String>()
        for key in panels.keys {
            let group = moduleGroup(key)
            if group["composer"] != nil || group.count <= 1 { continue }
            if let anchor = group.keys.min() {
                validAnchors.insert(anchor)
                orbController(for: anchor).syncMonitors()
            }
        }
        for (anchor, controller) in otherOrbs where !validAnchors.contains(anchor) && !controller.collapsed {
            controller.reset()
            otherOrbs.removeValue(forKey: anchor)
        }
    }
    func edgeExpanded(_ anchor: String) -> Bool {
        (anchor == "composer" && drawer?.dockExpanded == true) ||
            (detail?.isVisible == true && detailAnchor.map { edgeWindows(for:anchor)[$0] != nil } == true)
    }
    func positionHandles() {
        for controller in edgeControllers where controller.tucked {
            guard let (side, display, _) = controller.handleRequest else { continue }
            var requests: [String: CGRect] = [:]
            for other in edgeControllers {
                if let (edge, screen, bounds) = other.handleRequest, edge == side, screen == display {
                    requests[other.anchor] = bounds
                }
            }
            if let frame = ComposerScreenEdge.handleFrames(requests, edge:side, screen:display)[controller.anchor] {
                controller.handle?.setFrame(frame, display:true)
            }
        }
    }
    func updateEdgeActivity() { edgeControllers.forEach { $0.activity() } }
    private func clearEdges() {
        edgeControllers.forEach { $0.reset() }
        otherEdges.removeAll()
        orbControllers.forEach { $0.reset() }
        otherOrbs.removeAll()
    }
    func paintEdgeMovement() {
        drawer?.placeDock()
        effects.sync(panels, groups: placements.compactMapValues(\.group), editing: editing)
    }
    func setEdgeShadowHidden(_ hidden: Bool, anchor: String) { shadow(of:anchor)?.alphaValue = hidden ? 0 : 1 }
    func edgeDidWake(anchor: String) {
        if anchor == "composer" { drawer?.renderDock() }
        refreshEffects()
    }
    func wakeComposerForDock() {
        if composerOrb.collapsed {
            composerOrb.expand(focus: false, animated: true)
        }
        if screenEdge.tucked {
            screenEdge.wake()
        }
    }
    func isComposerAssemblyWindow(_ window: NSWindow) -> Bool {
        isComposerAssemblyWindowID(ObjectIdentifier(window))
    }
    func isComposerAssemblyWindowID(_ id: ObjectIdentifier) -> Bool {
        if composerGroup.values.contains(where: { ObjectIdentifier($0) == id }) { return true }
        if let orb = composerOrb.panel, ObjectIdentifier(orb) == id { return true }
        if let drawer, drawer.composer != nil {
            if ObjectIdentifier(drawer) == id { return true }
            if let d = drawer.dockDetailPanel, ObjectIdentifier(d) == id { return true }
            if let b = drawer.bubblePanel, ObjectIdentifier(b) == id { return true }
            if let p = drawer.planeOverlay?.view.window, ObjectIdentifier(p) == id { return true }
        }
        if let detail, ObjectIdentifier(detail) == id, detailAnchor.map({ composerGroup[$0] != nil }) == true { return true }
        return false
    }
    func isPointInComposerAssembly(_ point: CGPoint) -> Bool {
        if composerGroup.values.contains(where: { $0.isVisible && $0.alphaValue > 0.01 && $0.frame.contains(point) }) {
            return true
        }
        if let orb = composerOrb.panel, orb.isVisible, orb.frame.contains(point) { return true }
        if overEdgeAccessory("composer", point) { return true }
        if let overlay = drawer?.planeOverlay?.view.window, overlay.isVisible, drawer?.planeOverlay?.takesMouse == true,
           overlay.frame.contains(point) { return true }
        return false
    }
    func isGroupAssemblyWindow(_ window: NSWindow, anchor: String) -> Bool {
        isGroupAssemblyWindowID(ObjectIdentifier(window), anchor: anchor)
    }
    func isGroupAssemblyWindowID(_ id: ObjectIdentifier, anchor: String) -> Bool {
        if anchor == "composer" { return isComposerAssemblyWindowID(id) }
        let group = moduleGroup(anchor)
        if group.values.contains(where: { ObjectIdentifier($0) == id }) { return true }
        if let orb = orbController(for: anchor).panel, ObjectIdentifier(orb) == id { return true }
        if let detail, ObjectIdentifier(detail) == id, detailAnchor.map({ group[$0] != nil }) == true { return true }
        return false
    }
    func isPointInGroupAssembly(_ point: CGPoint, anchor: String) -> Bool {
        if anchor == "composer" { return isPointInComposerAssembly(point) }
        let group = moduleGroup(anchor)
        if group.values.contains(where: { $0.isVisible && $0.alphaValue > 0.01 && $0.frame.contains(point) }) {
            return true
        }
        if let orb = orbController(for: anchor).panel, orb.isVisible, orb.frame.contains(point) { return true }
        if let detail, detail.isVisible, detail.frame.contains(point), detailAnchor.map({ group[$0] != nil }) == true {
            return true
        }
        return false
    }
    func groupOrbDidChange(anchor: String) {
        if anchor == "composer" {
            composerOrbDidChange()
            return
        }
        storeOrbPosition()
        refreshEffects()
    }
    func groupOrbDidExpand(anchor: String, focus: Bool) {
        if anchor == "composer" {
            composerOrbDidExpand(focus: focus)
            return
        }
        rememberFrames()
        if focus, let target = panels[anchor] ?? moduleGroup(anchor).min(by: { $0.key < $1.key })?.value {
            target.focusForKeyboard()
        }
    }
    func groupOrbDidSnapToEdge(anchor: String) {
        if anchor == "composer" {
            composerOrbDidSnapToEdge()
            return
        }
        edgeController(for: anchor).landed()
        rememberFrames()
    }
    func groupOrbDidMove(anchor: String) {
        if anchor == "composer" {
            composerOrbDidMove()
            return
        }
        rememberFrames()
    }
    func composerOrbDidChange() {
        storeOrbPosition()
        drawer?.renderDock()
        refreshEffects()
    }
    func composerOrbDidExpand(focus: Bool) {
        layoutComposerAssembly()
        drawer?.renderDock()
        rememberFrames()
        if focus, let composer = panels["composer"] {
            composer.focusForKeyboard()
            if let web = composer.moduleView as? WKWebView {
                web.evaluateJavaScript("document.querySelector('textarea')?.focus({preventScroll:true});true", completionHandler: nil)
            }
        }
    }
    func composerOrbDidSnapToEdge() {
        layoutComposerAssembly()
        drawer?.renderDock()
        screenEdge.landed()
        rememberFrames()
    }
    func composerOrbDidMove() {
        rememberFrames()
        drawer?.placeDock()
    }
    private let effects = ModuleEffects()
    private var appearanceObservers: [NSObjectProtocol] = []
    weak var drawer: MemberDrawer?
    var language = "zh" {
        didSet {
            for panel in panels.values {
                panel.language = language
            }
            drawer?.dockBar.language = language
        }
    }
    var editing = false {
        didSet {
            if oldValue != editing {
                if editing {
                    floatingDrag.cancel(at: pointerLocation())
                    edgeControllers.forEach { $0.restoreForLayout() }
                    orbControllers.forEach { $0.restoreForLayout() }
                }
                layoutComposerAssembly()
                rememberFrames()
            }
            panels.values.forEach { $0.editing = editing }
            drawer?.editDock(editing)
            updateEdgeActivity()
            syncAllOrbMonitors()
            if !editing {
                effects.hideFeedback()
                effects.hideLabel()
            }
            refreshEffects()
        }
    }
    func joint(between a: String, _ b: String) -> NSPanel? { effects.joint(a, b) }
    var dropNotice:NSPanel? { effects.visibleFeedback }
    var liquidPreview: NSPanel? { effects.liquidPanel.isVisible ? effects.liquidPanel : nil }
    func shadow(of id: String) -> NSWindow? { effects.shadow(group: placements[id]?.group ?? "piece:" + id) }
    private var lastEdges:[String:[String]]=[:]
    private static func fusedSide(_ panel: CGRect, against neighbor: CGRect) -> String? {
        if abs(panel.maxY - neighbor.minY) < 2,
           neighbor.minX <= panel.minX + 2, neighbor.maxX >= panel.maxX - 2 { return "top" }
        if abs(panel.minY - neighbor.maxY) < 2,
           neighbor.minX <= panel.minX + 2, neighbor.maxX >= panel.maxX - 2 { return "bottom" }
        if abs(panel.maxX - neighbor.minX) < 2,
           neighbor.minY <= panel.minY + 2, neighbor.maxY >= panel.maxY - 2 { return "right" }
        if abs(panel.minX - neighbor.maxX) < 2,
           neighbor.minY <= panel.minY + 2, neighbor.maxY >= panel.maxY - 2 { return "left" }
        return nil
    }
    private func syncFusedEdges() {
        var edges:[String:[String]]=[:]
        if !editing {
            let grouped = Dictionary(
                grouping: panels.filter { $0.value.isVisible && $0.value.alphaValue > 0 && placements[$0.key]?.group != nil },
                by: { placements[$0.key]!.group! }
            )
            for (_, entries) in grouped {
                guard let sample = entries.first?.key,
                      !edgeController(for: sample).tucked,
                      !orbController(for: sample).collapsed
                else { continue }
                let group = Dictionary(uniqueKeysWithValues: entries)
                let isComposerGroup = group["composer"] != nil
                for (key, panel) in group {
                    var sides: [String] = []
                    for (other, q) in group where other != key && ModuleEffects.seam(panel.frame, q.frame) != nil {
                        if let side = Self.fusedSide(panel.frame, against: q.frame) {
                            sides.append(side)
                        }
                    }
                    if isComposerGroup {
                        for r in drawer?.attachedFrames ?? [] where ModuleEffects.seam(panel.frame, r) != nil {
                            if let side = Self.fusedSide(panel.frame, against: r) {
                                sides.append(side)
                            }
                        }
                    }
                    if !sides.isEmpty { edges[key] = Array(Set(sides)).sorted() }
                }
                if isComposerGroup, let drawer, drawer.composer != nil, drawer.isVisible, !drawer.isFreeFloatingMembers {
                    var sides: [String] = []
                    let targets = group.values.map(\.frame)
                        + (drawer.dockDetailPanel.flatMap { $0.isVisible ? [$0.frame] : nil } ?? [])
                    for r in targets where ModuleEffects.seam(drawer.frame, r) != nil {
                        if let side = Self.fusedSide(drawer.frame, against: r) {
                            sides.append(side)
                        }
                    }
                    if !sides.isEmpty { edges["members"] = Array(Set(sides)).sorted() }
                }
            }
        }
        if edges != lastEdges { lastEdges=edges;invoke?("fusedEdges",edges) }
    }
    private func composerTextFit(_ panel: ModulePanel) -> ComposerTextFit {
        func logicalFrame(_ id: String, _ panel: ModulePanel) -> CGRect {
            orbController(for: id).expandedFrame(id) ?? edgeController(for: id).expandedFrame(id) ?? panel.frame
        }
        let frame = logicalFrame("composer", panel)
        let group = composerGroup
        let dock = drawer?.attachedFrames ?? []
        let side = dock.isEmpty ? nil : drawer?.dockSide
        let space = DisplayGeometry.hostScreen(for: frame, among: displayProvider())?.visible ?? frame
        let neighbors = group.compactMap { $0.key == "composer" ? nil : logicalFrame($0.key, $0.value) }
        let obstacles = panels.compactMap { group[$0.key] == nil && $0.value.isVisible ? $0.value.frame : nil }
        return ComposerTextFit(composer: frame, neighbors: neighbors, dock: dock, side: side,
                               obstacles: obstacles, screen: space)
    }

    private weak var lastLimitPanel: ModulePanel?
    private var lastPanelLimit: CGFloat?
    private func syncComposerPanelLimit() {
        guard let panel = panels["composer"] else { return }
        let limit = composerTextFit(panel).limit
        if lastLimitPanel !== panel || lastPanelLimit != limit {
            lastLimitPanel = panel
            lastPanelLimit = limit
            invoke?("composerPanelLimit", limit)
        }
    }

    func handleEscape(in window: NSWindow?) {
        if (window?.firstResponder as? NSTextInputClient)?.hasMarkedText() == true { return }
        edgeControllers.forEach { $0.escape() }
        orbControllers.forEach { $0.escape() }
    }

    private func refreshEffects() {
        if mouseWatch == nil && !panels.isEmpty {
            escapeMonitor = NSEvent.addLocalMonitorForEvents(matching:.keyDown) { [weak self] event in
                if event.keyCode == 53 {
                    self?.handleEscape(in: event.window)
                }
                return event
            }
            mouseWatch = MouseWatch.shared.add { [weak self] in self?.updateHitRegions() }
        }
        if panels.isEmpty, let mouseWatch {
            if let escapeMonitor { NSEvent.removeMonitor(escapeMonitor); self.escapeMonitor = nil }
            MouseWatch.shared.remove(mouseWatch)
            self.mouseWatch = nil
        }
        updateHitRegions()
        drawer?.syncMemberColumn()
        syncFusedEdges()
        syncComposerPanelLimit()
        effects.attachedFrames=drawer?.attachedFrames ?? []
        effects.sync(panels, groups: placements.compactMapValues(\.group), editing: editing)
    }
    private func split(_ a: String, _ b: String) {
        guard let group = placements[a]?.group, placements[b]?.group == group, let first = panels[a],
            let second = panels[b]
        else { return }
        let oldEdge = edgeController(for:a)
        oldEdge.reset()
        orbController(for: a).reset()
        persistEdge(nil,tucked:false,anchor:oldEdge.anchor)
        let keys = Set(panels.keys.filter { placements[$0]?.group == group })
        var detached: Set<String> = [b]
        var stack = [b]
        while let k = stack.popLast() {
            for next in keys.subtracting(detached).subtracting([a]) {
                if let l = panels[k], let r = panels[next], ModuleEffects.seam(l.frame, r.frame) != nil {
                    detached.insert(next)
                    stack.append(next)
                }
            }
        }
        let seam = ModuleEffects.seam(first.frame, second.frame)
        let dx: CGFloat = seam?.1 == true ? (first.frame.midX < second.frame.midX ? 14 : -14) : 0
        let dy: CGFloat = dx == 0 ? (first.frame.midY < second.frame.midY ? 14 : -14) : 0
        effects.bridge(second.frame.offsetBy(dx:dx,dy:dy),toward:[first.frame]);effects.finishBridge()
        let newGroup = UUID().uuidString
        var targets: [String: CGRect] = [:]
        for key in detached {
            placements[key]?.group = detached.count > 1 ? newGroup : nil
            if let p = panels[key] { targets[key] = p.frame.offsetBy(dx: dx, dy: dy) }
        }
        restoreUndockedWidths()
        rememberFrames(finalFrames: targets)
        syncAllOrbMonitors()
        for (key, r) in targets {
            panels[key]?.settle(at: r.origin, motion: "peel") { [weak self] in self?.refreshEffects() }
        }
    }

    func load(reset: Bool = false, force: Bool = false) {
        guard fleetFeatures.modules.enabled(in: store) else { placements = [:]; sync(); return }
        let displays = displayProvider()
        let key = ScreenTopology.key(for: displays)
        if reset {
            store.removeObject(forKey: storageKey)
            store.removeObject(forKey: Self.orbRestKey)
            store.removeObject(forKey: Self.groupOrbRestKey)
        }
        guard !displays.isEmpty else { return }
        for panel in panels.values { panel.constraintDisplays = displays }
        if !reset && !force && key == topology {
            // visibleFrame can change while the display IDs and full frames stay identical.
            var changed = false
            for (id, panel) in panels where !panel.edgeTransition {
                let fitted = ModuleLayout.visibleFrame(panel.frame, anchoredAt: panel.frame, screens: displays)
                if fitted != panel.frame {
                    panel.setFrame(fitted, display: true)
                    placements[id]?.rect = .init(panel.frame)
                    changed = true
                }
            }
            if changed { save(); refreshEffects() }
            return
        }
        clearEdges()
        let entries = savedTopologies
        let last = topology.isEmpty ? store.string(forKey: "fleet.modules.lastTopology") : topology
        let fallback = last.flatMap { entries[$0] } ?? entries.keys.sorted().first.flatMap { entries[$0] }
        topology = key
        let data = (entries[key] ?? fallback) as? Data
        placements = data.flatMap { try? JSONDecoder().decode([String: ModulePlacement].self, from: $0) } ?? [:]
        if let move=placements["move"], let composer=placements["composer"], move.desktop==composer.desktop,
           composer.rect.cgRect.contains(CGPoint(x:move.rect.cgRect.midX,y:move.rect.cgRect.midY)) {
            placements.removeValue(forKey:"move")
        }
        for id in ["attachFile","attachImage","send"] { placements.removeValue(forKey:id) }
        if entries[key] == nil { placements=ModuleLayout.fitOnRemainingDisplays(placements,screens:displays) }
        performAssemblyBatch {
            for (id, entry) in placements where entry.desktop {
                let fitted = ModuleLayout.visibleFrame(entry.rect.cgRect, anchoredAt: entry.rect.cgRect, screens: displays)
                placements[id]?.rect = .init(fitted)
                panels[id]?.setFrame(fitted, display: true)
            }
        }
        loadOrbPosition(fallbackTopology: last)
        if !placements.isEmpty { save() }
        sync()
    }

    private func storeOrbPosition() {
        guard !topology.isEmpty else { return }
        var map = store.dictionary(forKey: Self.orbRestKey) ?? [:]
        if let place = composerOrb.restingPlace, let data = try? JSONEncoder().encode(place) {
            map[topology] = data
        } else {
            map.removeValue(forKey: topology)
        }
        if map.isEmpty { store.removeObject(forKey: Self.orbRestKey) }
        else { store.set(map, forKey: Self.orbRestKey) }

        var groupMap = store.dictionary(forKey: Self.groupOrbRestKey) ?? [:]
        let otherPlaces = otherOrbs.compactMapValues(\.restingPlace)
        if !otherPlaces.isEmpty, let data = try? JSONEncoder().encode(otherPlaces) {
            groupMap[topology] = data
        } else {
            groupMap.removeValue(forKey: topology)
        }
        if groupMap.isEmpty { store.removeObject(forKey: Self.groupOrbRestKey) }
        else { store.set(groupMap, forKey: Self.groupOrbRestKey) }
    }

    private func loadOrbPosition(fallbackTopology: String?) {
        let map = store.dictionary(forKey: Self.orbRestKey) ?? [:]
        let screens = displayProvider()
        var seen: Set<String> = []
        var loadedComposer = false
        for key in [topology, fallbackTopology].compactMap({ $0 }) where !key.isEmpty && seen.insert(key).inserted {
            guard let data = map[key] as? Data,
                  let place = try? JSONDecoder().decode(ComposerOrb.RestingPlace.self, from: data) else { continue }
            if let id = place.screenID, !screens.contains(where: { $0.id == id }) { continue }
            composerOrb.adoptResting(place)
            loadedComposer = true
            if key != topology { storeOrbPosition() }
            break
        }
        if !loadedComposer { composerOrb.adoptResting(nil) }

        let groupMap = store.dictionary(forKey: Self.groupOrbRestKey) ?? [:]
        var seenGroups: Set<String> = []
        for key in [topology, fallbackTopology].compactMap({ $0 }) where !key.isEmpty && seenGroups.insert(key).inserted {
            guard let data = groupMap[key] as? Data,
                  let places = try? JSONDecoder().decode([String: ComposerOrb.RestingPlace].self, from: data) else { continue }
            for (anchor, place) in places {
                if let id = place.screenID, !screens.contains(where: { $0.id == id }) { continue }
                let controller = otherOrbs[anchor] ?? {
                    let created = ComposerOrb(anchor: anchor)
                    created.owner = self
                    otherOrbs[anchor] = created
                    return created
                }()
                controller.adoptResting(place)
            }
            if key != topology { storeOrbPosition() }
            break
        }
    }

    static let providerCatalogKey = "fleet.quota.providers"
    static let pinnedProvidersKey = "fleet.quota.pinnedProviders"
    static let hiddenProvidersKey = "fleet.quota.hiddenProviders"
    private var quotaAvailable = true
    private var lastQuotaGroup: Bool?
    private func syncQuota(force: Bool = false) {
        let joined = placements["composer"]?.group != nil && placements["quota"]?.group == placements["composer"]?.group
        guard force || joined != lastQuotaGroup else { return }
        lastQuotaGroup = joined
        if let quota=panels["quota"] {
            let wasVisible = quota.isVisible
            let hidden = edgeController(for: "quota").tucked || orbController(for: "quota").collapsed
            if joined && !ComposerAccessory.quota.visible(in:store) { quota.orderOut(nil) }
            else if !quota.isVisible && quotaAvailable {
                if hidden {
                    quota.edgeTransition = true
                    quota.alphaValue = 0
                    quota.ignoresMouseEvents = true
                }
                quota.orderFrontRegardless()
            }
            if quota.isVisible != wasVisible { refreshEffects() }
        }
        invoke?("quotaDock",["joined":joined,"hidden":store.stringArray(forKey:Self.hiddenProvidersKey) ?? [], "pinned":store.stringArray(forKey:Self.pinnedProvidersKey) ?? []])
        if joined, let panel=panels["quota"],let composer=panels["composer"],panel.frame.height != 28 {
            let sideBySide = ModuleEffects.seam(composer.frame, panel.frame)?.1 == true
            fitContent("quota",size:CGSize(width:sideBySide ? panel.frame.width : composer.frame.width,height:28))
        }
    }

    static let memberCollapsedKey = "fleet.modules.memberCollapsed"
    static let memberCollapsedHeight: CGFloat = 34
    private var lastMemberDock: (joined: Bool, collapsed: Bool, edge: String)?
    private var memberJoinedToComposer: Bool {
        placements["composer"]?.desktop == true
            && placements["member"]?.desktop == true
            && placements["composer"]?.group != nil
            && placements["member"]?.group == placements["composer"]?.group
    }
    private var memberCollapsedPreference: Bool { store.bool(forKey: Self.memberCollapsedKey) }
    private var memberCollapsedActive: Bool { memberJoinedToComposer && memberCollapsedPreference }

    private func memberComposerEdge() -> String {
        guard let member = panels["member"]?.frame ?? placements["member"]?.rect.cgRect,
              let composer = panels["composer"]?.frame ?? placements["composer"]?.rect.cgRect
        else { return "bottom" }
        if member.minY >= composer.maxY - 2 { return "bottom" }
        if member.maxY <= composer.minY + 2 { return "top" }
        if member.maxX <= composer.minX + 2 { return "right" }
        if member.minX >= composer.maxX - 2 { return "left" }
        if abs(member.midY - composer.midY) >= abs(member.midX - composer.midX) {
            return member.midY >= composer.midY ? "bottom" : "top"
        }
        return member.midX <= composer.midX ? "right" : "left"
    }

    private func syncMemberDock(force: Bool = false) {
        let joined = memberJoinedToComposer
        let collapsed = joined && memberCollapsedPreference
        let edge = joined ? memberComposerEdge() : ""
        if !force, let last = lastMemberDock,
           last.joined == joined, last.collapsed == collapsed, last.edge == edge { return }
        lastMemberDock = (joined, collapsed, edge)
        invoke?("memberDock", ["joined": joined, "collapsed": collapsed, "edge": edge])
        if joined, collapsed, let panel = panels["member"],
           abs(panel.frame.height - Self.memberCollapsedHeight) > 0.5
        {
            applyMemberDrawerState(collapsed: true, persist: false)
        }
    }

    private func applyMemberDrawerState(collapsed: Bool, persist: Bool) {
        if persist { store.set(collapsed, forKey: Self.memberCollapsedKey) }
        guard memberJoinedToComposer, let panel = panels["member"], let composer = panels["composer"] else {
            syncMemberDock(force: true)
            return
        }
        let edge = memberComposerEdge()
        let old = panel.frame
        let minExpanded = ModuleAppearance.piece("member")?.minHeight ?? 280
        let targetHeight: CGFloat
        if collapsed {
            if placements["member"]?.expandedHeight == nil && old.height > Self.memberCollapsedHeight + 1 {
                placements["member"]?.expandedHeight = max(old.height, minExpanded)
            }
            targetHeight = Self.memberCollapsedHeight
        } else {
            targetHeight = placements["member"]?.expandedHeight ?? ModuleAppearance.piece("member")?.height ?? 480
            placements["member"]?.expandedHeight = nil
        }
        if !screenEdge.tucked && !composerOrb.collapsed {
            let visible = DisplayGeometry.hostScreen(for: old, among: displayProvider())?.visible ?? old
            // The edge facing the editor is fixed, even when there is less than
            // the preferred chat height left above or below it.
            let upperHeadroom = composerGroup.compactMap { key, other in
                key != "member" && key != "composer" && other.frame.minY >= old.maxY - 2 ? other.frame.maxY - old.maxY : nil
            }.max() ?? 0
            let lowerHeadroom = composerGroup.compactMap { key, other in
                key != "member" && key != "composer" && other.frame.maxY <= old.minY + 2 ? old.minY - other.frame.minY : nil
            }.max() ?? 0
            let available: CGFloat
            switch edge {
            case "bottom": available = visible.maxY - upperHeadroom - old.minY
            case "top": available = old.maxY - (visible.minY + lowerHeadroom)
            default: available = visible.height
            }
            let sideBySide = edge == "left" || edge == "right"
            let height = min(targetHeight, max(1, available))
            let target = CGRect(x: old.minX, y: edge == "top" ? old.maxY - height : old.minY,
                                width: sideBySide ? old.width : composer.frame.width, height: height)
            isLayingOutAssembly = true
            shiftSeamNeighbors(of: "member", from: old, to: target, excluding: ["composer"])
            panel.setFrame(target, display: true)
            alignComposerGroup()
            isLayingOutAssembly = false
            drawer?.placeDock()
            rememberFrames()
        } else {
            save()
        }
        syncMemberDock(force: true)
    }

    static func providerMenu(in defaults: UserDefaults, target: AnyObject, action: Selector) -> NSMenu {
        let menu=NSMenu()
        let hidden=Set(defaults.stringArray(forKey:hiddenProvidersKey) ?? [])
        for name in defaults.stringArray(forKey:providerCatalogKey) ?? [] {
            let item=menu.addItem(withTitle:name,action:action,keyEquivalent:"")
            item.representedObject=name;item.target=target;item.state=hidden.contains(name) ? .off : .on
        }
        return menu
    }
    static func toggleProvider(_ sender:NSMenuItem,in defaults:UserDefaults) {
        guard let name=sender.representedObject as? String else { return }
        var hidden=Set(defaults.stringArray(forKey:hiddenProvidersKey) ?? [])
        if hidden.contains(name) { hidden.remove(name) } else { hidden.insert(name) }
        defaults.set(hidden.sorted(),forKey:hiddenProvidersKey)
    }
    @objc private func pinProvider(_ item:NSMenuItem) {
        var names=Set(store.stringArray(forKey:Self.pinnedProvidersKey) ?? [])
        if !names.insert(item.title).inserted {names.remove(item.title)}
        store.set(names.sorted(),forKey:Self.pinnedProvidersKey);syncQuota(force:true)
    }
    @objc private func providerTapped(_ sender:NSMenuItem) {
        Self.toggleProvider(sender,in:store); syncQuota(force:true)
    }

    func accessoryMenu(for anchor: String = "composer") -> NSMenu {
        let menu = NSMenu()
        let moveItem = menu.addItem(
            withTitle: editing ? L("退出移动", "Exit Move Mode", language) : L("移动模式", "Move Mode", language),
            action: #selector(toggleMoveModeFromMenu), keyEquivalent: "")
        moveItem.target = self
        moveItem.state = editing ? .on : .off
        if anchor != "composer" {
            if !moduleGroup(anchor).isEmpty {
                let back = menu.addItem(
                    withTitle: L("放回主窗口", "Return to Window", language),
                    action: #selector(returnGroupHome(_:)), keyEquivalent: "")
                back.target = self
                back.representedObject = anchor
            }
            return menu
        }
        if panels["composer"] != nil {
            let back = menu.addItem(
                withTitle: L("放回主窗口", "Return to Window", language),
                action: #selector(returnComposerHome), keyEquivalent: "")
            back.target = self
        }
        menu.addItem(.separator())
        if let drawer, drawer.composer != nil {
            let sideMenu = NSMenu()
            let sides: [(SeamDetector.Edge, String, String)] = [
                (.left, "左侧", "Left"),
                (.right, "右侧", "Right"),
                (.top, "上方", "Top"),
                (.bottom, "下方", "Bottom"),
            ]
            for (side, zh, en) in sides {
                let item = sideMenu.addItem(withTitle: L(zh, en, language), action: #selector(chooseDockSide(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = side.rawValue
                item.state = (!drawer.isFreeFloatingMembers && drawer.dockSide == side) ? .on : .off
            }
            let sideRoot = NSMenuItem(title: L("成员栏位置", "Member bar position", language), action: nil, keyEquivalent: "")
            sideRoot.submenu = sideMenu
            menu.addItem(sideRoot)
        }
        let title = L("浮框显示项", "Composer accessories", language)
        let group = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        let list = NSMenu()
        for item in ComposerAccessory.allCases where item != .handoff && item != .move {
            let choice = list.addItem(withTitle: item.title(language), action: #selector(toggleAccessory(_:)), keyEquivalent: "")
            choice.target = self
            choice.representedObject = item.rawValue
            choice.state = item.visible(in: store) ? .on : .off
        }
        let providers=NSMenuItem(title:L("吸附额度显示哪几家","Quota providers",language),action:nil,keyEquivalent:"")
        providers.submenu=Self.providerMenu(in:store,target:self,action:#selector(providerTapped(_:)))
        list.addItem(providers)
        let pins=NSMenuItem(title:L("钉在额度条","Pin to quota strip",language),action:nil,keyEquivalent:"")
        let submenu=NSMenu(), pinned=store.stringArray(forKey:Self.pinnedProvidersKey) ?? []
        for name in store.stringArray(forKey:Self.providerCatalogKey) ?? [] {
            let item=submenu.addItem(withTitle:name,action:#selector(pinProvider(_:)),keyEquivalent:"")
            item.target=self;item.state=pinned.contains(name) ? .on : .off
        }
        pins.submenu=submenu;list.addItem(pins)
        group.submenu = list
        menu.addItem(group)
        if onOpenSettings != nil {
            menu.addItem(.separator())
            let settingsItem = menu.addItem(
                withTitle: L("打开设置…", "Settings…", language),
                action: #selector(openSettingsFromMenu), keyEquivalent: "")
            settingsItem.target = self
        }
        return menu
    }
    @objc private func toggleMoveModeFromMenu() {
        if let onToggleMoveMode { onToggleMoveMode() }
        else if editing { invoke?("exit", nil) }
    }
    @objc private func openSettingsFromMenu() {
        onOpenSettings?()
    }
    @objc private func returnComposerHome() {
        let ids = Array(composerGroup.keys)
        home(ids.isEmpty ? ["composer"] : ids)
    }
    @objc private func returnGroupHome(_ sender: NSMenuItem) {
        guard let anchor = sender.representedObject as? String else { return }
        let ids = Array(moduleGroup(anchor).keys)
        home(ids.isEmpty ? [anchor] : ids)
    }
    @objc private func chooseDockSide(_ sender: NSMenuItem) {
        guard let raw = sender.representedObject as? String, let side = SeamDetector.Edge(rawValue: raw) else { return }
        drawer?.attachMembersToSide(side)
    }
    @objc private func toggleAccessory(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String, let item = ComposerAccessory(rawValue: key) else { return }
        item.set(!item.visible(in: store), in: store)
        syncAccessories()
    }
    func applyMotionSettings() {
        edgeControllers.forEach { $0.autoHide = fleetFeatures.edgeTuck.enabled(in: store) }
        let motion = fleetFeatures.joinMotion.enabled(in: store)
        effects.motion = motion
        panels.values.forEach { $0.joinMotion = motion }
        drawer?.renderDock()
    }

    func syncAccessories() {
        syncQuota(force:true)
        syncMemberDock(force:true)
        (client as? ClientWindow)?.bridge.invoke("FleetClient", "accessoryVisibility",
            Dictionary(uniqueKeysWithValues: ComposerAccessory.allCases.map { ($0.rawValue, $0.visible(in: store) && ($0 != .members || fleetFeatures.memberBar.enabled(in: store))) }))
        if drawer?.composer != nil { drawer?.renderDock() }
    }
    func sync() {
        syncAccessories()
        floatingPin.push(to: self)
        var displayed = placements
        if !fleetFeatures.floatingComposer.enabled(in: store) { displayed.removeValue(forKey: "composer") }
        guard let data = try? JSONEncoder().encode(displayed),
            let json = try? JSONSerialization.jsonObject(with: data)
        else { return }
        terminalChanged?()
        invoke?("restore", json)
    }

    private func save() {
        var entries = store.dictionary(forKey: storageKey) ?? [:]
        entries[topology] = try? JSONEncoder().encode(placements)
        store.set(entries, forKey: storageKey)
        store.set(topology,forKey:"fleet.modules.lastTopology")
        syncQuota()
        syncMemberDock()
    }

    func webView(
        _ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
        for action: WKNavigationAction, windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        guard webView === web, action.sourceFrame.isMainFrame, webView.url?.lastPathComponent == "client.html",
            action.targetFrame == nil, ["", "about:blank"].contains(action.request.url?.absoluteString ?? ""),
            editing || placements.values.contains(where: \.desktop)
        else { return nil }
        bridge?.prepareLogging(on: configuration, sharing: web?.configuration.userContentController)
        let view = ComposerFileDropWebView(frame: .zero, configuration: configuration)
        view.setValue(false, forKey: "drawsBackground")
        view.underPageBackgroundColor = .clear
        view.navigationDelegate = self
        view.uiDelegate = self
        childViews.add(view)
        pending[ObjectIdentifier(view)] = ModulePanel(view: view)
        return view
    }

    func webView(
        _ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping @MainActor @Sendable ([URL]?) -> Void
    ) {
        let imagesOnly = pendingFilePickImagesOnly
        pendingFilePickImagesOnly = false
        cancelActiveOpenPanel()
        wakeComposerForDock()
        openPanelActive = true
        updateEdgeActivity()
        syncAllOrbMonitors()

        let token = UUID()
        activeOpenPanelToken = token
        activeOpenPanelWebView = webView
        var settled = false
        let finish: @MainActor ([URL]?) -> Void = { [weak self] urls in
            guard !settled else { return }
            settled = true
            if let self, self.activeOpenPanelToken == token {
                self.activeOpenPanelToken = nil
                self.activeOpenPanelWebView = nil
                self.activeOpenPanelDismiss = nil
                self.openPanelActive = false
                self.updateEdgeActivity()
                self.syncAllOrbMonitors()
            }
            completionHandler(urls)
        }

        let request = FilePickerRequest(
            allowsMultipleSelection: parameters.allowsMultipleSelection,
            allowsDirectories: parameters.allowsDirectories,
            imagesOnly: imagesOnly,
            hostWindow: webView.window
        )
        if let presentOpenPanel {
            let dismiss = presentOpenPanel(request, finish)
            if !settled && activeOpenPanelToken == token {
                activeOpenPanelDismiss = {
                    dismiss()
                    finish(nil)
                }
            }
            return
        }

        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = request.allowsDirectories
        panel.allowsMultipleSelection = request.allowsMultipleSelection
        panel.resolvesAliases = true
        if request.imagesOnly {
            panel.allowedContentTypes = [.image]
        }
        // Present as an independent floating open panel instead of a sheet attached
        // to a borderless nonactivating ModulePanel, so hiding/focus transitions
        // can never strand WebKit's open-panel completion listener.
        panel.level = NSWindow.Level(rawValue: max(panel.level.rawValue, NSWindow.Level.floating.rawValue + 1))
        activeOpenPanelDismiss = { [weak panel] in
            panel?.cancel(nil)
            finish(nil)
        }
        if !PreviewCapture.requested {
            NSApp.activate()
        }
        panel.begin { response in
            MainActor.assumeIsolated {
                finish(response == .OK ? panel.urls : nil)
            }
        }
        panel.orderFrontRegardless()
    }

    func cancelActiveOpenPanel() {
        guard let dismiss = activeOpenPanelDismiss else { return }
        activeOpenPanelDismiss = nil
        dismiss()
    }

    func webView(
        _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = action.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.scheme == "about" {
            // These are live nodes adopted from the opener. Reloading about:blank would erase them.
            decisionHandler(action.navigationType != .reload ? .allow : .cancel)
            return
        }
        guard action.navigationType == .linkActivated else {
            decisionHandler(.cancel)
            return
        }
        if url.scheme == "fleet-delivery" {
            if action.sourceFrame.isMainFrame,
               let path = String(url.absoluteString.dropFirst("fleet-delivery:".count)).removingPercentEncoding {
                DeliveredFile.open(path, using: bridge?.openDeliveredFile ?? { NSWorkspace.shared.open($0) })
            }
            decisionHandler(.cancel)
            return
        }
        if WebNavigation.decide(url: url, webDirectory: nil, userActivatedLink: true) == .openExternally {
            _ = openExternalURL(url)
        }
        decisionHandler(.cancel)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        FleetLog.error(FleetLog.webContent, "网页进程退出 页面 \(WebErrorLog.pageName(url: webView.url, fallback: nil))")
        guard childViews.contains(webView), let web, !web.isLoading else { return }
        web.reload()
    }

    func discardWebPanels() {
        cancelActiveOpenPanel()
        // The new client document will create its own children from placements.
        // Retire the old generation without changing the saved layout or the native terminal.
        let children = childViews.allObjects
        guard !children.isEmpty else { return }
        for child in children {
            child.navigationDelegate = nil
            child.uiDelegate = nil
            webViewDidClose(child)
            child.evaluateJavaScript("window.close()", completionHandler: nil)
        }
        pointers.removeAll()
        dragOrigins.removeAll()
        startingPartFrames.removeAll()
        editingModules.removeAll()
        refreshEffects()
    }

    func webViewDidClose(_ webView: WKWebView) {
        if activeOpenPanelWebView === webView {
            cancelActiveOpenPanel()
        }
        childViews.remove(webView)
        drawer?.releaseWebView(webView)
        if detail?.moduleView === webView {
            detail?.orderOut(nil)
            detail = nil
            detailAnchor = nil
            if let detailMonitor {
                NSEvent.removeMonitor(detailMonitor)
                self.detailMonitor = nil
            }
        }
        pending.removeValue(forKey: ObjectIdentifier(webView))?.orderOut(nil)
        if let id = panels.first(where: { $0.value.moduleView === webView })?.key {
            if floatingDrag.isDragging(id) {
                floatingDrag.cancel(at: pointerLocation())
            }
            edgeController(for:id).reset()
            orbController(for: id).reset()
            if id == "composer" {
                drawer?.dock(to:nil)
            }
            editingModules.remove(id)
            panels.removeValue(forKey: id)?.orderOut(nil)
            syncAllOrbMonitors()
            if id == "member" || id == "composer" { syncMemberDock(force: true) }
            if id == "member" { onMemberPanelStateChanged?(nil) }
        }
    }

    private func rect(_ body: [String: Any]) -> CGRect? {
        guard let x = body["x"] as? Double, let y = body["y"] as? Double,
            let w = body["width"] as? Double, let h = body["height"] as? Double,
            [x, y, w, h].allSatisfy(\.isFinite), w > 0, h > 0
        else { return nil }
        return CGRect(x: x, y: y, width: w, height: h)
    }

    private func desktopFrame(for r: CGRect, in web: WKWebView, client: NSWindow) -> CGRect {
        let y = web.isFlipped ? r.minY : web.bounds.height - r.minY
        let top = client.convertPoint(toScreen: web.convert(CGPoint(x: r.minX, y: y), to: nil))
        return CGRect(x: top.x, y: top.y - r.height, width: r.width, height: r.height)
    }

    func receive(_ body: [String: Any], source: WKWebView) {
        guard let id = body["id"] as? String, !id.isEmpty, id.count <= 100,
            let command = body["command"] as? String
        else { return }
        if command == "prepareFilePick", source === web || childViews.contains(source) {
            let wasOpen = openPanelActive
            let imagesOnly = body["imagesOnly"] as? Bool == true
            let inputId = body["inputId"] as? String ?? ""
            cancelActiveOpenPanel()
            pendingFilePickImagesOnly = imagesOnly
            wakeComposerForDock()
            if wasOpen, ["sayFile", "sayImg", "memberFile", "memberImg"].contains(inputId) {
                // If WebContent dropped the synchronous input.click() while the prior
                // FileChooser cancellation was still in flight, retry once it settles.
                Task { @MainActor [weak self, weak source] in
                    try? await Task.sleep(for: .milliseconds(40))
                    guard let self, let source, !self.openPanelActive else { return }
                    self.pendingFilePickImagesOnly = imagesOnly
                    _ = try? await source.evaluateJavaScript("document.getElementById('\(inputId)')?.click(); true")
                }
            }
            return
        }
        if command == "dockContent", id == "composer", panels[id] != nil,
           pending.removeValue(forKey: ObjectIdentifier(source)) != nil {
            if body["kind"] as? String == "members" { drawer?.dockBar.install(source) }
            else if body["kind"] as? String == "bubbles" {
                if ComposerAccessory.bubbles.visible(in: store) { drawer?.setBubbleView(source) }
            } else if body["kind"] as? String == "planes" { drawer?.setPlaneView(source)
            } else { drawer?.setDockDetail(source) }
            return
        }
        if command == "usageDetail", let anchor = panels[id],
            let panel = pending.removeValue(forKey: ObjectIdentifier(source))
        {
            detail?.orderOut(nil)
            detailAnchor = id
            detail = panel
            let displays = displayProvider()
            let visible = DisplayGeometry.hostScreen(for:anchor.frame,among:displays)?.visible ?? anchor.frame
            let dialog = body["dialog"] as? Bool == true
            panel.moduleID = dialog ? "dialog" : "usage"
            let requestedWidth = (body["width"] as? CGFloat).flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? (dialog ? 440 : 600)
            let minHeight = (body["minHeight"] as? CGFloat).flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? 160
            let w = min(max(180, requestedWidth), visible.width)
            let h = min(visible.height, max(minHeight, min(540, body["height"] as? CGFloat ?? 360)))
            let x = min(max(anchor.frame.minX, visible.minX), visible.maxX - w)
            let y =
                anchor.frame.minY - h - 6 >= visible.minY
                ? anchor.frame.minY - h - 6 : min(visible.maxY - h, anchor.frame.maxY + 6)
            panel.level = floatingPin.detailLevel
            panel.setFrame(CGRect(x: x, y: y, width: w, height: h), display: true)
            panel.focusForKeyboard()
            if let detailMonitor { NSEvent.removeMonitor(detailMonitor) }
            detailMonitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) {
                [weak self, weak panel] event in
                if !dialog && event.window !== panel && event.window !== anchor { self?.invoke?("dismissUsage", nil) }
                return event
            }
            return
        }
        if command == "resizeDetail", let anchor = panels[id], let panel = detail, panel.moduleView === source {
            let displays = displayProvider()
            let visible = DisplayGeometry.hostScreen(for: anchor.frame, among: displays)?.visible ?? anchor.frame
            let dialog = body["dialog"] as? Bool == true
            let requestedWidth = (body["width"] as? CGFloat).flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? panel.frame.width
            let minHeight = (body["minHeight"] as? CGFloat).flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? 160
            let w = min(max(180, requestedWidth), visible.width)
            let h = min(visible.height, max(minHeight, min(540, body["height"] as? CGFloat ?? panel.frame.height)))
            let x = min(max(anchor.frame.minX, visible.minX), visible.maxX - w)
            let y =
                anchor.frame.minY - h - 6 >= visible.minY
                ? anchor.frame.minY - h - 6 : min(visible.maxY - h, anchor.frame.maxY + 6)
            let nextFrame = CGRect(x: x, y: y, width: w, height: h)
            if abs(panel.frame.width - nextFrame.width) > 0.5 || abs(panel.frame.height - nextFrame.height) > 0.5
                || abs(panel.frame.minX - nextFrame.minX) > 0.5 || abs(panel.frame.minY - nextFrame.minY) > 0.5
            {
                panel.setFrame(nextFrame, display: true)
                if dialog, !panel.isKeyWindow { panel.focusForKeyboard() }
            }
            return
        }
        if command == "attach", let panel = pending.removeValue(forKey: ObjectIdentifier(source)),
            let r = rect(body), let web, let client
        {
            guard fleetFeatures.modules.enabled(in: store), id != "composer" || fleetFeatures.floatingComposer.enabled(in: store), editing || placements[id]?.desktop == true else { return }
            let initial = startingPartFrames.removeValue(forKey:id) ?? desktopFrame(for: r, in: web, client: client)
            let frame = placements[id].flatMap { $0.desktop ? $0.rect.cgRect : nil } ?? initial
            install(panel, id: id, frame: frame, name: body["name"] as? String ?? id)
            pushWindowActivity()
            return
        }
        if command == "floatPin", source === web || childViews.contains(source), let pinned = body["pinned"] as? Bool {
            floatingPin.set(pinned, in: self)
            return
        }
        if command == "floatDrag", let phase = body["phase"] as? String, let panel = panels[id], panel.moduleView === source {
            if phase == "end" || phase == "cancel" {
                floatingDrag.receive(phase: phase, panel: panel, point: pointerLocation())
                return
            }
            if !editing, !PreviewCapture.floatingPlaneDemo, panel.isVisible, panel.alphaValue > 0.01 {
                floatingDrag.receive(phase: phase, panel: panel, point: pointerLocation())
            }
            return
        }
        guard source === web else { return }
        if command == "moduleFocus", panels[id] != nil {
            if body["typing"] as? Bool == true { editingModules.insert(id) }
            else { editingModules.remove(id) }
            updateEdgeActivity()
            return
        }
        if command == "focusPanel", let panel = panels[id], panel.isVisible, panel.alphaValue > 0.01,
           !edgeController(for: id).tucked, !orbController(for: id).collapsed
        {
            panel.focusForKeyboard()
            return
        }
        if command == "revealPanel", let panel = panels[id] {
            let orb = orbController(for: id)
            if orb.collapsed {
                orb.expand(focus: false, animated: true)
            }
            let edge = edgeController(for: id)
            if edge.tucked {
                edge.wake()
            }
            if panel.isVisible && panel.alphaValue > 0.01 {
                panel.orderFrontRegardless()
            }
            return
        }
        if command == "quotaCatalog", id == "quota", let names = body["names"] as? [String] {
            store.set(Array(names.filter { !$0.isEmpty && $0.count <= 120 }.prefix(100)),forKey:Self.providerCatalogKey)
            return
        }
        if command == "memberCollapsed", id == "member", let collapsed = body["collapsed"] as? Bool {
            applyMemberDrawerState(collapsed: collapsed, persist: true)
            return
        }
        if command == "composerMenu", id == "composer" {
            let menu = accessoryMenu()
            menu.popUp(positioning: nil, at: NSEvent.mouseLocation, in: nil)
            return
        }
        if command == "dockRail", id == "composer" {
            if body["mode"] as? String == "questions" {
                wakeComposerForDock()
            }
            drawer?.receiveDock(body)
            return
        }
        if command == "rejectDrop", editing {
            for (key, rect) in dragOrigins.removeValue(forKey: id) ?? [:] { panels[key]?.settleImmediately(rect) }
            refreshEffects()
            return
        }
        if command == "pointerTrack", editing, let x = body["x"] as? Double, let y = body["y"] as? Double,
            x.isFinite, y.isFinite, let web, let client
        {
            let local = CGPoint(x: x, y: web.isFlipped ? y : web.bounds.height - y)
            let screen = client.convertPoint(toScreen: web.convert(local, to: nil))
            var value = pointers[id] ?? PointerTrack(first: screen, point: screen, ended: false)
            value.point = screen
            value.ended = body["end"] as? Bool == true
            pointers[id] = value
            track(id)
            return
        }
        if command == "insideMany", editing, let entries = body["rects"] as? [String: [String: Any]] {
            var next = placements
            for (key, value) in entries {
                guard let r = rect(value), placements[key]?.desktop == true else { continue }
                next[key] = ModulePlacement(r, desktop: false, layer: value["layer"] as? Int ?? 1)
            }
            placements = next
            save()
            sync()
            return
        }
        if command == "partRegions", id=="composer", let panel=panels[id], let rows=body["parts"] as? [String:[String:Any]] {
            panel.parts=rows.compactMapValues(rect).mapValues { r in
                CGRect(x:r.minX,y:panel.frame.height-r.maxY,width:r.width,height:r.height)
            }
            return
        }
        if command == "silhouette", let panel = panels[id], let parts = body["rects"] as? [[String: Any]] {
            let list = parts.compactMap(rect).map {
                CGRect(x: $0.minX, y: panel.frame.height - $0.maxY, width: $0.width, height: $0.height)
            }
            if panel.silhouette != list {
                panel.silhouette = list
                refreshEffects()
            }
            return
        }
        if command == "home", let ids = body["ids"] as? [String] {
            home(ids)
            return
        }
        if command == "presentation", let panel = panels[id], let visible = body["visible"] as? Bool {
            if let name = body["name"] as? String { panel.title = name }
            panel.language = language
            if id == "quota" { quotaAvailable = visible }
            let visible = visible && !(id == "quota" && lastQuotaGroup == true && !ComposerAccessory.quota.visible(in:store))
            if visible != panel.isVisible {
                if visible {
                    if edgeController(for: id).tucked || orbController(for: id).collapsed {
                        panel.edgeTransition = true
                        panel.alphaValue = 0
                        panel.ignoresMouseEvents = true
                    }
                    panel.orderFrontRegardless()
                } else { panel.orderOut(nil) }
                refreshEffects()
            }
            return
        }
        if command == "fitNatural", id=="quota", lastQuotaGroup==true { return }
        if command == "fitHeight" || command == "fitNatural", let panel = panels[id],
            let height = body["height"] as? CGFloat, height.isFinite, height > 0
        {
            let rule = ModuleAppearance.piece(id)
            guard (command == "fitHeight" && id == "composer") || (command == "fitNatural" && rule?.resize == "") else {
                return
            }
            // A restored popup can report its temporary window width before AppKit installs it.
            if let measuredWidth = body["measuredWidth"] as? CGFloat,
               abs(measuredWidth - panel.moduleView.bounds.width) > 0.5 {
                if id == "composer" { invoke?("remeasureComposer", Double(panel.moduleView.bounds.width)) }
                return
            }
            let width = body["width"] as? CGFloat ?? panel.frame.width
            guard width.isFinite, width > 0 else { return }
            if command == "fitHeight", id == "composer",
               (panel.moduleView as? ComposerFileDropWebView)?.holdHeightMeasurement(body, from: source) == true { return }
            let space = DisplayGeometry.hostScreen(for:panel.frame,among:displayProvider())?.visible ?? panel.frame
            let effectiveWidth = placements[id]?.undockedWidth != nil ? panels["composer"]?.frame.width ?? width : width
            var allowedHeight = space.height
            var fromBottom = false
            if id == "composer", let minimum = body["minimumHeight"] as? CGFloat, minimum.isFinite {
                // The DOM may have measured before receiving the latest screen / group geometry.
                let fit = composerTextFit(panel)
                allowedHeight = min(allowedHeight, max(minimum, fit.limit))
                fromBottom = fit.fromBottom
            }
            let size = CGSize(width: min(effectiveWidth, space.width), height: min(height, allowedHeight))
            let current = orbController(for: id).expandedFrame(id) ?? edgeController(for: id).expandedFrame(id) ?? panel.frame
            if abs(current.width - size.width) > 0.5 || abs(current.height - size.height) > 0.5 {
                fitContent(id, size: size, fromBottom: fromBottom)
            }
            return
        }
        if command == "present" {
            if client?.isMiniaturized == true { client?.deminiaturize(nil) }
            client?.makeKeyAndOrderFront(nil)
            return
        }
        if command == "nativeOutside", editing, id == "terminal", let view = terminalView,
            let r = rect(body), let web, let client
        {
            view.removeFromSuperview()
            let frame = desktopFrame(for: r, in: web, client: client)
            install(ModulePanel(view: view), id: id, frame: frame, name: body["name"] as? String ?? id)
            terminalChanged?()
            return
        }
        if command == "retire" {
            if floatingDrag.isDragging(id) {
                floatingDrag.cancel(at: pointerLocation())
            }
            pointers[id] = nil
            edgeController(for:id).reset()
            orbController(for: id).reset()
            if id == "composer" {
                drawer?.dock(to:nil)
            }
            editingModules.remove(id)
            panels.removeValue(forKey: id)?.orderOut(nil)
            syncAllOrbMonitors()
            refreshEffects()
            if id == "member" || id == "composer" { syncMemberDock(force: true) }
            if id == "member" { onMemberPanelStateChanged?(nil) }
        } else if command == "inside", editing, let r = rect(body) {
            placements[id] = ModulePlacement(r, desktop: false, layer: body["layer"] as? Int ?? 0)
            if panels[id] != nil {
                rememberFrames(except: id)
                sync()
            } else {
                save()
                if id == "terminal" { terminalChanged?() }
            }
        }
    }

    func performAssemblyBatch(_ body: () -> Void) {
        let wasLaying = isLayingOutAssembly
        isLayingOutAssembly = true
        defer { isLayingOutAssembly = wasLaying }
        body()
    }

    private func layoutComposerAssembly(previousComposer: CGRect? = nil) {
        guard !isLayingOutAssembly else { return }
        isLayingOutAssembly = true
        defer { isLayingOutAssembly = false }
        alignComposerGroup(previous: previousComposer)
        drawer?.placeDock()
    }

    private func shiftComposerAssembly(by delta: CGPoint) {
        guard delta != .zero else { return }
        performAssemblyBatch {
            for panel in composerGroup.values {
                panel.setFrameOrigin(CGPoint(x: panel.frame.minX + delta.x, y: panel.frame.minY + delta.y))
            }
        }
        composerOrb.commitExpandedTranslation()
        rememberFrames()
    }

    private static func resizedGroupMemberFrame(
        id: String, old: CGRect, to size: CGSize, fromBottom: Bool, peers: [String: CGRect], overlap: CGFloat
    ) -> CGRect {
        if id == "composer" {
            return ComposerTextFit.resized(old, to: size, fromBottom: fromBottom)
        }
        let otherFrames = peers.compactMap { $0.key == id ? nil : $0.value }
        let horizontalParents = otherFrames.filter { ModuleEffects.seam(old, $0)?.1 == false }
        let hasLower = horizontalParents.contains { $0.midY < old.midY }
        let hasUpper = horizontalParents.contains { $0.midY > old.midY }
        let anchorBottom = fromBottom || (hasLower && !hasUpper)
        var resized = ComposerTextFit.resized(old, to: size, fromBottom: anchorBottom)
        if abs(size.width - old.width) > 0.5,
           let parent = horizontalParents.max(by: { $0.width < $1.width })
        {
            resized.origin.x = alignedHorizontalOrigin(
                old: old, width: size.width, initialParent: parent, targetParent: parent, overlap: overlap
            )
        }
        return resized
    }

    /// Propagate edge movement of `id` (`old` -> `new`) across all seam-connected neighbors in the same group.
    private func shiftSeamNeighbors(of id: String, from old: CGRect, to new: CGRect, excluding: Set<String> = []) {
        guard old != new, let group = placements[id]?.group else { return }
        let members = panels.filter { $0.key != id && !excluding.contains($0.key) && placements[$0.key]?.group == group }
        guard !members.isEmpty else { return }
        var remaining = Set(members.keys)
        for key in members.keys.sorted() {
            guard remaining.contains(key), let side = members[key], let seam = ModuleEffects.seam(old, side.frame) else {
                continue
            }
            var delta = CGPoint.zero
            if seam.1 {
                delta.x = side.frame.midX < old.midX ? new.minX - old.minX : new.maxX - old.maxX
            } else {
                delta.y = side.frame.midY < old.midY ? new.minY - old.minY : new.maxY - old.maxY
            }
            guard delta != .zero else { continue }
            var stack = [key]
            var branch = [key]
            remaining.remove(key)
            while let parent = stack.popLast() {
                guard let anchor = members[parent] else { continue }
                for child in remaining.sorted() {
                    if let p = members[child], ModuleEffects.seam(anchor.frame, p.frame) != nil {
                        remaining.remove(child)
                        stack.append(child)
                        branch.append(child)
                    }
                }
            }
            for child in branch {
                if let p = members[child] {
                    p.setFrameOrigin(CGPoint(x: p.frame.minX + delta.x, y: p.frame.minY + delta.y))
                }
            }
        }
    }

    /// Keep a stacked chat's editor-facing edge fixed when the display clips its far edge.
    private func fittedChat(_ rect: CGRect, beside target: CGRect, on panel: ModulePanel) -> CGRect {
        guard let screen = DisplayGeometry.hostScreen(for: target, among: panel.constraintDisplays)?.visible else { return rect }
        let above = rect.minY >= target.maxY
        let available = above ? screen.maxY - rect.minY : rect.maxY - screen.minY
        let height = min(rect.height, max(1, available))
        return CGRect(x: rect.minX, y: above ? rect.minY : rect.maxY - height, width: rect.width, height: height)
    }

    private func fitContentSilently(_ id: String, size: CGSize, fromBottom: Bool, current: (String) -> CGRect?) -> [String: CGRect]? {
        guard let panel = panels[id] else { return nil }
        let groupPanels = moduleGroup(id)
        var logical: [String: CGRect] = [:]
        for (key, p) in groupPanels {
            logical[key] = current(key) ?? placements[key]?.rect.cgRect ?? p.frame
        }
        guard let old = logical[id] else { return nil }
        let previous = fromBottom ? logical : nil
        let overlap = ModuleAppearance.length("overlap")
        let composerWidth = logical["composer"]?.width ?? size.width
        let width = placements[id]?.undockedWidth != nil ? composerWidth : size.width
        var new = Self.resizedGroupMemberFrame(
            id: id, old: old, to: CGSize(width: width, height: size.height),
            fromBottom: fromBottom, peers: logical, overlap: overlap
        )
        if id == "composer" && !fromBottom {
            let bottom = logical.values.map(\.minY).min() ?? old.minY
            let floor = DisplayGeometry.hostScreen(for: old, among: displayProvider())?.visible.minY ?? old.minY
            new.origin.y += max(0, floor - (bottom + min(0, new.minY - old.minY)))
        }
        new = ModuleLayout.visibleFrame(new, anchoredAt: old, screens: panel.constraintDisplays)
        var remaining = Set(logical.keys)
        remaining.remove(id)
        for key in logical.keys.sorted() {
            guard remaining.contains(key), let side = logical[key], let seam = ModuleEffects.seam(old, side) else { continue }
            var delta = CGPoint.zero
            if seam.1 {
                delta.x = side.midX < old.midX ? new.minX - old.minX : new.maxX - old.maxX
            } else {
                delta.y = side.midY < old.midY ? new.minY - old.minY : new.maxY - old.maxY
            }
            var stack = [key]
            var branch = [key]
            remaining.remove(key)
            while let parent = stack.popLast() {
                guard let anchor = logical[parent] else { continue }
                for child in remaining.sorted() {
                    if let r = logical[child], ModuleEffects.seam(anchor, r) != nil {
                        remaining.remove(child)
                        stack.append(child)
                        branch.append(child)
                    }
                }
            }
            for child in branch {
                if let r = logical[child] { logical[child] = r.offsetBy(dx: delta.x, dy: delta.y) }
            }
        }
        logical[id] = new
        if id == "composer" || (placements["composer"]?.group != nil && placements[id]?.group == placements["composer"]?.group),
           let composer = logical["composer"]
        {
            let gap: CGFloat = editing ? ModuleAppearance.length("gap") : 0
            let original = previous ?? logical
            var visited: Set<String> = ["composer"], queue = ["composer"]
            while !queue.isEmpty {
                let parent = queue.removeFirst()
                guard let initial = original[parent], let target = logical[parent] else { continue }
                for key in logical.keys.sorted() where !visited.contains(key) {
                    guard let oldRect = original[key], let seam = ModuleEffects.seam(initial, oldRect) else { continue }
                    visited.insert(key); queue.append(key)
                    var rect = logical[key] ?? oldRect
                    if Self.matchesComposerWidth(key, sideBySide: seam.1) {
                        if placements[key]?.undockedWidth == nil { placements[key]?.undockedWidth = oldRect.width }
                        rect.size.width = composer.width
                    } else if let savedWidth = placements[key]?.undockedWidth {
                        rect.size.width = savedWidth
                        placements[key]?.undockedWidth = nil
                    }
                    if key == "quota" { rect.size.height = 28 }
                    if key == "member" && memberCollapsedActive {
                        if placements[key]?.expandedHeight == nil && oldRect.height > Self.memberCollapsedHeight + 1 {
                            placements[key]?.expandedHeight = max(oldRect.height, ModuleAppearance.piece("member")?.minHeight ?? 280)
                        }
                        rect.size.height = Self.memberCollapsedHeight
                    }
                    if seam.1 {
                        rect.origin.x = oldRect.midX > initial.midX ? target.maxX + gap : target.minX - rect.width - gap
                        rect.origin.y = Self.alignedVerticalOrigin(
                            old: oldRect, height: rect.height, initialParent: initial, targetParent: target, overlap: overlap
                        )
                    } else if Self.matchesComposerWidth(key, sideBySide: false) && abs(target.width - composer.width) < 1 {
                        rect.origin.x = target.minX
                        rect.origin.y = oldRect.midY > initial.midY ? target.maxY + gap : target.minY - rect.height - gap
                    } else {
                        rect.origin.x = Self.alignedHorizontalOrigin(
                            old: oldRect, width: rect.width, initialParent: initial, targetParent: target, overlap: overlap
                        )
                        rect.origin.y = oldRect.midY > initial.midY ? target.maxY + gap : target.minY - rect.height - gap
                    }
                    if key == "member", !seam.1, let child = panels[key] {
                        rect = fittedChat(rect, beside: target, on: child)
                    }
                    logical[key] = rect
                }
            }
        }
        return logical
    }

    private func fitContentWhileTucked(_ id: String, size: CGSize, edge: ComposerScreenEdge, fromBottom: Bool) {
        guard let logical = fitContentSilently(id, size: size, fromBottom: fromBottom, current: { edge.expandedFrame($0) }) else { return }
        let wasLaying = isLayingOutAssembly
        isLayingOutAssembly = true
        edge.updateTuckedFrames(logical)
        isLayingOutAssembly = wasLaying
        rememberFrames(checkConnections: !fromBottom)
    }

    private func fitContentWhileCollapsed(_ id: String, size: CGSize, orb: ComposerOrb, fromBottom: Bool) {
        guard let logical = fitContentSilently(id, size: size, fromBottom: fromBottom, current: { orb.expandedFrame($0) }) else { return }
        let wasLaying = isLayingOutAssembly
        isLayingOutAssembly = true
        orb.updateCollapsedFrames(logical)
        isLayingOutAssembly = wasLaying
        rememberFrames(checkConnections: !fromBottom)
    }

    func fitContent(_ id: String, size: CGSize, fromBottom: Bool = false) {
        guard let panel = panels[id] else { return }
        let edge = edgeController(for:id)
        if edge.tucked {
            fitContentWhileTucked(id, size: size, edge: edge, fromBottom: fromBottom)
            return
        }
        let orb = orbController(for: id)
        if orb.collapsed {
            fitContentWhileCollapsed(id, size: size, orb: orb, fromBottom: fromBottom)
            return
        }
        edge.restoreForLayout()
        let previous = fromBottom ? composerGroup.mapValues(\.frame) : nil
        let old = panel.frame
        let overlap = ModuleAppearance.length("overlap")
        let width = placements[id]?.undockedWidth != nil ? panels["composer"]?.frame.width ?? size.width : size.width
        let peers = moduleGroup(id).mapValues(\.frame)
        var new = Self.resizedGroupMemberFrame(
            id: id, old: old, to: CGSize(width: width, height: size.height),
            fromBottom: fromBottom, peers: peers, overlap: overlap
        )
        if id == "composer" && !fromBottom {
            let group = placements[id]?.group
            let bottom = panels.filter { $0.key == id || (group != nil && placements[$0.key]?.group == group) }
                .values.map(\.frame.minY).min() ?? old.minY
            let floor = DisplayGeometry.hostScreen(for:old,among:displayProvider())?.visible.minY ?? old.minY
            new.origin.y += max(0, floor - (bottom + min(0, new.minY - old.minY)))
        }
        new = ModuleLayout.visibleFrame(new,anchoredAt:old,screens:panel.constraintDisplays)
        isLayingOutAssembly = true
        shiftSeamNeighbors(of: id, from: old, to: new)
        panel.setFrame(new, display: true)
        if id == "composer" || (placements["composer"]?.group != nil && placements[id]?.group == placements["composer"]?.group) {
            alignComposerGroup(originalFrames: previous)
        }
        edge.alignToEdge()
        isLayingOutAssembly = false
        drawer?.placeDock()
        rememberFrames(checkConnections: !fromBottom)
    }
    /// Walk the existing seams before resizing. Full-width panes share the composer's width when stacked,
    /// while compact pills keep their own width and horizontal alignment anchor.
    private func alignComposerGroup(previous: CGRect? = nil, originalFrames: [String: CGRect]? = nil) {
        guard let group = placements["composer"]?.group, let composer = panels["composer"] else { return }
        let members = panels.filter { placements[$0.key]?.group == group }
        let gap:CGFloat = editing ? ModuleAppearance.length("gap") : 0
        let overlap = ModuleAppearance.length("overlap")
        var original = originalFrames ?? members.mapValues(\.frame)
        if let previous { original["composer"] = previous }
        var visited: Set<String> = ["composer"], queue = ["composer"]
        while !queue.isEmpty {
            let parent = queue.removeFirst()
            guard let initial = original[parent], let target = members[parent]?.frame else { continue }
            for key in members.keys.sorted() where !visited.contains(key) {
                guard let child = members[key], let old = original[key], let seam = ModuleEffects.seam(initial, old) else { continue }
                visited.insert(key); queue.append(key)
                var rect = child.frame
                if Self.matchesComposerWidth(key, sideBySide: seam.1) {
                    if placements[key]?.undockedWidth == nil { placements[key]?.undockedWidth = old.width }
                    rect.size.width = composer.frame.width
                } else if let savedWidth = placements[key]?.undockedWidth {
                    rect.size.width = savedWidth
                    placements[key]?.undockedWidth = nil
                }
                if key == "quota" { rect.size.height = 28 }
                if key == "member" && memberCollapsedActive {
                    if placements[key]?.expandedHeight == nil && old.height > Self.memberCollapsedHeight + 1 {
                        placements[key]?.expandedHeight = max(old.height, ModuleAppearance.piece("member")?.minHeight ?? 280)
                    }
                    rect.size.height = Self.memberCollapsedHeight
                }
                if seam.1 {
                    rect.origin.x = old.midX > initial.midX ? target.maxX + gap : target.minX - rect.width - gap
                    rect.origin.y = Self.alignedVerticalOrigin(
                        old: old, height: rect.height, initialParent: initial, targetParent: target, overlap: overlap
                    )
                } else if Self.matchesComposerWidth(key, sideBySide: false) && abs(target.width - composer.frame.width) < 1 {
                    rect.origin.x = target.minX
                    rect.origin.y = old.midY > initial.midY ? target.maxY + gap : target.minY - rect.height - gap
                } else {
                    rect.origin.x = Self.alignedHorizontalOrigin(
                        old: old, width: rect.width, initialParent: initial, targetParent: target, overlap: overlap
                    )
                    rect.origin.y = old.midY > initial.midY ? target.maxY + gap : target.minY - rect.height - gap
                }
                if key == "member" && !seam.1 { rect = fittedChat(rect, beside: target, on: child) }
                child.setFrame(rect, display: true)
            }
        }
        // Re-snap any remaining grouped member (e.g. restored out of order or drifted >1.6pt).
        guard previous == nil else { return }
        for key in members.keys.sorted() where !visited.contains(key) {
            guard let child = members[key], let old = original[key] else { continue }
            let stack = visited.compactMap { members[$0]?.frame }.reduce(CGRect.null) { $0.union($1) }
            guard !stack.isNull else { continue }
            var rect = child.frame
            if Self.matchesComposerWidth(key, sideBySide: false) {
                if placements[key]?.undockedWidth == nil { placements[key]?.undockedWidth = old.width }
                rect.size.width = composer.frame.width
                rect.origin.x = composer.frame.minX
            } else {
                if let savedWidth = placements[key]?.undockedWidth {
                    rect.size.width = savedWidth
                    placements[key]?.undockedWidth = nil
                }
                rect.origin.x = Self.alignedHorizontalOrigin(
                    old: old, width: rect.width, initialParent: original["composer"] ?? composer.frame,
                    targetParent: composer.frame, overlap: overlap
                )
            }
            if key == "quota" { rect.size.height = 28 }
            if key == "member" && memberCollapsedActive {
                if placements[key]?.expandedHeight == nil && old.height > Self.memberCollapsedHeight + 1 {
                    placements[key]?.expandedHeight = max(old.height, ModuleAppearance.piece("member")?.minHeight ?? 280)
                }
                rect.size.height = Self.memberCollapsedHeight
            }
            rect.origin.y = old.midY > (original["composer"] ?? composer.frame).midY ? stack.maxY + gap : stack.minY - rect.height - gap
            if key == "member" { rect = fittedChat(rect, beside: stack, on: child) }
            child.setFrame(rect, display: true)
            visited.insert(key)
        }
    }

    private func restoreUndockedWidths() {
        let group = placements["composer"]?.group
        for (id, entry) in placements {
            guard group == nil || entry.group != group else { continue }
            if let width = entry.undockedWidth {
                if let p = panels[id] { p.setContentSize(CGSize(width: width, height: p.frame.height)) }
                placements[id]?.undockedWidth = nil
            }
            if let height = entry.expandedHeight {
                if let p = panels[id] {
                    var r = p.frame
                    r.size.height = height
                    p.setFrame(r, display: true)
                }
                placements[id]?.expandedHeight = nil
            }
        }
    }

    private func home(_ ids: [String]) {
        if ids.contains(where: { floatingDrag.isDragging($0) }) {
            floatingDrag.cancel(at: pointerLocation())
        }
        ids.forEach {
            edgeController(for:$0).reset()
            orbController(for: $0).reset()
        }
        for id in ids { placements.removeValue(forKey: id) }
        restoreUndockedWidths()
        rememberFrames()
        syncAllOrbMonitors()
        sync()
    }

    /// Snaps a dragged module or group dropped inside a detached container panel onto that container's
    /// nearest outer horizontal seam and returns the adjacent panel ID to join its group.
    private func snapOutsideContainer(
        moving: [String: CGRect], primaryID: String, dropPoint: CGPoint, hostID: String
    ) -> (frames: [String: CGRect], neighbor: String)? {
        guard let host = panels[hostID], let primary = moving[primaryID] else { return nil }
        let union = moving.values.reduce(CGRect.null) { $0.union($1) }
        guard !union.isNull else { return nil }
        let gap = ModuleAppearance.length("gap")
        let overlap = ModuleAppearance.length("overlap")
        let screen = DisplayGeometry.hostScreen(for: host.frame, among: displayProvider())?.visible ?? host.frame
        let hostMembers = moduleGroup(hostID).filter { moving[$0.key] == nil && $0.value.isVisible }

        let topBlocked = hostMembers.contains { key, other in
            key != hostID && other.frame.midY > host.frame.midY && ModuleEffects.seam(host.frame, other.frame)?.1 == false
        }
        let bottomBlocked = hostMembers.contains { key, other in
            key != hostID && other.frame.midY < host.frame.midY && ModuleEffects.seam(host.frame, other.frame)?.1 == false
        }
        let topMember: (key: String, value: ModulePanel) = topBlocked
            ? (hostMembers.max(by: { $0.value.frame.maxY < $1.value.frame.maxY }) ?? (key: hostID, value: host))
            : (key: hostID, value: host)
        let bottomMember: (key: String, value: ModulePanel) = bottomBlocked
            ? (hostMembers.min(by: { $0.value.frame.minY < $1.value.frame.minY }) ?? (key: hostID, value: host))
            : (key: hostID, value: host)

        let topY = topMember.value.frame.maxY + gap
        let bottomY = bottomMember.value.frame.minY - gap - union.height
        let topFits = topY + union.height <= screen.maxY + 0.5
        let bottomFits = bottomY >= screen.minY - 0.5
        let preferTop = dropPoint.y >= host.frame.midY

        let chooseTop: Bool
        if preferTop {
            chooseTop = topFits || !bottomFits
        } else {
            chooseTop = !bottomFits && topFits
        }
        let targetMember = chooseTop ? topMember : bottomMember
        let targetFrame = targetMember.value.frame
        let targetUnionY = chooseTop ? topY : bottomY

        let minPrimaryX = max(screen.minX, targetFrame.minX - primary.width + overlap)
        let maxPrimaryX = min(screen.maxX - primary.width, targetFrame.maxX - overlap)
        let targetPrimaryX: CGFloat
        if minPrimaryX <= maxPrimaryX {
            let preferredMin = max(minPrimaryX, targetFrame.minX)
            let preferredMax = min(maxPrimaryX, targetFrame.maxX - primary.width)
            if preferredMin <= preferredMax {
                targetPrimaryX = min(max(primary.minX, preferredMin), preferredMax)
            } else {
                targetPrimaryX = min(max(primary.minX, minPrimaryX), maxPrimaryX)
            }
        } else {
            targetPrimaryX = targetFrame.minX
        }

        let dx = (targetPrimaryX - primary.minX).rounded()
        let dy = (targetUnionY - union.minY).rounded()
        return (moving.mapValues { $0.offsetBy(dx: dx, dy: dy) }, targetMember.key)
    }

    func install(_ panel: ModulePanel, id: String, frame: CGRect, name: String) {
        editingModules.remove(id)
        panels[id]?.orderOut(nil)
        panels[id] = panel
        panel.joinMotion = effects.motion
        panel.moduleID = id
        panel.language = language
        panel.title = name
        panel.editing = editing
        let displays = displayProvider()
        panel.constraintDisplays = displays
        let bounds = DisplayGeometry.hostScreen(for: frame, among: displays)?.visible ?? frame
        let width = ModuleAppearance.piece(id)?.width ?? 0
        let height = ModuleAppearance.piece(id)?.height ?? 0
        let w = min(max(1, width > 0 ? width : frame.width), bounds.width)
        let h = min(max(1, height > 0 ? height : frame.height), bounds.height)
        let fitted = CGRect(
            x: min(max(frame.minX, bounds.minX), bounds.maxX - w),
            y: min(max(frame.minY, bounds.minY), bounds.maxY - h), width: w, height: h)
        let f = placements[id]?.desktop == true ? panel.visible(frame) : fitted
        panel.setFrame(f, display: true)
        panel.orderFrontRegardless()
        if id == "composer" {
            (panel.moduleView as? ComposerFileDropWebView)?.enableComposerFileDrops(in: self)
            panel.pullPart = { [weak self,weak panel] key,first,point,ended in
                guard let self,let panel,editing else { return }
                if pointers[key] == nil {
                    guard !ended,let local=panel.parts[key] else { return }
                    startingPartFrames[key]=local.offsetBy(dx:panel.frame.minX,dy:panel.frame.minY)
                    pointers[key]=PointerTrack(first:first,point:point,ended:false)
                    invoke?("pullPart",["id":key,"rect":["x":local.minX,"y":local.minY,"width":local.width,"height":local.height]])
                } else {
                    pointers[key]?.point=point; pointers[key]?.ended=ended; track(key)
                }
            }
            drawer?.attachedColumn = { [weak self, weak panel] side in
                guard let self, let panel else { return nil }
                let neighbors = composerGroup.compactMap { key, other in
                    key != "composer" && other.isVisible ? other.frame : nil
                }
                return Self.columnFrame(panel.frame, neighbors: neighbors, side: side)
            }
            drawer?.isComposerTucked = { [weak self] in
                self?.screenEdge.tucked == true || self?.composerOrb.collapsed == true
            }
            drawer?.composerOrbFrame = { [weak self] in self?.composerOrb.orbFrame }
            drawer?.shiftComposerGroup = { [weak self] delta in self?.shiftComposerAssembly(by: delta) }
            drawer?.seamsChanged = { [weak self] in self?.refreshEffects() }
            drawer?.dock(to: panel)
        }
        panel.geometryChanged = { [weak self, weak panel] old in
            guard let self, let panel, !isLayingOutAssembly, !panel.dragging, !panel.edgeTransition else { return }
            guard panel.frame != old else { return }
            if id == "composer", !composerOrb.collapsed {
                layoutComposerAssembly(previousComposer: old)
            } else if placements[id]?.group != nil, panel.frame.size != old.size, !orbController(for: id).collapsed {
                isLayingOutAssembly = true
                shiftSeamNeighbors(of: id, from: old, to: panel.frame)
                if composerGroup[id] != nil {
                    alignComposerGroup()
                }
                isLayingOutAssembly = false
            }
        }
        // A related WebKit page can suspend its animation timeline when its opener
        // miniaturizes. Keep the model layer fully opaque throughout the transition.
        if panel.joinMotion && placements[id]?.desktop != true && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            let fade = CABasicAnimation(keyPath: "opacity")
            fade.fromValue = 0.3
            fade.toValue = 1
            fade.duration = ModuleAppearance.seconds("detach")
            fade.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 1, 0.3, 1)
            panel.contentView?.layer?.add(fade, forKey: "moduleDetach")
        }
        var installed = ModulePlacement(f, desktop: true, group: placements[id]?.group)
        installed.screenEdge = placements[id]?.screenEdge
        installed.tucked = placements[id]?.tucked
        installed.undockedWidth = placements[id]?.undockedWidth
        installed.expandedHeight = placements[id]?.expandedHeight
        placements[id] = installed
        if panels["composer"] != nil, !screenEdge.tucked, !composerOrb.collapsed,
           id == "composer" || (placements["composer"]?.group != nil && installed.group == placements["composer"]?.group)
        {
            layoutComposerAssembly()
            for (key, member) in composerGroup { placements[key]?.rect = .init(member.frame) }
            composerOrb.noteExpandedBaseline()
        } else if installed.group != nil {
            orbController(for: id).noteExpandedBaseline()
        }
        save()
        if id == "member" || id == "composer" { syncMemberDock(force: true) }
        floatingPin.applyLevel(for: id, in: self)
        if id == "member" { onMemberPanelStateChanged?(panel) }
        panel.hoverLabel = { [weak self, weak panel] show in
            guard let self, let panel, editing else { return }
            if show {
                effects.showLabel(panel)
            } else {
                effects.leaveLabel(panel)
            }
        }
        refreshEffects()
        panel.nextPiece = { [weak self] backwards in
            guard let self else { return }
            let ordered = panels.filter { $0.value.isVisible }.keys.sorted()
            guard let index = ordered.firstIndex(of: id), !ordered.isEmpty else { return }
            panels[ordered[(index + (backwards ? ordered.count - 1 : 1)) % ordered.count]]?.focusGrip()
        }
        panel.returnHome = { [weak self] in self?.home([id]) }
        panel.exitEditing = { [weak self] in self?.invoke?("exit", nil) }
        panel.nudge = { [weak self] delta in
            guard let self else { return }
            let edge = edgeController(for:id)
            edge.reset()
            persistEdge(nil,tucked:false,anchor:edge.anchor)
            let group = placements[id]?.group
            performAssemblyBatch {
                for (key, member) in panels where key == id || (group != nil && placements[key]?.group == group) {
                    member.setFrameOrigin(CGPoint(x: member.frame.minX + delta.x, y: member.frame.minY + delta.y))
                }
            }
            edge.landed()
            orbController(for: id).commitExpandedTranslation()
            rememberFrames()
        }
        var origins: [String: CGRect] = [:]
        var peeling = false
        var neighbor: String?
        var destination: [String: CGRect] = [:]
        panel.startDrag = { [weak self, weak panel] separate in
            guard let self, let panel else { return }
            let oldEdge = edgeController(for:id)
            oldEdge.reset(); persistEdge(nil,tucked:false,anchor:oldEdge.anchor)
            peeling = separate
            neighbor = nil
            destination.removeAll()
            panel.dragging = true
            effects.hideFeedback()
            effects.hideLabel()
            let group = separate ? nil : placements[id]?.group
            origins.removeAll()
            for (key, member) in panels where key == id || (group != nil && placements[key]?.group == group) {
                origins[key] = member.frame
            }
        }
        panel.drag = { [weak self, weak panel] delta in
            guard let self, let panel else { return }
            dragOrigins[id] = origins
            let proposed = origins.mapValues { $0.offsetBy(dx: delta.x, dy: delta.y) }
            if let moving=proposed[id] { effects.bridge(moving,toward:panels.compactMap { key,p in origins[key] == nil && p.isVisible ? p.frame : nil }) }
            let snap = snapGroup(proposed)
            destination = proposed.mapValues { $0.offsetBy(dx: snap.dx, dy: snap.dy) }
            neighbor = snap.neighbor
            panel.snapPreview = neighbor != nil
            if let client, let web, client.isVisible && !client.isMiniaturized {
                let local = web.convert(client.convertPoint(fromScreen: NSEvent.mouseLocation), from: nil)
                if web.bounds.contains(local) {
                    invoke?(
                        "desktopHover",
                        [
                            "id": id, "ids": Array(origins.keys), "x": local.x / web.bounds.width,
                            "y": (web.isFlipped ? local.y : web.bounds.height - local.y) / web.bounds.height,
                        ])
                } else {
                    invoke?("desktopClear", nil)
                }
            }
            for (key, f) in proposed {
                panels[key]?.setFrameOrigin(f.origin)
            }
            if let neighbor, let other = panels[neighbor], let projected = destination[id],
                let seam = ModuleEffects.seam(projected, other.frame)
            {
                effects.show(L("松手拼在一起", "Release to join", language), at: panel.frame, seam: seam.0)
            } else if let pointer = pointers[id] {
                let tip = CGRect(x: pointer.point.x + 16, y: pointer.point.y - 18, width: 1, height: 1)
                effects.show(L("松手放到桌面上", "Release to float", language), at: tip)
            } else {
                effects.hideTip()
            }
            var previews = destination
            if peeling, placements[id]?.group != nil, let origin = origins[id] { previews["origin:" + id] = origin }
            if previews.count > destination.count || neighbor != nil || abs(snap.dx) + abs(snap.dy) > 0.01 {
                effects.predict(previews, alignment: snap)
            } else {
                effects.hidePrediction()
            }
            refreshEffects()
        }
        panel.endDrag = { [weak self] point, resizing in
            guard let self, let panel = panels[id] else { return }
            effects.finishBridge()
            panel.dragging = false
            panel.snapPreview = false
            effects.hideFeedback()
            refreshEffects()
            if resizing {
                edgeController(for:id).reset()
                if let old = origins[id], old != panel.frame {
                    isLayingOutAssembly = true
                    shiftSeamNeighbors(of: id, from: old, to: panel.frame)
                    if id == "composer" {
                        alignComposerGroup(previous: old)
                    } else if abs(panel.frame.width - old.width) > 0.5 {
                        placements[id]?.undockedWidth = nil
                    }
                    isLayingOutAssembly = false
                }
                if id == "member" { placements[id]?.expandedHeight = nil }
                restoreUndockedWidths()
                edgeController(for:id).landed()
                rememberFrames()
                syncAllOrbMonitors()
                return
            }
            var snappedOutsideContainer = false
            for hostID in Self.containerModules where origins[hostID] == nil {
                guard let host = panels[hostID], host.isVisible, host.alphaValue > 0.01, host.frame.contains(point) else {
                    continue
                }
                if origins.count == 1, Self.embeddedPartHost[id] == hostID {
                    home([id])
                    return
                }
                let activeFrames = destination.isEmpty ? [id: panel.frame] : destination
                let movedUnion = activeFrames.values.reduce(CGRect.null) { $0.union($1) }
                if movedUnion.isNull || movedUnion.intersects(host.frame.insetBy(dx: 2, dy: 2)) {
                    if let snapped = snapOutsideContainer(
                        moving: activeFrames,
                        primaryID: id,
                        dropPoint: point,
                        hostID: hostID
                    ) {
                        destination = snapped.frames
                        neighbor = snapped.neighbor
                        peeling = false
                        snappedOutsideContainer = true
                    }
                } else {
                    snappedOutsideContainer = true
                }
                break
            }
            if !snappedOutsideContainer, let client, client.isVisible, !client.isMiniaturized, let web,
                let loc = web.window?.convertPoint(fromScreen: point),
                web.bounds.contains(web.convert(loc, from: nil))
            {
                let local = web.convert(loc, from: nil)
                let w = web.bounds.width
                let h = web.bounds.height
                let ids = origins.isEmpty ? [id] : Array(origins.keys)
                var rects: [String: [String: Double]] = [:]
                for key in ids {
                    guard let target = panels[key] else { continue }
                    let offset = CGPoint(
                        x: target.frame.minX - panel.frame.minX, y: panel.frame.maxY - target.frame.maxY)
                    rects[key] = [
                        "x": max(0, local.x - 24 + offset.x) / w,
                        "y": max(0, (web.isFlipped ? local.y : h - local.y) - 10 + offset.y) / h,
                        "width": min(1, target.frame.width / w), "height": min(1, target.frame.height / h),
                        "layer": Double((placements.values.map(\.layer).max() ?? 0) + 1),
                    ]
                }
                invoke?(
                    "desktopDrop",
                    [
                        "id": id, "ids": ids, "x": local.x / w, "y": (web.isFlipped ? local.y : h - local.y) / h,
                        "rects": rects,
                    ])
                return
            }
            let movesComposer = origins["composer"] != nil
            for (key, target) in destination {
                panels[key]?.settle(at: target.origin) { [weak self] in self?.refreshEffects() }
            }
            if peeling { placements[id]?.group = nil }
            if let neighbor {
                let oldEdge = edgeController(for:neighbor)
                oldEdge.reset()
                orbController(for: neighbor).reset()
                persistEdge(nil,tucked:false,anchor:oldEdge.anchor)
                let group = placements[neighbor]?.group ?? UUID().uuidString
                placements[neighbor]?.group = group
                for key in origins.keys { placements[key]?.group = group }
            }
            if movesComposer || (placements["composer"]?.group != nil && (placements[id]?.group == placements["composer"]?.group || peeling)) {
                performAssemblyBatch {
                    for (key, rect) in destination { panels[key]?.settleImmediately(rect) }
                }
                layoutComposerAssembly()
                composerOrb.commitExpandedTranslation()

                restoreUndockedWidths()
                rememberFrames()
            } else {
                performAssemblyBatch {
                    for (key, rect) in destination { panels[key]?.settleImmediately(rect) }
                }
                orbController(for: id).commitExpandedTranslation()
                restoreUndockedWidths()
                rememberFrames(finalFrames: destination)
            }
            let controller = edgeController(for:id)
            let projected = moduleGroup(id).map { destination[$0.key] ?? $0.value.frame }.reduce(CGRect.null) { $0.union($1) }
            let currentDisplays = displayProvider()
            if let host = DisplayGeometry.hostScreen(for:projected, among:currentDisplays),
               ComposerScreenEdge.attachment(projected,on:host,among:currentDisplays) != nil {
                performAssemblyBatch {
                    for (key, rect) in destination { panels[key]?.settleImmediately(rect) }
                }
                layoutComposerAssembly()
                controller.landed()
                rememberFrames()
            }
            syncAllOrbMonitors()
        }
        let controller = edgeController(for:id)
        if let saved = placements[controller.anchor], saved.screenEdge != nil,
           placements.filter({ $0.value.desktop && ($0.key == controller.anchor || (saved.group != nil && $0.value.group == saved.group)) }).allSatisfy({ panels[$0.key] != nil }) {
            controller.restore(saved.screenEdge,sleeping:saved.tucked == true)
        }
        syncAllOrbMonitors()
        track(id)
    }

    func persistEdge(_ edge: SeamDetector.Edge?, tucked: Bool, anchor: String = "composer") {
        for id in moduleGroup(anchor).keys {
            placements[id]?.screenEdge = edge?.rawValue
            placements[id]?.tucked = tucked
        }
        save()
    }

    private func snapGroup(_ frames: [String: CGRect]) -> ModuleLayout.Alignment {
        let union = frames.values.reduce(CGRect.null) { $0.union($1) }
        let others = panels.filter { key, panel in
            frames[key] == nil && panel.isVisible
        }.mapValues(\.frame)
        let screen =
            DisplayGeometry.hostScreen(for: union, among: displayProvider())?.visible ?? union
        return ModuleLayout.align(
            frames, against: others, screen: screen, threshold: ModuleAppearance.length("snap"),
            gap: ModuleAppearance.length("gap"), overlap: ModuleAppearance.length("overlap"))
    }

    var prefersFloatingSurface: Bool {
        InterfaceStyleStore(store).currentStyle == .minimal && fleetFeatures.modules.enabled(in: store)
    }

    /// 优先唤起桌面上的外置模块浮窗（收成圆球先展开、贴边隐藏先滑出），避免强拉大主窗口。
    @discardableResult
    func revealFloatingModules(preferring ids: [String], focus: Bool = true) -> Bool {
        let candidates = ids.isEmpty ? Array(panels.keys.sorted()) : ids
        let matched = candidates.compactMap { id -> (String, ModulePanel)? in
            guard let panel = panels[id] else { return nil }
            return (id, panel)
        }
        guard !matched.isEmpty else { return false }
        for (id, panel) in matched {
            let orb = orbController(for: id)
            if orb.collapsed {
                orb.expand(focus: false, animated: false)
            }
            let edge = edgeController(for: id)
            if edge.tucked {
                edge.wake()
            }
            panel.orderFrontRegardless()
        }
        if focus {
            matched[0].1.focusForKeyboard()
        }
        return true
    }

    /// 把拆出去的终端拉到最前。贴边收起时先弹出来；收成圆点时先展开那一组。
    func revealTerminal() {
        guard let panel = panels["terminal"] else { return }
        let edge = edgeController(for: "terminal")
        let orb = orbController(for: "terminal")
        if edge.tucked {
            edge.wake()
        } else if orb.collapsed {
            orb.expand(focus: false, animated: false)
        }
        panel.focusForKeyboard()
    }

    func removeTerminal(forget: Bool) {
        edgeController(for:"terminal").reset()
        orbController(for: "terminal").reset()
        if let removed = panels.removeValue(forKey: "terminal") {
            removed.orderOut(nil)
            refreshEffects()
        }
        if forget {
            placements.removeValue(forKey: "terminal")
            save()
        }
    }

    /// Peeling a middle piece may disconnect both sides of the original group.
    private func separateIslands() {
        let grouped = Dictionary(grouping: placements.keys.filter { placements[$0]?.group != nil }) {
            placements[$0]!.group!
        }
        for (id, keys) in grouped {
            var remaining = Set(keys)
            var first = true
            while let root = remaining.sorted().first {
                var stack = [root]
                var members = [root]
                remaining.remove(root)
                while let key = stack.popLast() {
                    guard let frame = placements[key]?.rect.cgRect else { continue }
                    for other in remaining.sorted() {
                        if let rect = placements[other]?.rect.cgRect, ModuleEffects.seam(frame, rect) != nil {
                            remaining.remove(other)
                            stack.append(other)
                            members.append(other)
                        }
                    }
                }
                let group: String? = members.count > 1 ? (first ? id : UUID().uuidString) : nil
                for key in members { placements[key]?.group = group }
                first = false
            }
        }
    }

    private func rememberFrames(except: String? = nil, finalFrames: [String: CGRect] = [:], checkConnections: Bool = true) {
        let groups = Dictionary(grouping: placements.values.compactMap(\.group), by: { $0 })
        for (key, entry) in placements {
            if let group = entry.group, groups[group]?.count == 1 { placements[key]?.group = nil }
        }
        for (key, panel) in panels where key != except {
            placements[key]?.rect = .init(
                finalFrames[key].map(panel.visible)
                    ?? orbControllers.lazy.compactMap { $0.expandedFrame(key) }.first
                    ?? edgeControllers.lazy.compactMap { $0.expandedFrame(key) }.first
                    ?? panel.frame)
        }
        if checkConnections {
            separateIslands()
            restoreUndockedWidths()
        }
        storeOrbPosition()
        save()
        refreshEffects()
    }

    func teardown() {
        cancelActiveOpenPanel()
        floatingDrag.cancel(at: pointerLocation())
        clearEdges()
        drawer?.dock(to: nil)
        if let mouseWatch {
            if let escapeMonitor { NSEvent.removeMonitor(escapeMonitor); self.escapeMonitor = nil }
            MouseWatch.shared.remove(mouseWatch)
            self.mouseWatch = nil
        }
        pointers.removeAll()
        appearanceObservers.forEach(NotificationCenter.default.removeObserver)
        appearanceObservers.removeAll()
        if let detailMonitor {
            NSEvent.removeMonitor(detailMonitor)
            self.detailMonitor = nil
        }
        detail?.orderOut(nil)
        detail = nil
        detailAnchor = nil
        effects.clear()
        invoke?("shutdown", nil)
        for panel in Array(panels.values) + Array(pending.values) { panel.orderOut(nil) }
        editingModules.removeAll()
        panels.removeAll()
        pending.removeAll()
        onMemberPanelStateChanged?(nil)
    }
}

@MainActor
enum FloatingAppActivation {
    static var isAppActive: @MainActor () -> Bool = { NSApp?.isActive ?? false }
    static var performActivate: @MainActor () -> Void = { NSApp?.activate() }

    struct SpaceContext {
        let targetOnActiveSpace: Bool
        let clientOnActiveSpace: Bool
        let clientFullScreen: Bool
    }

    static var spaceContext: @MainActor (NSWindow) -> SpaceContext? = { target in
        guard let client = NSApp?.windows.first(where: { $0 is ClientWindow }) else { return nil }
        return SpaceContext(targetOnActiveSpace: target.isOnActiveSpace,
                            clientOnActiveSpace: client.isOnActiveSpace,
                            clientFullScreen: client.styleMask.contains(.fullScreen))
    }

    static func shouldActivate(
        isActive: Bool,
        previewCapture: Bool = PreviewCapture.requested,
        floatingPlaneDemo: Bool = PreviewCapture.floatingPlaneDemo,
        railSelfTest: Bool = RailSelfTest.requested
    ) -> Bool {
        !isActive && !previewCapture && !floatingPlaneDemo && !railSelfTest
    }

    @discardableResult
    static func activateIfNeeded(for target: NSWindow) -> Bool {
        guard target.canBecomeKey, shouldActivate(isActive: isAppActive()),
              let space = spaceContext(target), space.targetOnActiveSpace,
              space.clientOnActiveSpace, !space.clientFullScreen else { return false }
        performActivate()
        return true
    }
}

@MainActor
final class ModulePanel: NSPanel {
    private var settling: Task<Void, Never>?
    private var settlingTarget: CGPoint?
    var joinMotion = true {
        didSet {
            if !joinMotion, let target = settlingTarget {
                settling?.cancel()
                settlingTarget = nil
                setFrameOrigin(target)
            }
        }
    }
    func settleImmediately(_ rect: CGRect) { settling?.cancel(); settlingTarget = nil; setFrame(rect, display: true) }
    func settle(at target: CGPoint, motion: String = "snap", refresh: @escaping @MainActor () -> Void) {
        settling?.cancel()
        settlingTarget = nil
        let from = frame.origin
        guard from != target else { return }
        if !joinMotion || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            setFrameOrigin(target)
            return
        }
        settlingTarget = target
        settling = Task { [weak self] in
            let clock = ContinuousClock()
            let start = clock.now
            let duration = max(0.01, ModuleAppearance.seconds(motion))
            while !Task.isCancelled, let self {
                let elapsed = start.duration(to: clock.now).components
                let t = min(1, (Double(elapsed.seconds) + Double(elapsed.attoseconds) / 1e18) / duration)
                let mix = 1 - pow(1 - t, 3)
                setFrameOrigin(CGPoint(x: from.x + (target.x - from.x) * mix, y: from.y + (target.y - from.y) * mix))
                refresh()
                if t >= 1 { settlingTarget = nil; return }
                try? await Task.sleep(for: .milliseconds(16))
            }
        }
    }
    let moduleView: NSView
    private let overlay = ModuleGrip()
    var parts: [String:CGRect] = [:] { didSet { if parts != oldValue { overlay.needsDisplay=true } } }
    var pullPart: ((String,CGPoint,CGPoint,Bool)->Void)?
    var silhouette: [CGRect] = []
    var language = "zh" { didSet { if language != oldValue { overlay.needsDisplay = true } } }
    var hoverLabel: ((Bool) -> Void)?
    var moduleID = "" { didSet { layoutModule() } }
    var geometryChanged: ((CGRect) -> Void)?
    var companionGeometryChanged: ((CGRect) -> Void)?
    var startDrag: ((Bool) -> Void)?
    var drag: ((CGPoint) -> Void)?
    var endDrag: ((CGPoint, Bool) -> Void)?
    var returnHome: (() -> Void)?
    var nextPiece: ((Bool) -> Void)?
    var exitEditing: (() -> Void)?
    var nudge: ((CGPoint) -> Void)?
    var dragging = false {
        didSet {
            if dragging { settling?.cancel() }
            overlay.needsDisplay = true
        }
    }
    var snapPreview = false { didSet { overlay.needsDisplay = true } }
    var editing = false { didSet { layoutModule() } }
    override var ignoresMouseEvents: Bool {
        get { super.ignoresMouseEvents }
        set { super.ignoresMouseEvents = PreviewCapture.floatingPlaneDemo || newValue }
    }

    static let directKeyModules: Set<String> = [
        "composer", "dialog", "report", "terminal", "member", "matters", "board", "remote", "usage",
    ]
    static let keyCapableModules: Set<String> = directKeyModules.union([
        "team", "tree", "modelRow", "handoffRow", "quota", "tokens", "status",
    ])

    override var canBecomeKey: Bool {
        !PreviewCapture.floatingPlaneDemo && (editing || Self.keyCapableModules.contains(moduleID))
    }

    override func makeKey() {
        guard canBecomeKey else { return }
        super.makeKey()
    }

    override func makeKeyAndOrderFront(_ sender: Any?) {
        guard canBecomeKey else {
            orderFrontRegardless()
            return
        }
        super.makeKeyAndOrderFront(sender)
    }

    func focusForKeyboard() {
        guard canBecomeKey else {
            orderFrontRegardless()
            return
        }
        orderFrontRegardless()
        FloatingAppActivation.activateIfNeeded(for: self)
        makeKey()
        makeFirstResponder(moduleView)
    }

    override func sendEvent(_ event: NSEvent) {
        if (event.type == .leftMouseDown || event.type == .rightMouseDown), !PreviewCapture.floatingPlaneDemo {
            FloatingAppActivation.activateIfNeeded(for: self)
        }
        if event.type == .leftMouseDown, !editing, canBecomeKey {
            if !isKeyWindow { makeKey() }
            if firstResponder !== moduleView,
               !((firstResponder as? NSView)?.isDescendant(of: moduleView) ?? false)
            {
                makeFirstResponder(moduleView)
            }
        }
        super.sendEvent(event)
    }

    init(view: NSView) {
        moduleView = view
        super.init(
            contentRect: CGRect(x: 0, y: 0, width: 250, height: 140), styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered, defer: false)
        isReleasedWhenClosed = false
        ignoresMouseEvents = PreviewCapture.floatingPlaneDemo
        hidesOnDeactivate = false
        level = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue - 1)
        animationBehavior = .none
        becomesKeyOnlyIfNeeded = true
        isMovableByWindowBackground = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isMovable = false
        hasShadow = false
        isOpaque = false
        backgroundColor = .clear
        contentView?.wantsLayer = true
        contentView?.layer?.backgroundColor = NSColor.clear.cgColor
        contentView?.addSubview(view)
        contentView?.addSubview(overlay)
        layoutModule()
    }
    func focusGrip() {
        if canBecomeKey {
            FloatingAppActivation.activateIfNeeded(for: self)
            makeKey()
        }
        makeFirstResponder(overlay)
    }
    func containsComponent(_ point: CGPoint) -> Bool {
        let r = ModuleAppearance.piece(moduleID)?.radius ?? 8
        let parts = editing || silhouette.isEmpty ? [moduleView.bounds] : silhouette
        return parts.contains { rect in
            let radius = min(r, rect.width / 2, rect.height / 2)
            return CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil).contains(point)
        }
    }
    var edgeTransition = false
    var constraintDisplays: [RailDisplay] = []
    func visible(_ proposed: CGRect) -> CGRect {
        edgeTransition ? proposed : ModuleLayout.visibleFrame(proposed, anchoredAt: proposed, screens: constraintDisplays)
    }

    override func setFrame(_ frameRect: NSRect, display flag: Bool) {
        let previous = frame
        super.setFrame(
            visible(CGRect(origin: CGPoint(x: frameRect.minX.rounded(), y: frameRect.minY.rounded()), size: frameRect.size)),
            display: flag)
        layoutModule()
        geometryChanged?(previous)
        companionGeometryChanged?(previous)
    }
    override func setFrameOrigin(_ point: NSPoint) {
        let previous = frame
        let fitted = visible(CGRect(origin: NSPoint(x: point.x.rounded(), y: point.y.rounded()), size: frame.size))
        if fitted.size != frame.size {
            setFrame(fitted, display: true)
            return
        }
        super.setFrameOrigin(fitted.origin)
        geometryChanged?(previous)
        companionGeometryChanged?(previous)
    }
    private func layoutModule() {
        becomesKeyOnlyIfNeeded = !(editing || Self.directKeyModules.contains(moduleID))
        guard let contentView else { return }
        moduleView.frame = contentView.bounds
        if moduleID == "terminal" {
            moduleView.wantsLayer = true
            moduleView.layer?.cornerRadius = ModuleAppearance.piece(moduleID)?.radius ?? 14
            moduleView.layer?.masksToBounds = true
        }
        overlay.frame = contentView.bounds
        overlay.isHidden = !editing
        overlay.needsDisplay = true
        if !editing {
            dragging = false
            snapPreview = false
        }
    }
}

@MainActor
final class ModuleGrip: NSView {
    weak var targetPanel: ModulePanel?
    var displayTitle: String?
    var positionDock: ((CGPoint,Bool) -> Void)?
    private var start = CGPoint.zero
    private var original = CGRect.zero
    private var heldPart: String?
    private var heldEdge = ""
    private var moved = false
    private var separate = false
    private var small: Bool {
        bounds.height < 44
            || bounds.width < ((panel?.title ?? "") as NSString).size(withAttributes: [
                .font: NSFont.systemFont(ofSize: 12, weight: .semibold)
            ]).width + 39
    }
    private var hovered = false
    private var tracking: NSTrackingArea?
    private var panel: ModulePanel? { targetPanel ?? window as? ModulePanel }
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func updateTrackingAreas() {
        if let tracking { removeTrackingArea(tracking) }
        let next = NSTrackingArea(
            rect: .zero, options: [.inVisibleRect, .activeAlways, .mouseEnteredAndExited], owner: self, userInfo: nil)
        addTrackingArea(next)
        tracking = next
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) {
        hovered = true
        needsDisplay = true
        if small { panel?.hoverLabel?(true) }
    }
    override func mouseExited(with event: NSEvent) {
        hovered = false
        needsDisplay = true
        panel?.hoverLabel?(false)
    }
    private func handles(_ mode: String) -> [(String, CGPoint)] {
        if mode == "x" {
            return [("w", CGPoint(x: 5, y: bounds.midY)), ("e", CGPoint(x: bounds.maxX - 5, y: bounds.midY))]
        }
        if mode == "xy" {
            return [
                ("sw", CGPoint(x: 5, y: 5)), ("se", CGPoint(x: bounds.maxX - 5, y: 5)),
                ("nw", CGPoint(x: 5, y: bounds.maxY - 5)), ("ne", CGPoint(x: bounds.maxX - 5, y: bounds.maxY - 5)),
            ]
        }
        return []
    }
    override func draw(_ dirtyRect: NSRect) {
        guard let panel else { return }
        let spec = ModuleAppearance.piece(panel.moduleID)
        let radius = spec?.radius ?? 8
        let accent = ModuleAppearance.ink("accent", appearance: effectiveAppearance)
        let active = hovered || panel.dragging || window?.firstResponder === self
        let width: CGFloat = panel.dragging ? 2 : active ? 1.5 : 1
        let path = NSBezierPath(
            roundedRect: bounds.insetBy(dx: width / 2, dy: width / 2), xRadius: radius, yRadius: radius)
        accent.withAlphaComponent(active ? 0.18 : 0.10).setFill()
        path.fill()
        accent.withAlphaComponent(active ? 1 : 0.55).setStroke()
        path.lineWidth = width
        path.stroke()
        if !small {
            let label = (panel.snapPreview ? L("松手拼在一起", "Release to join", panel.language) : (displayTitle ?? panel.title)) as NSString
            let style: [NSAttributedString.Key: Any] = [
                .foregroundColor: NSColor.white, .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
            ]
            let sz = label.size(withAttributes: style)
            let h = ModuleAppearance.length("label-line")
            let w = min(bounds.width, sz.width + 23)
            let r = CGRect(x: bounds.midX - w / 2, y: bounds.midY - h / 2, width: w, height: h)
            ModuleAppearance.ink("fill", appearance: effectiveAppearance).setFill()
            NSBezierPath(roundedRect: r, xRadius: 6, yRadius: 6).fill()
            NSColor.white.setFill()
            for x in 0..<2 {
                for y in 0..<3 {
                    NSBezierPath(
                        ovalIn: CGRect(
                            x: r.minX + 5 + CGFloat(x) * 3, y: r.midY - 4 + CGFloat(y) * 3, width: 2, height: 2)
                    ).fill()
                }
            }
            label.draw(at: CGPoint(x: r.minX + 15, y: r.midY - sz.height / 2), withAttributes: style)
        }
        if targetPanel == nil {
            let partStyle: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 10.5, weight: .semibold),
                .foregroundColor: NSColor.white,
            ]
            for (key,r) in panel.parts {
                accent.withAlphaComponent(0.6).setStroke()
                NSBezierPath(roundedRect:r.insetBy(dx:1,dy:1),xRadius:5,yRadius:5).stroke()
                let text = (key == "modelRow"
                    ? L("⠿ 模型与推理强度", "⠿ Model and reasoning", panel.language)
                    : L("⠿ 自动交接", "⠿ Auto handoff", panel.language)) as NSString
                let sz = text.size(withAttributes: partStyle)
                let pillW = min(max(0, r.width - 8), sz.width + 12)
                let pillH = min(max(16, sz.height + 4), max(16, r.height - 2))
                guard pillW >= 24 else { continue }
                let pill = CGRect(x: r.maxX - pillW - 4, y: r.midY - pillH / 2, width: pillW, height: pillH)
                ModuleAppearance.ink("fill", appearance: effectiveAppearance).setFill()
                NSBezierPath(roundedRect: pill, xRadius: 5, yRadius: 5).fill()
                text.draw(in: CGRect(x: pill.minX + 6, y: pill.midY - sz.height / 2, width: pillW - 12, height: sz.height), withAttributes: partStyle)
            }
        }
        if active {
            for (_, point) in handles(spec?.resize ?? "") {
                let dot = NSBezierPath(ovalIn: CGRect(x: point.x - 4.5, y: point.y - 4.5, width: 9, height: 9))
                NSColor.white.setFill()
                dot.fill()
                accent.setStroke()
                dot.lineWidth = 1.5
                dot.stroke()
            }
        }
    }
    override func mouseDown(with event: NSEvent) {
        guard let panel else { return }
        let point = convert(event.locationInWindow, from: nil)
        let center = CGRect(
            x: bounds.midX
                - ((panel.title as NSString).size(withAttributes: [
                    .font: NSFont.systemFont(ofSize: 12, weight: .semibold)
                ]).width + 23) / 2, y: bounds.midY - 11,
            width: (panel.title as NSString).size(withAttributes: [
                .font: NSFont.systemFont(ofSize: 12, weight: .semibold)
            ]).width + 23, height: 22)
        heldEdge =
            handles(ModuleAppearance.piece(panel.moduleID)?.resize ?? "").first {
                hypot($0.1.x - point.x, $0.1.y - point.y) < 9
            }?.0 ?? ""
        if event.clickCount == 2 && heldEdge.isEmpty && ((small && bounds.contains(point)) || (!small && center.contains(point))) {
            panel.returnHome?()
            return
        }
        panel.makeKey()
        panel.makeFirstResponder(self)
        heldPart = targetPanel == nil && heldEdge.isEmpty ? panel.parts.first { $0.value.contains(point) }?.key : nil
        start = (window ?? panel).convertPoint(toScreen: event.locationInWindow)
        original = panel.frame
        moved = false
        separate = event.modifierFlags.contains(.option)
    }
    override func mouseDragged(with event: NSEvent) {
        guard let panel else { return }
        let point = (window ?? panel).convertPoint(toScreen: event.locationInWindow)
        if let positionDock, heldEdge.isEmpty {
            if hypot(point.x-start.x,point.y-start.y) >= 3 { moved = true }
            if moved { positionDock(point,false) }
            return
        }
        let dx = point.x - start.x
        let dy = point.y - start.y
        if let heldPart {
            if !moved && hypot(dx,dy)<3 {return}
            moved=true;panel.pullPart?(heldPart,start,point,false);return
        }
        if !moved {
            guard hypot(dx, dy) >= 3 else { return }
            moved = true
            panel.startDrag?(separate)
        }
        if heldEdge.isEmpty {
            panel.drag?(CGPoint(x: dx, y: dy))
            return
        }
        let spec = ModuleAppearance.piece(panel.moduleID)
        var r = original
        r.size.width = max(spec?.minWidth ?? 28, original.width + (heldEdge.contains("w") ? -dx : dx))
        if heldEdge.contains("w") { r.origin.x = original.maxX - r.width }
        if heldEdge.count == 2 {
            r.size.height = max(spec?.minHeight ?? 24, original.height + (heldEdge.contains("s") ? -dy : dy))
            if heldEdge.contains("s") { r.origin.y = original.maxY - r.height }
        }
        panel.setFrame(r, display: true)
    }
    override func mouseUp(with event: NSEvent) {
        guard let panel else { return }
        let p = (window ?? panel).convertPoint(toScreen: event.locationInWindow)
        if let positionDock, heldEdge.isEmpty { if moved { positionDock(p,true) }; return }
        if moved, let heldPart { panel.pullPart?(heldPart,start,p,true);self.heldPart=nil;return }
        if !moved, panel.moduleID == "composer", let web = panel.moduleView as? WKWebView {
            let local = convert(event.locationInWindow,from:nil)
            let x=local.x, y=bounds.height-local.y
            web.callAsyncJavaScript("document.elementFromPoint(x,y)?.closest('.desktop-move')?.click()", arguments:["x":x,"y":y],in:nil,in:.page) { _ in }
        }
        if moved { panel.endDrag?(p, !heldEdge.isEmpty) }
        panel.dragging = false
        panel.snapPreview = false
    }
    override func keyDown(with event: NSEvent) {
        let d: CGFloat = event.modifierFlags.contains(.shift) ? 10 : 1
        switch event.keyCode {
        case 48: panel?.nextPiece?(event.modifierFlags.contains(.shift))
        case 53: panel?.exitEditing?()
        case 123: panel?.nudge?(CGPoint(x: -d, y: 0))
        case 124: panel?.nudge?(CGPoint(x: d, y: 0))
        case 125: panel?.nudge?(CGPoint(x: 0, y: -d))
        case 126: panel?.nudge?(CGPoint(x: 0, y: d))
        default: super.keyDown(with: event)
        }
    }
}
