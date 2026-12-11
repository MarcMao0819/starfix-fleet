import CoreGraphics
import FleetCore

/// Available height for the *whole* editor, including its buttons and attachments.
struct ComposerTextFit {
    let limit: CGFloat
    let fromBottom: Bool

    static func resized(_ frame: CGRect, to size: CGSize, fromBottom: Bool) -> CGRect {
        CGRect(x: frame.minX, y: fromBottom ? frame.minY : frame.maxY - size.height,
               width: size.width, height: size.height)
    }

    init(composer: CGRect, neighbors: [CGRect], dock: [CGRect], side: SeamDetector.Edge?,
         obstacles: [CGRect], screen: CGRect) {
        fromBottom = !neighbors.isEmpty || side == .bottom
        if side == .left || side == .right {
            // The member column shares the editor's vertical extent.
            limit = composer.height
        } else if fromBottom {
            // A stack grows upwards from the editor's lower seam. Leave any unrelated
            // window (such as the status strip) where it is.
            let stack = (neighbors + dock).reduce(composer) { $0.union($1) }
            let ceiling = obstacles.filter {
                $0.minY >= stack.maxY && $0.minX < stack.maxX && $0.maxX > stack.minX
            }.map(\.minY).min() ?? screen.maxY
            limit = composer.height + max(0, (min(ceiling, screen.maxY) - stack.maxY).rounded(.down))
        } else {
            // A standalone editor holds its top edge, including when the draft is cleared.
            limit = max(composer.height, (composer.maxY - screen.minY).rounded(.down))
        }
    }
}
