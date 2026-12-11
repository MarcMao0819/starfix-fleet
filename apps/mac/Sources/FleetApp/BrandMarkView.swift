import AppKit

/// 三根小柱，和程序图标同一个比例：矮、高、中。
final class BrandMarkView: NSView {
    override var intrinsicContentSize: NSSize {
        NSSize(width: 18, height: 16)
    }

    override func draw(_ dirtyRect: NSRect) {
        let color = NSColor(srgbRed: 37.0 / 255, green: 99.0 / 255, blue: 235.0 / 255, alpha: 1)
        let heights: [CGFloat] = [8, 14, 10]
        var x: CGFloat = 0
        for height in heights {
            let path = NSBezierPath(roundedRect: NSRect(x: x, y: 0, width: 5, height: height), xRadius: 2, yRadius: 2)
            color.setFill()
            path.fill()
            x += 7
        }
    }
}
