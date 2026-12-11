import CoreGraphics
import Foundation

/// 灵动岛收着时怎么收。
public enum IslandCompactStyle: String, Sendable, Equatable {
    /// 刘海左右各长出一小块。
    case wings
    /// 不往两边长，从刘海往下垂一小条。
    case drop
}

/// 灵动岛画不画。
public enum IslandSetting: String, Sendable, Equatable {
    /// 只在大刘海的机器上画。
    case auto
    case on
    case off
}

/// 灵动岛现在是哪个大小。
public enum IslandMode: Equatable, Sendable {
    /// 没事：就是刘海。
    case idle
    /// 有事在进行，收着。
    case compact
    /// 新事件，弹一下。
    case toast
    /// 展开。`contentHeight` 是刘海以下那块内容的高度。
    case open(contentHeight: CGFloat)
}

/// 岛这一刻的外形。
public struct IslandShape: Equatable, Sendable {
    public let size: CGSize
    /// 下面两个角的圆角。
    public let radius: CGFloat
    /// 刘海两侧那一条有多高（内容只能放在刘海两侧或刘海下面）。
    public let band: CGFloat
    /// 刘海两侧的内容显不显示。
    public let showsWings: Bool

    public init(size: CGSize, radius: CGFloat, band: CGFloat, showsWings: Bool) {
        self.size = size
        self.radius = radius
        self.band = band
        self.showsWings = showsWings
    }
}

/// 灵动岛的大小全从这块屏的刘海量出来：不同机型刘海宽窄高矮不一样，没刘海的屏是顶边正中的一粒胶囊。
public enum IslandLayout {
    /// 刘海一侧长出来的宽度。
    public static let wing: CGFloat = 44
    /// 没刘海的屏上，收着时那粒胶囊的高。
    public static let pillHeight: CGFloat = 28
    public static let dropHeight: CGFloat = 28
    public static let toastHeight: CGFloat = 42
    public static let toastWidth: CGFloat = 360
    public static let openWidth: CGFloat = 380
    /// 刘海至少这么宽才算大刘海。比这窄的是摄像头挖孔，岛贴上去对不上、还会盖住菜单栏图标。
    public static let minNotchWidth: CGFloat = 120

    /// 这块屏画不画岛。「自动」只在大刘海的机器上画；挖孔屏和没刘海的屏不画。
    public static func draws(setting: IslandSetting, placement: IslandPlacement) -> Bool {
        switch setting {
        case .on: return true
        case .off: return false
        case .auto: return placement.hasNotch && placement.notchWidth >= minNotchWidth
        }
    }

    public static func shape(mode: IslandMode, style: IslandCompactStyle, placement: IslandPlacement) -> IslandShape {
        let notchW = placement.hasNotch ? placement.notchWidth : 0
        let band = placement.hasNotch ? placement.notchHeight : 0
        switch mode {
        case .idle:
            return IslandShape(size: CGSize(width: notchW, height: band), radius: cornerRadius(band), band: band, showsWings: false)
        case .compact:
            if style == .wings || !placement.hasNotch {
                let height = max(band, pillHeight)
                return IslandShape(size: CGSize(width: notchW + wing * 2, height: height),
                                   radius: cornerRadius(height), band: height, showsWings: true)
            }
            let height = band + dropHeight
            return IslandShape(size: CGSize(width: max(notchW, 132), height: height), radius: 14, band: band, showsWings: false)
        case .toast:
            let top = placement.hasNotch ? band : 0
            return IslandShape(size: CGSize(width: max(toastWidth, notchW + wing * 2), height: top + toastHeight + (placement.hasNotch ? 0 : 4)),
                               radius: 20, band: top, showsWings: placement.hasNotch)
        case .open(let contentHeight):
            let top = placement.hasNotch ? band : 10
            return IslandShape(size: CGSize(width: max(openWidth, notchW + wing * 2 + 40), height: top + max(0, contentHeight)),
                               radius: 30, band: top, showsWings: placement.hasNotch)
        }
    }

    /// 刘海本身下面两个角的圆角，跟着高度走。
    public static func cornerRadius(_ height: CGFloat) -> CGFloat {
        min(14, max(8, height * 0.34))
    }

    /// 岛在屏幕上的位置：顶边贴屏幕顶边，左右以刘海中心对齐（AppKit 屏幕坐标，原点在左下）。
    public static func frame(size: CGSize, screenFrame: CGRect, notchMidX: CGFloat) -> CGRect {
        let width = min(size.width, screenFrame.width)
        let x = min(max(notchMidX - width / 2, screenFrame.minX), screenFrame.maxX - width)
        return CGRect(x: x, y: screenFrame.maxY - size.height, width: width, height: size.height)
    }
}
