import Foundation
import FleetCore

/// 管理底部输入框叠层的刷新与退出检查。
/// 只有在“本视图上滚使目标窗格进入复制模式且识别出输入框”时才启动低频轮询（默认 0.55 秒，<= 2 次/秒）。
/// 退出复制模式、认不出输入框、离窗或关闭终端时立刻停表并撤掉叠层。
@MainActor
final class PinnedComposerController {
    /// 默认每 0.55 秒刷新一次（约 1.8 次/秒，严格 <= 2 次/秒；每次仅起 1 个短命 tmux 进程）。
    static let defaultPollInterval: TimeInterval = 0.55

    typealias LivePaneFetcher = @Sendable () -> TmuxLivePaneSnapshot?

    private weak var terminal: TmuxTerminalView?
    private let pollInterval: TimeInterval
    private let queue: DispatchQueue
    private let fetch: LivePaneFetcher

    private var timer: MainLoopTimer?
    private var active = false
    private var inFlight = false
    private var needsAnotherFetch = false
    private var stopped = false
    private var generation: UInt64 = 0

    var isPolling: Bool { timer != nil }
    var isFetchInFlight: Bool { inFlight }

    init(
        terminal: TmuxTerminalView,
        label: String = "starfix.pinned-composer",
        pollInterval: TimeInterval = PinnedComposerController.defaultPollInterval,
        fetch: @escaping LivePaneFetcher
    ) {
        self.terminal = terminal
        self.pollInterval = pollInterval
        self.queue = DispatchQueue(label: label)
        self.fetch = fetch
    }

    func handleScrollOutcome(_ outcome: TmuxScrollOutcome) {
        guard !stopped else { return }
        switch outcome {
        case .alternateIgnored:
            return
        case .failed:
            if active || (terminal?.pinnedComposerOverlay.isPinnedVisible == true) {
                triggerFetch()
            }
        case .scrolledUp:
            let alreadyShowing = active && (terminal?.pinnedComposerOverlay.isPinnedVisible == true) && timer != nil
            active = true
            if !alreadyShowing {
                triggerFetch()
            }
        case .scrolledDown:
            if active || (terminal?.pinnedComposerOverlay.isPinnedVisible == true) {
                triggerFetch()
            }
        }
    }

    func handleDetachedFromWindow() {
        deactivate()
    }

    func handleCopyModeExited() {
        deactivate()
    }

    func stop() {
        stopped = true
        deactivate()
    }

    private func deactivate() {
        generation &+= 1
        active = false
        needsAnotherFetch = false
        timer?.cancel()
        timer = nil
        terminal?.hidePinnedComposer()
    }

    private func triggerFetch() {
        guard !stopped, let terminal, terminal.window != nil, !terminal.isHiddenOrHasHiddenAncestor else {
            deactivate()
            return
        }
        if inFlight {
            needsAnotherFetch = true
            return
        }
        inFlight = true
        let gen = generation
        let fetcher = fetch
        queue.async { [weak self] in
            let snapshot = fetcher()
            Task { @MainActor [weak self] in
                self?.finishFetch(snapshot, generation: gen)
            }
        }
    }

    private func finishFetch(_ snapshot: TmuxLivePaneSnapshot?, generation gen: UInt64) {
        inFlight = false
        guard !stopped else {
            needsAnotherFetch = false
            return
        }
        guard gen == self.generation else {
            if active && needsAnotherFetch {
                needsAnotherFetch = false
                triggerFetch()
            } else {
                needsAnotherFetch = false
            }
            return
        }
        guard let terminal, terminal.window != nil, !terminal.isHiddenOrHasHiddenAncestor else {
            deactivate()
            return
        }
        guard let snap = snapshot, let region = PinnedComposerDetector.detect(livePane: snap) else {
            deactivate()
            return
        }
        terminal.showPinnedComposer(region, bottomStatusRows: snap.bottomStatusRows)
        ensureTimer()

        if needsAnotherFetch && active {
            needsAnotherFetch = false
            triggerFetch()
        }
    }

    private func ensureTimer() {
        guard timer == nil, active, !stopped else { return }
        let gen = generation
        timer = MainLoopTimer(interval: pollInterval) { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.generation == gen else { return }
                self.triggerFetch()
            }
        }
    }
}

/// 销毁时自动在主线程停掉计时器，避免 `@MainActor` 释放时触碰非隔离 `deinit`。
private final class MainLoopTimer: @unchecked Sendable {
    private let lock = NSLock()
    private var timer: Timer?

    init(interval: TimeInterval, handler: @escaping @Sendable () -> Void) {
        let timer = Timer(timeInterval: interval, repeats: true) { _ in
            handler()
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    func cancel() {
        lock.lock()
        let current = timer
        timer = nil
        lock.unlock()
        guard let current else { return }
        if Thread.isMainThread {
            current.invalidate()
        } else {
            DispatchQueue.main.async { current.invalidate() }
        }
    }

    deinit { cancel() }
}
