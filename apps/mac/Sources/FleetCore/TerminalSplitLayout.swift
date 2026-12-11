import CoreGraphics
import Foundation

/// 主窗口右侧终端的位置。分栏自动布局会给网页写一条 1 点宽的边，和网页自己的安全区对不上，
/// 所以这里只算帧，调用方按帧摆，不再让分栏去排。
public enum TerminalSplitLayout {
    /// 左边网页至少留这么宽，剩下的给右边终端。和原先点「看终端」时分隔条的位置同一条规则。
    public static let minimumWebWidth: CGFloat = 420
    /// 分隔条落在总宽的这个比例上；比最小网页宽度还靠左时，改用最小宽度。
    public static let webFraction: CGFloat = 0.56

    public struct Frames: Equatable, Sendable {
        public var web: CGRect
        public var terminal: CGRect
    }

    /// 终端收起时网页铺满，终端框仍停在右边（藏着，避免盖住左上角）。
    /// `floorWebWidth` 为真时用「至少 420，否则 56%」；为假时只用 56%（从浮层收回分栏时的那条）。
    /// 宽度收成整点，和系统分栏把分隔位置收成整点一致。
    public static func frames(in bounds: CGRect, shown: Bool, thickness: CGFloat, floorWebWidth: Bool) -> Frames {
        let width = max(0, bounds.width)
        let height = max(0, bounds.height)
        let origin = bounds.origin
        let gap = max(0, thickness)
        var webWidth = width * webFraction
        if floorWebWidth {
            webWidth = max(minimumWebWidth, webWidth)
        }
        webWidth = floor(webWidth)
        webWidth = min(max(0, webWidth), max(0, width - gap))
        let terminal = CGRect(
            x: origin.x + webWidth + gap,
            y: origin.y,
            width: max(0, width - webWidth - gap),
            height: height
        )
        let web = CGRect(
            x: origin.x,
            y: origin.y,
            width: shown ? webWidth : width,
            height: height
        )
        return Frames(web: web, terminal: terminal)
    }
}

/// 单独的终端窗口。贴在主窗旁边；旁边放不下就收进屏幕可见区，不从屏幕原点起摆。
public enum TerminalWindowPlacement {
    public static let defaultSize = CGSize(width: 760, height: 500)

    public static func frame(beside host: CGRect, visible: CGRect, size: CGSize = defaultSize,
                             gap: CGFloat = 12, fitBeside: Bool = false) -> CGRect {
        var width = min(max(1, size.width), max(1, visible.width))
        let height = min(max(1, size.height), max(1, visible.height))
        if fitBeside {
            let room = max(visible.maxX - host.maxX, host.minX - visible.minX) - gap
            // Leave the conversation uncovered if a usable terminal fits on either side.
            if room >= 320 { width = min(width, room) }
        }
        let onRight = host.maxX + gap
        let onLeft = host.minX - gap - width
        let x: CGFloat
        if onRight + width <= visible.maxX {
            x = onRight
        } else if onLeft >= visible.minX {
            x = onLeft
        } else {
            x = min(max(visible.minX, onRight), visible.maxX - width)
        }
        let y = min(max(visible.minY, host.midY - height / 2), visible.maxY - height)
        return CGRect(
            x: min(max(visible.minX, x), visible.maxX - width),
            y: y,
            width: width,
            height: height
        )
    }
}
