import CoreGraphics
import Foundation

/// 成员栏的程序坞放大。纯函数：给各行不放大时的位置和鼠标位置，算每行放大多少、往哪挪。
public enum DockLayout {
    public struct Result: Equatable, Sendable {
        /// 每行的缩放倍数。
        public let scales: [CGFloat]
        /// 每行上沿相对不放大时挪了多少。
        public let offsets: [CGFloat]
    }

    /// 正对鼠标那一行放大到多少倍。
    public static let magnification: CGFloat = 1.32
    /// 放大影响几行（高斯宽度，单位是「行」）。
    public static let sigma: CGFloat = 1.0

    /// `tops[i]` 是第 i 行不放大时的上沿（相邻两行之间隔 `gap`），`pointer` 是鼠标在同一坐标里的位置，
    /// `amp` 从 0 到 1 渐入。整列被撑开，但鼠标底下那一点不动，跟系统程序坞一样。
    public static func compute(tops: [CGFloat], heights: [CGFloat], gap: CGFloat, pitch: CGFloat,
                               pointer: CGFloat?, amp: CGFloat,
                               magnification: CGFloat = DockLayout.magnification,
                               sigma: CGFloat = DockLayout.sigma) -> Result {
        let n = min(tops.count, heights.count)
        guard n > 0, let p = pointer, amp > 0, pitch > 0, sigma > 0 else {
            return Result(scales: Array(repeating: 1, count: n), offsets: Array(repeating: 0, count: n))
        }
        var scales = [CGFloat](repeating: 1, count: n)
        var ys = [CGFloat](repeating: 0, count: n)
        var acc = tops[0]
        for i in 0..<n {
            let d = (p - (tops[i] + heights[i] / 2)) / pitch
            scales[i] = 1 + (magnification - 1) * amp * exp(-d * d / (2 * sigma * sigma))
            ys[i] = acc
            acc += heights[i] * scales[i] + gap
        }
        // 鼠标那一点在放大后的排布里落在哪：在行内按比例，在行前的间距里按原样偏移。
        var mapped: CGFloat?
        for i in 0..<n where mapped == nil {
            if p < tops[i] {
                mapped = ys[i] - (tops[i] - p)
            } else if p <= tops[i] + heights[i] {
                mapped = ys[i] + (p - tops[i]) * scales[i]
            }
        }
        let last = n - 1
        let mp = mapped ?? (ys[last] + heights[last] * scales[last] + (p - tops[last] - heights[last]))
        let shift = p - mp
        return Result(scales: scales, offsets: (0..<n).map { ys[$0] + shift - tops[$0] })
    }

    /// 阻尼弹簧从 0 走到 1。`t` 是秒，`damping` 是阻尼比（1 是不回弹），`frequency` 是固有频率。
    public static func spring(_ t: Double, damping z: Double, frequency w: Double) -> Double {
        guard t > 0 else { return 0 }
        if z >= 1 {
            return 1 - exp(-w * t) * (1 + w * t)
        }
        let wd = w * (1 - z * z).squareRoot()
        return 1 - exp(-z * w * t) * (cos(wd * t) + (z * w / wd) * sin(wd * t))
    }
}
