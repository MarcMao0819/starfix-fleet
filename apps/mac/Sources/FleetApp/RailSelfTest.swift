import AppKit
import Foundation

/// 成员栏自测。起程序时设 `FLEET_RAIL_SELFTEST=<结果文件>`：数据到了以后，拿一只假鼠标沿栏匀速走一个来回
/// （不动真鼠标），记每一帧主线程忙了几毫秒、两帧之间隔了多久，写进结果文件。改动效前后各跑一次拿来比。
@MainActor
final class RailSelfTest {
    private let engine: RailEngine
    private let output: URL
    private weak var host: NSView?
    private var link: CADisplayLink?
    private var observer: CFRunLoopObserver?
    private var began: Double = 0
    private var lastTick: Double = 0
    private var wokeAt: Double = 0
    private var sweeping = false
    private var busy: [Double] = []
    private var gaps: [Double] = []
    private weak var window: NSWindow?
    /// 停在中间那一下：鼠标底下（胶囊上）点下去归不归我们的窗口；窗口里空着的地方归不归别人。
    private var hitOnPill: Bool?
    private var hitOffPill: Bool?

    /// 结果文件写在哪。没设就是不自测。
    static let outputPath: String? = {
        let path = ProcessInfo.processInfo.environment["FLEET_RAIL_SELFTEST"] ?? ""
        return path.isEmpty ? nil : path
    }()
    static var requested: Bool { outputPath != nil }

    /// 碰边 0.5 秒 → 往下走一趟 → 往上走一趟 → 中间停 1 秒 → 离开 1 秒。
    /// 一趟默认 3 秒；要慢慢走好逐帧截图时用 `FLEET_RAIL_SELFTEST_LEG=<秒>` 调。
    private static let touch = 0.5, hold = 1.0, leave = 1.0
    private static let leg: Double = {
        let seconds = Double(ProcessInfo.processInfo.environment["FLEET_RAIL_SELFTEST_LEG"] ?? "") ?? 3
        return min(max(seconds, 1), 60)
    }()

    init(engine: RailEngine, host: NSView, output: URL) {
        self.engine = engine
        self.output = output
        self.host = host
        window = host.window
        let link = host.displayLink(target: self, selector: #selector(tick(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
        let observer = CFRunLoopObserverCreateWithHandler(
            nil, CFRunLoopActivity.afterWaiting.rawValue | CFRunLoopActivity.beforeWaiting.rawValue, true, 0
        ) { [weak self] _, activity in
            MainActor.assumeIsolated { self?.loop(activity) }
        }
        CFRunLoopAddObserver(CFRunLoopGetMain(), observer, .commonModes)
        self.observer = observer
    }

    func stop() {
        link?.invalidate()
        link = nil
        if let observer { CFRunLoopRemoveObserver(CFRunLoopGetMain(), observer, .commonModes) }
        observer = nil
        engine.fakeMouse = nil
    }

    private func loop(_ activity: CFRunLoopActivity) {
        let now = CACurrentMediaTime()
        if activity == .afterWaiting {
            wokeAt = now
        } else if sweeping, wokeAt > 0 {
            busy.append((now - wokeAt) * 1000)
        }
    }

    @objc private func tick(_ link: CADisplayLink) {
        let frame = engine.windowFrame
        guard !engine.rows.isEmpty, frame.width > 0 else { return }
        let now = CACurrentMediaTime()
        if began == 0 {
            began = now + 1.5                           // 数据到了再等一会儿，等窗口摆稳
            engine.setCurrent(engine.rows.first?.id)    // 顺带看一眼「客户端正开着谁」的小白点
        }
        let t = now - began
        guard t >= 0 else { return }
        let top = RailEngine.padV + 4
        let bottom = engine.contentHeight - RailEngine.padV - 4
        let mid = (top + bottom) / 2
        let down = Self.touch + Self.leg, up = down + Self.leg, held = up + Self.hold
        var inset: CGFloat = 40
        var y = mid
        var inSweep = false
        if t < Self.touch {
            inset = 1; y = top
        } else if t < down {
            y = top + (bottom - top) * CGFloat((t - Self.touch) / Self.leg); inSweep = true
        } else if t < up {
            y = bottom - (bottom - top) * CGFloat((t - down) / Self.leg); inSweep = true
        } else if t < held {
            y = mid
            if t > up + Self.hold * 0.7, hitOnPill == nil, let window = window ?? host?.window {
                let onPill = CGPoint(x: engine.side == .right ? frame.maxX - 40 : frame.minX + 40, y: frame.maxY - mid)
                let empty = CGPoint(x: engine.side == .right ? frame.minX + 6 : frame.maxX - 6, y: frame.maxY - 6)
                hitOnPill = NSWindow.windowNumber(at: onPill, belowWindowWithWindowNumber: 0) == window.windowNumber
                hitOffPill = NSWindow.windowNumber(at: empty, belowWindowWithWindowNumber: 0) != window.windowNumber
            }
        } else if t < held + Self.leave {
            inset = 900
        } else {
            finish()
            return
        }
        if inSweep, sweeping, lastTick > 0 { gaps.append((now - lastTick) * 1000) }
        sweeping = inSweep
        lastTick = now
        let x = engine.side == .right ? frame.maxX - inset : frame.minX + inset
        engine.fakeMouse = CGPoint(x: x, y: frame.maxY - y)
        engine.mouseMoved()
    }

    private func finish() {
        func stats(_ values: [Double]) -> [String: Any] {
            let v = values.sorted()
            guard !v.isEmpty else { return ["count": 0] }
            let pick: (Double) -> Double = { v[min(v.count - 1, Int(Double(v.count) * $0))] }
            let round1: (Double) -> Double = { ($0 * 10).rounded() / 10 }
            return ["count": v.count, "mean": round1(v.reduce(0, +) / Double(v.count)), "median": round1(pick(0.5)),
                    "p95": round1(pick(0.95)), "max": round1(v[v.count - 1])]
        }
        let median = gaps.sorted()[safe: gaps.count / 2] ?? 0
        let report: [String: Any] = [
            "rows": engine.rows.count,
            "main_busy_ms": stats(busy),
            "frame_gap_ms": stats(gaps),
            "late_frames": gaps.filter { $0 > median * 1.5 }.count,
            "click_on_pill_is_ours": hitOnPill as Any? ?? NSNull(),
            "click_on_empty_passes_through": hitOffPill as Any? ?? NSNull(),
        ]
        if let data = try? JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: output)
        }
        stop()
    }
}

private extension Array {
    subscript(safe index: Int) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}
