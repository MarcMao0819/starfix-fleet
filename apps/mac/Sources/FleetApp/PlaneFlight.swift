import AppKit
import QuartzCore

/// 飞行轨迹贴近屏幕顶部菜单栏时不被系统往下推，保证起终点精准对准头像与圆图标。
private final class UnconstrainedFlightPanel: NSPanel {
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

/// 一架送达的纸飞机在网页窗口外面的那一段：从它在屏幕上的位置飞到成员栏里那位成员的头像上，闪一下。
/// 网页只画得到自己的窗口，成员栏是另一个窗口，所以这一段画在一块透明、不接鼠标的小面板上。
/// 飞机的样子跟 `paper-plane.js` 里那架一样（同一组折面、同样的明暗），全程交给系统图层动画，不逐帧算。
@MainActor
final class PlaneFlight {
    /// 飞行路线和时长（纯算式，测试用得到）。坐标是屏幕坐标，y 朝上；heading 是度数，0 朝右，逆时针为正。
    struct Route: Equatable {
        var start: CGPoint, bend1: CGPoint, bend2: CGPoint, end: CGPoint
        var seconds: Double
        var frame: CGRect

        init(from start: CGPoint, heading: CGFloat, to target: CGRect) {
            let end = CGPoint(x: target.midX, y: target.midY)
            let reach = hypot(end.x - start.x, end.y - start.y)
            let lead = min(max(reach * 0.35, 36), 170)
            let turn = heading * .pi / 180
            // 先顺着它原来的朝向冲出去一段，再压个弯对准头像，不原地掉头。
            let bend1 = CGPoint(x: start.x + cos(turn) * lead, y: start.y + sin(turn) * lead)
            let lift = min(reach * 0.18, 90)
            let bend2 = CGPoint(x: end.x + (start.x - end.x) * 0.3, y: end.y + (start.y - end.y) * 0.3 + lift)
            self.start = start; self.bend1 = bend1; self.bend2 = bend2; self.end = end
            seconds = Double(min(max(reach * 0.0012, 0.52), 1.15))
            let xs = [start.x, bend1.x, bend2.x, end.x], ys = [start.y, bend1.y, bend2.y, end.y]
            let pad = max(target.width, target.height) + 40
            frame = CGRect(x: xs.min()! - pad, y: ys.min()! - pad, width: xs.max()! - xs.min()! + 2 * pad, height: ys.max()! - ys.min()! + 2 * pad).integral
        }
    }

    private static var live: [PlaneFlight] = []
    private let panel: NSPanel

    /// 起飞。`size` 是飞机在屏幕上的边长（网页里是 28 点乘它当时的缩放）；`above` 是成员栏窗口的层级，面板压在它上面。
    static func fly(from start: CGPoint, heading: CGFloat, size: CGFloat, to target: CGRect, above level: NSWindow.Level,
                    done: @escaping @MainActor () -> Void) {
        let flight = PlaneFlight(Route(from: start, heading: heading, to: target), size: size, target: target, level: level) { flight in
            live.removeAll { $0 === flight }
            done()
        }
        live.append(flight)
    }

    private init(_ route: Route, size: CGFloat, target: CGRect, level: NSWindow.Level, finished: @escaping @MainActor (PlaneFlight) -> Void) {
        panel = UnconstrainedFlightPanel(contentRect: route.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.level = NSWindow.Level(rawValue: level.rawValue + 1)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]
        let view = NSView(frame: CGRect(origin: .zero, size: route.frame.size))
        view.wantsLayer = true
        panel.contentView = view
        guard let stage = view.layer else { finished(self); return }
        let local = { (p: CGPoint) in CGPoint(x: p.x - route.frame.minX, y: p.y - route.frame.minY) }

        let plane = Self.planeLayer(size: size)
        plane.position = local(route.end)
        plane.opacity = 0
        stage.addSublayer(plane)

        let path = CGMutablePath()
        path.move(to: local(route.start))
        path.addCurve(to: local(route.end), control1: local(route.bend1), control2: local(route.bend2))
        let move = CAKeyframeAnimation(keyPath: "position")
        move.path = path
        move.rotationMode = .rotateAuto
        move.calculationMode = .paced
        let shrink = CAKeyframeAnimation(keyPath: "transform.scale")
        shrink.values = [1, 1, 0.42]
        shrink.keyTimes = [0, 0.45, 1]
        let fade = CAKeyframeAnimation(keyPath: "opacity")
        fade.values = [1, 1, 0]
        fade.keyTimes = [0, 0.82, 1]
        let flightGroup = CAAnimationGroup()
        flightGroup.animations = [move, shrink, fade]
        flightGroup.duration = route.seconds
        flightGroup.timingFunction = CAMediaTimingFunction(controlPoints: 0.45, 0.05, 0.3, 1)

        let spot = local(route.end)
        let blingSeconds = 0.62
        CATransaction.begin()
        CATransaction.setCompletionBlock { [self] in
            // 飞到了：在头像上闪一下，闪完把面板撤掉。
            let pieces = Self.blingLayers(at: spot, size: max(target.width, target.height))
            CATransaction.begin()
            CATransaction.setCompletionBlock { [self] in
                panel.orderOut(nil)
                finished(self)
            }
            for (layer, animation) in pieces {
                stage.addSublayer(layer)
                animation.duration = blingSeconds
                layer.add(animation, forKey: "bling")
            }
            CATransaction.commit()
        }
        plane.add(flightGroup, forKey: "flight")
        CATransaction.commit()
        panel.orderFrontRegardless()
    }

