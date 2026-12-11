import CoreGraphics
import Foundation

/// 灵动岛贴在哪块屏的顶上：有没有刘海、刘海多大、岛至少多宽。
public struct IslandPlacement: Sendable, Equatable {
    public let hasNotch: Bool
    /// 刘海的宽和高（点）。没有刘海都是 0。
    public let notchWidth: CGFloat
    public let notchHeight: CGFloat
    /// 刘海中心在这块屏上的横坐标（AppKit 屏幕坐标）。没有刘海就是屏幕正中。
    public let notchMidX: CGFloat
    /// 岛再窄也不能比刘海窄，不然刘海会从岛边上露出来。
    public let minWidth: CGFloat

    public init(hasNotch: Bool, notchWidth: CGFloat, notchHeight: CGFloat, notchMidX: CGFloat, minWidth: CGFloat) {
        self.hasNotch = hasNotch
        self.notchWidth = notchWidth
        self.notchHeight = notchHeight
        self.notchMidX = notchMidX
        self.minWidth = minWidth
    }
}

/// 顶部灵动岛的位置。坐标沿用 AppKit 屏幕坐标（原点在左下）。
public enum IslandGeometry {
    /// 有刘海时，岛至少比刘海左右各宽出这么多。
    public static let sideOverhang: CGFloat = 10

    /// 窗口一出来先占多大。有刘海就是刘海那么大，正好盖在刘海上、看不出来，等网页量好大小再从这儿往两边长；
    /// 没刘海是一条细条，贴顶边正中（居中摆的内容在窗口长大时不漂，起点多大都一样）。
    public static func launchSize(_ placement: IslandPlacement) -> CGSize {
        guard placement.hasNotch else { return CGSize(width: 72, height: 8) }
        return CGSize(width: max(placement.notchWidth, 8), height: max(placement.notchHeight, 6))
    }

    /// 看这块屏有没有刘海。左右两块菜单区之间的缺口就是刘海；没有缺口就贴顶边正中。
    public static func placement(screenFrame: CGRect, safeTop: CGFloat,
                                 auxLeft: CGRect?, auxRight: CGRect?) -> IslandPlacement {
        if let left = auxLeft, let right = auxRight, left.width > 1, right.width > 1 {
            let gap = right.minX - left.maxX
            if gap > 1, gap < screenFrame.width - 20 {
                let height = max(safeTop, left.height, right.height, 0)
                return IslandPlacement(hasNotch: true, notchWidth: gap, notchHeight: height,
                                       notchMidX: left.maxX + gap / 2, minWidth: gap + sideOverhang * 2)
            }
        }
        return IslandPlacement(hasNotch: false, notchWidth: 0, notchHeight: 0,
                               notchMidX: screenFrame.midX, minWidth: 0)
    }

    /// 窗口顶边贴屏幕顶边，刘海中心落在离窗口左边缘 anchor 的地方（网页量好报上来的），
    /// 这样刘海正好藏在胶囊让出来的那一格里。内容比屏幕宽时收到屏幕宽度里，左右也不出屏。
    public static func frame(contentSize: CGSize, screenFrame: CGRect, notchMidX: CGFloat, anchor: CGFloat) -> CGRect {
        let width = min(max(contentSize.width, 0), screenFrame.width)
        let height = min(max(contentSize.height, 0), screenFrame.height)
        let wanted = notchMidX - min(max(anchor, 0), width)
        let x = min(max(wanted, screenFrame.minX), screenFrame.maxX - width)
        let y = screenFrame.maxY - height
        return CGRect(x: x, y: y, width: width, height: height)
    }
}
