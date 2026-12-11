import AppKit

/// 极简浮窗直接拖动。弹窗网页在空白处按住拖时只上报阶段（start/move/end/cancel），
/// 指针位置取 Mac 侧的 pointerLocation，再走面板原有的拖动管线：整组一起走、贴边、记住摆法。
@MainActor
final class FloatingDrag {
    private weak var activePanel: ModulePanel?
    private var origin = CGPoint.zero

    var active: Bool { activePanel != nil }

    func isDragging(_ id: String) -> Bool {
        activePanel?.moduleID == id
    }

    func cancel(at point: CGPoint) {
        guard let panel = activePanel else { return }
        activePanel = nil
        origin = .zero
        if panel.dragging {
            panel.endDrag?(point, false)
        }
    }

    func cancelGroup(_ group: [String: NSWindow], at point: CGPoint) {
        guard let panel = activePanel, group.values.contains(where: { $0 === panel }) else { return }
        cancel(at: point)
    }

    func receive(phase: String, panel: ModulePanel, point: CGPoint) {
        switch phase {
        case "start":
            if activePanel != nil {
                cancel(at: point)
            }
            origin = point
            activePanel = panel
            panel.startDrag?(false)
        case "move":
            guard activePanel === panel else { return }
            panel.drag?(CGPoint(x: point.x - origin.x, y: point.y - origin.y))
        case "end", "cancel":
            guard activePanel === panel else { return }
            activePanel = nil
            origin = .zero
            panel.endDrag?(point, false)
        default:
            return
        }
    }
}
