import AppKit
import Foundation

/// 鼠标在屏幕上动了就叫一声，不管前台是哪个程序。
/// 成员栏「划到屏幕边就出来」和灵动岛「移上去就展开」都靠它：浮在别的程序上面、不抢焦点的窗口，
/// 自己收不到鼠标移动，所以要点一下才有反应；这里直接听全局的。
@MainActor
final class MouseWatch {
    static let shared = MouseWatch()

    private var handlers: [UUID: @MainActor () -> Void] = [:]
    private var globalMonitor: Any?
    private var localMonitor: Any?

    var installed: Bool { globalMonitor != nil || localMonitor != nil }

    func add(_ handler: @escaping @MainActor () -> Void) -> UUID {
        let id = UUID()
        handlers[id] = handler
        installIfNeeded()
        return id
    }

    func remove(_ id: UUID) {
        handlers[id] = nil
        guard handlers.isEmpty else { return }
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        if let localMonitor { NSEvent.removeMonitor(localMonitor) }
        globalMonitor = nil
        localMonitor = nil
    }

    private func installIfNeeded() {
        guard globalMonitor == nil else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .leftMouseDown]
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: mask) { _ in
            MainActor.assumeIsolated { MouseWatch.shared.fire() }
        }
        localMonitor = NSEvent.addLocalMonitorForEvents(matching: mask) { event in
            MainActor.assumeIsolated { MouseWatch.shared.fire() }
            return event
        }
    }

    private func fire() {
        for handler in handlers.values { handler() }
    }
}
