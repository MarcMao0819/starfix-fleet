import CoreGraphics
import Foundation

public struct ModulePlacement: Codable, Equatable {
    /// Inside the client these are fractions of the content area. Desktop frames use AppKit points.
    public var rect: WindowLayoutStore.StoredRect
    public var desktop: Bool
    public var screenEdge: String?
    public var tucked: Bool?
    public var undockedWidth: CGFloat?
    public var expandedHeight: CGFloat?
    public var group: String?
    public var layer: Int

    public init(_ frame: CGRect, desktop: Bool, group: String? = nil, layer: Int = 0) {
        rect = .init(frame)
        self.desktop = desktop
        self.group = group
        self.layer = layer
    }
}

public enum ModuleLayout {
    public static func fitOnRemainingDisplays(_ placements: [String:ModulePlacement], screens: [RailDisplay]) -> [String:ModulePlacement] {
        var fitted = placements
        let groups = Dictionary(grouping:placements.filter { $0.value.desktop },by:{ $0.value.group ?? "piece:" + $0.key })
        for members in groups.values {
            let bounds = members.map { $0.value.rect.cgRect }.reduce(CGRect.null) { $0.union($1) }
            guard let display = DisplayGeometry.hostScreen(for:bounds,among:screens), !display.visible.contains(bounds) else { continue }
            let screen = display.visible
            let scale = min(1,screen.width/max(1,bounds.width),screen.height/max(1,bounds.height))
            let x = min(max(screen.minX,bounds.minX),screen.maxX-bounds.width*scale)
            let y = min(max(screen.minY,bounds.minY),screen.maxY-bounds.height*scale)
            for (key,entry) in members {
                let r = entry.rect.cgRect
                fitted[key]?.rect = .init(CGRect(x:x+(r.minX-bounds.minX)*scale,y:y+(r.minY-bounds.minY)*scale,
                                                width:r.width*scale,height:r.height*scale))
            }
        }
        return fitted
    }
    /// Preserve the old host when a content measurement grows across a display seam.
    public static func visibleFrame(_ proposed: CGRect, anchoredAt anchor: CGRect, screens: [RailDisplay]) -> CGRect {
        guard let area = DisplayGeometry.hostScreen(for: anchor, among: screens)?.visible,
              !area.isEmpty else { return proposed }
        let width = min(proposed.width, area.width), height = min(proposed.height, area.height)
        return CGRect(x: min(max(area.minX, proposed.minX.rounded()), area.maxX - width),
                      y: min(max(area.minY, proposed.minY.rounded()), area.maxY - height),
                      width: width, height: height)
    }

    public struct Guide {
        public let coordinate: CGFloat
        public let centered: Bool
        public let start, end: CGFloat
    }

    public struct Alignment {
        public var dx: CGFloat = 0
        public var dy: CGFloat = 0
        public var neighbor: String?
        public var vertical: Guide?
        public var horizontal: Guide?
    }

    private struct Candidate {
        let delta: CGFloat
        let guide: Guide?
    }

    public static func align(
        _ frames: [String: CGRect], against others: [String: CGRect], screen: CGRect,
        threshold: CGFloat = 10, gap: CGFloat = 8, overlap: CGFloat = 12
    ) -> Alignment {
        let box = frames.values.reduce(CGRect.null) { $0.union($1) }
        guard !box.isNull else { return Alignment() }
        var x: Candidate?
        var y: Candidate?
        func consider(_ best: inout Candidate?, _ source: CGFloat, _ target: CGFloat, _ guide: Guide?) {
            let d = target - source
            if abs(d) <= threshold && abs(d) < abs(best?.delta ?? .greatestFiniteMagnitude) {
                best = Candidate(delta: d, guide: guide)
            }
        }
        func vx(_ value: CGFloat, _ ref: CGRect, _ center: Bool = false) -> Guide {
            Guide(
                coordinate: value, centered: center, start: min(box.minY, ref.minY) - 12,
                end: max(box.maxY, ref.maxY) + 12)
        }
        func hy(_ value: CGFloat, _ ref: CGRect, _ center: Bool = false) -> Guide {
            Guide(
                coordinate: value, centered: center, start: min(box.minX, ref.minX) - 12,
                end: max(box.maxX, ref.maxX) + 12)
        }
        consider(&x, box.minX, screen.minX + gap, vx(screen.minX + gap, box))
        consider(&x, box.maxX, screen.maxX - gap, vx(screen.maxX - gap, box))
        consider(&y, box.minY, screen.minY + gap, hy(screen.minY + gap, box))
        consider(&y, box.maxY, screen.maxY - gap, hy(screen.maxY - gap, box))
        let ordered = others.sorted { $0.key < $1.key }
        for (_, r) in frames.sorted(by: { $0.key < $1.key }) {
            for (_, o) in ordered {
                consider(&x, r.minX, o.minX, vx(o.minX, o))
                consider(&x, r.maxX, o.maxX, vx(o.maxX, o))
                consider(&x, r.midX, o.midX, vx(o.midX, o, true))
                consider(&y, r.minY, o.minY, hy(o.minY, o))
                consider(&y, r.maxY, o.maxY, hy(o.maxY, o))
                consider(&y, r.midY, o.midY, hy(o.midY, o, true))
                if min(r.maxY, o.maxY) - max(r.minY, o.minY) >= overlap {
                    consider(&x, r.minX, o.maxX + gap, nil)
                    consider(&x, r.maxX, o.minX - gap, nil)
                }
                if min(r.maxX, o.maxX) - max(r.minX, o.minX) >= overlap {
                    consider(&y, r.minY, o.maxY + gap, nil)
                    consider(&y, r.maxY, o.minY - gap, nil)
                }
            }
        }
        var result = Alignment(
            dx: x?.delta ?? 0, dy: y?.delta ?? 0, neighbor: nil, vertical: x?.guide, horizontal: y?.guide)
        for (_, frame) in frames.sorted(by: { $0.key < $1.key }) {
            let r = frame.offsetBy(dx: result.dx, dy: result.dy)
            for (id, o) in ordered {
                let horizontal =
                    min(r.maxY, o.maxY) - max(r.minY, o.minY) >= overlap
                    && (abs(r.maxX + gap - o.minX) < 1.6 || abs(o.maxX + gap - r.minX) < 1.6)
                let vertical =
                    min(r.maxX, o.maxX) - max(r.minX, o.minX) >= overlap
                    && (abs(r.maxY + gap - o.minY) < 1.6 || abs(o.maxY + gap - r.minY) < 1.6)
                if horizontal || vertical {
                    result.neighbor = id
                    return result
                }
            }
        }
        return result
    }

    public static func snap(
        _ frame: CGRect, against neighbors: [String: CGRect], screen: CGRect,
        threshold: CGFloat = 10, gap: CGFloat = 8, overlap: CGFloat = 12
    ) -> (origin: CGPoint, neighbor: String?) {
        let result = align(
            ["piece": frame], against: neighbors, screen: screen, threshold: threshold, gap: gap, overlap: overlap)
        return (CGPoint(x: frame.minX + result.dx, y: frame.minY + result.dy), result.neighbor)
    }
}