    // MARK: 画

    private static let paper = NSColor.white
    private static let shade = NSColor(srgbRed: 0x56 / 255, green: 0x62 / 255, blue: 0x7A / 255, alpha: 1)
    private static func mix(_ share: CGFloat) -> CGColor { (shade.blended(withFraction: share, of: paper) ?? paper).cgColor }

    /// 跟网页里同一架折纸飞镖：40×40 的格子里，机头朝右。图层坐标 y 朝上，所以把网页的 y 翻过来。
    private static func outline(_ points: [(CGFloat, CGFloat)], closed: Bool = true) -> CGPath {
        let path = CGMutablePath()
        path.addLines(between: points.map { CGPoint(x: $0.0, y: 40 - $0.1) })
        if closed { path.closeSubpath() }
        return path
    }

    private static func planeLayer(size: CGFloat) -> CALayer {
        let body = CALayer()
        body.bounds = CGRect(x: 0, y: 0, width: 40, height: 40)
        let faces: [([(CGFloat, CGFloat)], CGFloat)] = [
            ([(38.6, 20), (2.6, 5), (4.2, 12)], 1),                     // 上翼外片
            ([(38.6, 20), (4.2, 12), (5, 17.4)], 0.88),                 // 上翼压着的折角
            ([(38.6, 20), (5, 17.4), (7.2, 20), (5, 22.6)], 0.52),      // 往下折的机身
            ([(38.6, 20), (5, 22.6), (4.2, 28)], 0.72),                 // 下翼压着的折角
            ([(38.6, 20), (4.2, 28), (2.6, 35)], 0.84),                 // 下翼外片
        ]
        for (points, share) in faces {
            let face = CAShapeLayer()
            face.path = outline(points)
            face.fillColor = mix(share)
            body.addSublayer(face)
        }
        let lines: [([(CGFloat, CGFloat)], Bool, CGFloat, CGFloat)] = [
            ([(38.6, 20), (2.6, 5), (4.2, 12), (5, 17.4), (7.2, 20), (5, 22.6), (4.2, 28), (2.6, 35)], true, 0.62, 0.7),   // 纸边
            ([(38.6, 20), (4.2, 12)], false, 0.34, 0.55), ([(38.6, 20), (4.2, 28)], false, 0.34, 0.55),                    // 两道折痕
            ([(38.6, 20), (7.2, 20)], false, 0.55, 0.6),                                                                    // 机身中线
        ]
        for (points, closed, alpha, width) in lines {
            let line = CAShapeLayer()
            line.path = outline(points, closed: closed)
            line.fillColor = nil
            line.strokeColor = shade.withAlphaComponent(alpha).cgColor
            line.lineWidth = width
            line.lineJoin = .round
            line.lineCap = .round
            body.addSublayer(line)
        }
        let trail = CAGradientLayer()                                    // 尾巴后面一小段渐淡的尾迹
        trail.frame = CGRect(x: -16, y: 18.6, width: 20, height: 2.8)
        trail.startPoint = CGPoint(x: 0, y: 0.5)
        trail.endPoint = CGPoint(x: 1, y: 0.5)
        trail.colors = [NSColor.white.withAlphaComponent(0).cgColor, NSColor.white.withAlphaComponent(0.55).cgColor]
        trail.cornerRadius = 1.4
        body.insertSublayer(trail, at: 0)
        body.shadowColor = NSColor(srgbRed: 20 / 255, green: 28 / 255, blue: 48 / 255, alpha: 1).cgColor
        body.shadowOpacity = 0.34
        body.shadowRadius = 2.5
        body.shadowOffset = .zero

        let holder = CALayer()                                            // 外层管位置和朝向，里层管大小
        holder.bounds = CGRect(x: 0, y: 0, width: size, height: size)
        body.position = CGPoint(x: size / 2, y: size / 2)
        body.setAffineTransform(CGAffineTransform(scaleX: size / 40, y: size / 40))
        holder.addSublayer(body)
        return holder
    }

