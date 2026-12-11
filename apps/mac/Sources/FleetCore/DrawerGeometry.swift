import CoreGraphics
import Foundation

/// 成员抽屉贴在屏幕哪一边。
public enum DrawerSide: String, Sendable, Equatable {
    case left
    case right
}

/// 抽屉窗口的尺寸：整栏宽度与只露拉手时的宽度。
public struct DrawerMetrics: Sendable, Equatable {
    public let tabWidth: CGFloat
    public let fullWidth: CGFloat

    public init(tabWidth: CGFloat, fullWidth: CGFloat) {
        self.tabWidth = tabWidth
        self.fullWidth = fullWidth
    }
}

/// 抽屉吸边、开合的位置计算。全是纯函数，坐标沿用 AppKit 的屏幕坐标（原点在左下）。
public enum DrawerGeometry {
    /// 上下位置跟手但不出屏：窗口下沿夹在可见区域内。
    public static func clampY(_ y: CGFloat, height: CGFloat, in visible: CGRect) -> CGFloat {
        let maxY = visible.maxY - height
        if maxY <= visible.minY { return visible.maxY - height }
        return min(max(y, visible.minY), maxY)
    }

    /// 抽屉最多长到屏幕可见区域那么高：成员再多窗口也不出屏，多出来的在列表里滚。
    public static func maxHeight(in visible: CGRect) -> CGFloat {
        max(0, floor(visible.height))
    }

    /// 网页报上来的高度夹到上面这个上限。
    public static func fittedHeight(_ height: CGFloat, in visible: CGRect) -> CGFloat {
        min(max(0, height), maxHeight(in: visible))
    }

    /// 展开时整栏贴边的位置。
    public static func expandedFrame(side: DrawerSide, y: CGFloat, height: CGFloat,
                                     metrics: DrawerMetrics, in visible: CGRect) -> CGRect {
        let cy = clampY(y, height: height, in: visible)
        let x = side == .right ? visible.maxX - metrics.fullWidth : visible.minX
        return CGRect(x: x, y: cy, width: metrics.fullWidth, height: height)
    }

    /// 滑出动画的终点：整栏宽度不变，只把拉手那一条留在屏幕里。
    public static func slidFrame(side: DrawerSide, y: CGFloat, height: CGFloat,
                                 metrics: DrawerMetrics, in visible: CGRect) -> CGRect {
        let cy = clampY(y, height: height, in: visible)
        let x = side == .right
            ? visible.maxX - metrics.tabWidth
            : visible.minX - (metrics.fullWidth - metrics.tabWidth)
        return CGRect(x: x, y: cy, width: metrics.fullWidth, height: height)
    }

    /// 缩回以后的窗口：只剩拉手宽度，免得屏幕外那一截盖到相邻显示器上。
    public static func collapsedFrame(side: DrawerSide, y: CGFloat, height: CGFloat,
                                      metrics: DrawerMetrics, in visible: CGRect) -> CGRect {
        let cy = clampY(y, height: height, in: visible)
        let x = side == .right ? visible.maxX - metrics.tabWidth : visible.minX
        return CGRect(x: x, y: cy, width: metrics.tabWidth, height: height)
    }

    /// 默认位置：贴右边、竖着居中。
    public static func defaultFrame(height: CGFloat, metrics: DrawerMetrics, in visible: CGRect) -> CGRect {
        expandedFrame(side: .right, y: visible.midY - height / 2, height: height, metrics: metrics, in: visible)
    }

    /// 拖完松手：按窗口中线离哪边近吸到哪边，上下位置跟手（夹在屏内）。
    public static func snap(dropFrame: CGRect, metrics: DrawerMetrics,
                            in visible: CGRect) -> (side: DrawerSide, frame: CGRect) {
        let side: DrawerSide = dropFrame.midX < visible.midX ? .left : .right
        let frame = expandedFrame(side: side, y: dropFrame.minY, height: dropFrame.height,
                                  metrics: metrics, in: visible)
        return (side, frame)
    }
}
