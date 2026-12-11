import AppKit
import WebKit

/// 避免系统菜单栏把四边各外扩 64 点的透明飞机层往下挤，导致绕飞轨道相对输入框错位。
private final class UnconstrainedPlanePanel: NSPanel {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

/// 输入框浮在桌面上时，纸飞机绕着它飞的那一层：一块罩住输入框、四边各大出一圈的透明面板，里面是网页画的飞机。
/// 面板平时不接鼠标，点击照常落到它下面的窗口上；位置跟着输入框走（成员栏窗口摆吸附件的时候顺手摆它）。
/// 有飞机在飞的时候盯着鼠标：凑到一架能点的飞机边上才接鼠标（好让人拽它），挪开、拽完就放开。没有飞机时面板收起、不盯。
@MainActor
final class PlaneOverlay {
    /// 四边各大出多少。网页那边 `--pp-margin` 跟它一致。
    nonisolated static let margin: CGFloat = 64
    struct Layout: Equatable, Encodable {
        let width: CGFloat
        let composer: [CGFloat]
        let members: [CGFloat]?
        let chat: [CGFloat]?
        let flightBounds: [CGFloat]?

        init(frame: CGRect, composer: CGRect, members: CGRect?, chat: CGRect? = nil) {
            func relative(_ rect: CGRect) -> [CGFloat] {
                [rect.minX - frame.minX, frame.maxY - rect.maxY, rect.width, rect.height]
            }
            width = frame.width
            self.composer = relative(composer)
            self.members = members.map(relative)
            self.chat = chat.map(relative)
            flightBounds = chat == nil ? nil : relative(PlaneOverlay.flightFrame(composer, members: members))
        }
    }
    let view: WKWebView
    private let panel: NSPanel
    private var monitors: [Any] = []
    private var wanted = false
    private var asked = 0.0
    private var trailingCheck: DispatchWorkItem?

    nonisolated static func windowLevel(above baseLevel: NSWindow.Level) -> NSWindow.Level {
        NSWindow.Level(rawValue: max(baseLevel.rawValue, NSWindow.Level.floating.rawValue) + 1)
    }

    init(view: WKWebView, above level: NSWindow.Level, behavior: NSWindow.CollectionBehavior) {
        self.view = view
        panel = UnconstrainedPlanePanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = behavior
        // 压在浮块、停靠成员栏与圆图标（.floating）之上，避免圆图标收起时盖住绕飞的飞机。
        panel.level = Self.windowLevel(above: level)
        view.setValue(false, forKey: "drawsBackground")
        panel.contentView = view
    }

    func syncLevel(above baseLevel: NSWindow.Level) {
        let target = Self.windowLevel(above: baseLevel)
        if panel.level != target { panel.level = target }
    }

    nonisolated private static func flightFrame(_ composer: CGRect, members: CGRect?) -> CGRect {
        composer.insetBy(dx: -margin, dy: -margin).union(members ?? .null)
    }

    func place(around composer: CGRect, including members: CGRect? = nil, chat: CGRect? = nil, visible: Bool) {
        let frame = Self.flightFrame(composer, members: members).union(chat ?? .null)
        if panel.frame != frame { panel.setFrame(frame, display: true) }
        let show = visible && active
        if show != panel.isVisible {
            if show { panel.orderFrontRegardless() } else { panel.orderOut(nil) }
        }
        watch(show && !PreviewCapture.floatingPlaneDemo)
    }

    /// 网页说：这会儿有没有飞机。没有就收起来。
    var active = true

    func close() {
        panel.orderOut(nil)
        watch(false)
    }

    /// 面板从「接鼠标」切回「穿透」时，WebView 收不到后续 pointerleave，必须显式通知网页释放悬停。
    private func setIgnoresMouse(_ ignore: Bool) {
        let wasTaking = !panel.ignoresMouseEvents
        panel.ignoresMouseEvents = ignore
        if ignore && wasTaking {
            Task { @MainActor [weak self] in
                _ = try? await self?.view.evaluateJavaScript("window.__planePointerLeft && window.__planePointerLeft()")
            }
        }
    }

    private func watch(_ on: Bool) {
        guard on != wanted else { return }
        wanted = on
        trailingCheck?.cancel()
        trailingCheck = nil
        monitors.forEach(NSEvent.removeMonitor)
        monitors.removeAll()
        setIgnoresMouse(true)
        guard on else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .leftMouseUp]
        if let outside = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.pointerMoved() }
        }) { monitors.append(outside) }
        if let inside = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.pointerMoved() }
            return event
        }) { monitors.append(inside) }
    }

    /// 鼠标动了。在面板外面：放开。在里面：问网页它是不是就在一架能点的飞机边上（或者正拽着一架）。
    func pointerMoved(at mouse: CGPoint = NSEvent.mouseLocation) {
        let frame = panel.frame
        guard panel.isVisible, frame.contains(mouse) else {
            trailingCheck?.cancel()
            trailingCheck = nil
            if !panel.ignoresMouseEvents, NSEvent.pressedMouseButtons == 0 { setIgnoresMouse(true) }
            return
        }
        let now = CACurrentMediaTime()
        let wait = 0.05 - (now - asked)
        if wait > 0 {
            if trailingCheck == nil {
                let item = DispatchWorkItem { [weak self] in
                    MainActor.assumeIsolated {
                        self?.trailingCheck = nil
                        self?.pointerMoved()
                    }
                }
                trailingCheck = item
                DispatchQueue.main.asyncAfter(deadline: .now() + wait + 0.01, execute: item)
            }
            return
        }
        trailingCheck?.cancel()
        trailingCheck = nil
        asked = now
        let x = Double(mouse.x - frame.minX), y = Double(frame.maxY - mouse.y)
        Task { @MainActor [weak self] in
            guard let self else { return }
            let near = try? await view.evaluateJavaScript("Boolean(window.__planeNear && window.__planeNear(\(x), \(y)))") as? Bool
            if wanted { setIgnoresMouse(near != true) }
        }
    }

    var takesMouse: Bool { !panel.ignoresMouseEvents }
    var frame: CGRect { panel.frame }
    var isVisible: Bool { panel.isVisible }
    var level: NSWindow.Level { panel.level }
}
