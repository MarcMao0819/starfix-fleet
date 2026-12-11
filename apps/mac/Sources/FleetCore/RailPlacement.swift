import CoreGraphics
import Foundation

/// 一块屏。整块的框用来判断挨不挨着，可见区域用来摆窗口（让开菜单栏和程序坞）。
public struct RailDisplay: Equatable, Sendable {
    public var frame: CGRect
    public var visible: CGRect

    public var id: String?

    public init(frame: CGRect, visible: CGRect, id: String? = nil) {
        self.frame = frame
        self.visible = visible
        self.id = id
    }
}

/// 成员栏贴在哪一块屏的哪一条真边上。坐标沿用 AppKit：原点在左下，越往上 y 越大。
public enum RailPlacement {
    /// 两边差出这么多还算挨着。再开一缝，鼠标就过不去，这边仍是真边。
    public static let touch: CGFloat = 1

    /// 贴 `side` 时用哪块屏。
    /// 右边：右边没有别的屏挨着的里面，最靠右的那块；一样靠右就用更靠上的，还一样用清单里靠前的
    /// （有菜单栏的屏排第一）。左边镜像。没有屏就是 nil。
    public static func host(among screens: [RailDisplay], side: DrawerSide, preferred: String? = nil) -> RailDisplay? {
        if let preferred, let screen = screens.first(where: { $0.id == preferred }) { return screen }
        guard !screens.isEmpty else { return nil }
        let indexed = screens.enumerated().map { (offset: $0.offset, element: $0.element) }
        let open = indexed.filter { item in
            let others = indexed.filter { $0.offset != item.offset }.map(\.element.frame)
            return !blocked(item.element.frame, by: others, side: side)
        }
        let pool = open.isEmpty ? indexed : open
        return pick(pool, side: side)
    }

    /// Half-open screen bounds give a shared vertical edge to the screen on its right.
    public static func dropScreen(at point: CGPoint, among screens: [RailDisplay]) -> RailDisplay? {
        if let hit = screens.first(where: { $0.frame.contains(point) }) { return hit }
        func distance(_ frame: CGRect) -> CGFloat {
            let dx = max(frame.minX - point.x, point.x - frame.maxX, 0)
            let dy = max(frame.minY - point.y, point.y - frame.maxY, 0)
            return dx * dx + dy * dy
        }
        return screens.min { distance($0.frame) < distance($1.frame) }
    }

    /// 窗口贴在这块屏的可见区域边上，竖着居中。高度超出可见区域时缩到可见区域那么高。
    public static func windowFrame(width: CGFloat, height: CGFloat, visible: CGRect, side: DrawerSide, topOffset: CGFloat? = nil) -> CGRect {
        let fitted = min(max(height, 0), max(visible.height, 0))
        let x = side == .right ? visible.maxX - width : visible.minX
        let centered = visible.minY + ((visible.height - fitted) / 2).rounded()
        let wanted = topOffset.map { visible.maxY - fitted - $0 } ?? centered
        let y = DrawerGeometry.clampY(wanted, height: fitted, in: visible)
        return CGRect(x: x, y: y, width: width, height: fitted)
    }

    private static func overlapsVertically(_ a: CGRect, _ b: CGRect) -> Bool {
        min(a.maxY, b.maxY) - max(a.minY, b.minY) > touch
    }

    /// 别的屏是不是贴着这一边，鼠标一推就会滑过去。
    private static func blocked(_ screen: CGRect, by others: [CGRect], side: DrawerSide) -> Bool {
        for other in others where overlapsVertically(screen, other) {
            if side == .right {
                if other.minX <= screen.maxX + touch && other.maxX > screen.maxX + touch { return true }
            } else if other.maxX >= screen.minX - touch && other.minX < screen.minX - touch {
                return true
            }
        }
        return false
    }

    private static func pick(_ pool: [(offset: Int, element: RailDisplay)], side: DrawerSide) -> RailDisplay? {
        if side == .right {
            return pool.max { a, b in
                if a.element.frame.maxX != b.element.frame.maxX { return a.element.frame.maxX < b.element.frame.maxX }
                if a.element.frame.maxY != b.element.frame.maxY { return a.element.frame.maxY < b.element.frame.maxY }
                return a.offset > b.offset
            }?.element
        }
        return pool.min { a, b in
            if a.element.frame.minX != b.element.frame.minX { return a.element.frame.minX < b.element.frame.minX }
            if a.element.frame.maxY != b.element.frame.maxY { return a.element.frame.maxY > b.element.frame.maxY }
            return a.offset < b.offset
        }?.element
    }
}