    /// 落在深色玻璃上的那一下：一圈绿环荡开，中间白光一闪，三粒小星往外溅。
    private static func blingLayers(at spot: CGPoint, size: CGFloat) -> [(CALayer, CAAnimation)] {
        func group(_ pairs: [(String, [Any], [NSNumber])]) -> CAAnimationGroup {
            let all = CAAnimationGroup()
            all.animations = pairs.map { key, values, times in
                let one = CAKeyframeAnimation(keyPath: key)
                one.values = values
                one.keyTimes = times
                return one
            }
            all.timingFunction = CAMediaTimingFunction(name: .easeOut)
            all.fillMode = .forwards
            all.isRemovedOnCompletion = false
            return all
        }
        let side = max(28, size)
        var out: [(CALayer, CAAnimation)] = []
        let ring = CAShapeLayer()
        ring.bounds = CGRect(x: 0, y: 0, width: side, height: side)
        ring.position = spot
        ring.path = CGPath(ellipseIn: ring.bounds.insetBy(dx: 1, dy: 1), transform: nil)
        ring.fillColor = nil
        ring.strokeColor = NSColor(srgbRed: 0x40 / 255, green: 0xDB / 255, blue: 0x87 / 255, alpha: 1).cgColor
        ring.lineWidth = 1.5
        ring.shadowColor = ring.strokeColor
        ring.shadowOpacity = 0.45
        ring.shadowRadius = 6
        ring.shadowOffset = .zero
        ring.opacity = 0
        out.append((ring, group([("transform.scale", [0.55, 1.05, 1.5], [0, 0.45, 1]), ("opacity", [0, 1, 0], [0, 0.2, 1])])))
        let glint = CAShapeLayer()
        glint.bounds = ring.bounds
        glint.position = spot
        glint.path = CGPath(ellipseIn: glint.bounds, transform: nil)
        glint.fillColor = NSColor.white.cgColor
        glint.opacity = 0
        out.append((glint, group([("transform.scale", [0.2, 0.9, 1.1], [0, 0.35, 1]), ("opacity", [0, 0.55, 0], [0, 0.18, 0.7])])))
        for (index, turn) in [CGFloat(-0.5), 0.7, 2.5].enumerated() {
            let star = CAShapeLayer()
            let r: CGFloat = index == 0 ? 4.5 : 3.2
            let shape = CGMutablePath()
            for k in 0..<8 {
                let radius = k % 2 == 0 ? r : r * 0.32
                let point = CGPoint(x: r + cos(CGFloat(k) * .pi / 4) * radius, y: r + sin(CGFloat(k) * .pi / 4) * radius)
                if k == 0 { shape.move(to: point) } else { shape.addLine(to: point) }
            }
            shape.closeSubpath()
            star.bounds = CGRect(x: 0, y: 0, width: 2 * r, height: 2 * r)
            star.path = shape
            star.fillColor = NSColor.white.cgColor
            star.opacity = 0
            let reach = side * 0.5 + 9
            let from = CGPoint(x: spot.x + cos(turn) * side * 0.3, y: spot.y + sin(turn) * side * 0.3)
            let to = CGPoint(x: spot.x + cos(turn) * reach, y: spot.y + sin(turn) * reach)
            star.position = to
            out.append((star, group([("position", [NSValue(point: from), NSValue(point: to)], [0, 1]),
                                     ("transform.scale", [0.3, 1, 0.5], [0, 0.4, 1]), ("opacity", [0, 1, 0], [0, 0.3, 1])])))
        }
        return out
    }
}
