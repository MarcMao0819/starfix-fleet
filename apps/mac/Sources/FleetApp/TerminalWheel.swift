import AppKit
import FleetCore

/// 把滚轮和触控板的位移换成行数。正数是往回滚区翻。
/// 修饰键不改变行数：松开手后仍是翻页，不会漏给终端变成方向键。
struct TerminalWheel {
    var carry: CGFloat = 0

    mutating func consume(_ event: NSEvent, cellHeight: CGFloat) -> Int {
        guard cellHeight > 0 else { return 0 }
        if event.phase.contains(.began) {
            carry = 0
        }
        let delta = event.scrollingDeltaY
        if delta == 0 {
            if gestureEnded(event) { carry = 0 }
            return 0
        }
        if !event.hasPreciseScrollingDeltas {
            carry = 0
            let rounded = Int(delta.rounded())
            return rounded != 0 ? rounded : (delta > 0 ? 1 : -1)
        }
        if (carry > 0 && delta < 0) || (carry < 0 && delta > 0) {
            carry = delta
        } else {
            carry += delta
        }
        let lines = Int((carry / cellHeight).rounded(.towardZero))
        if lines != 0 {
            carry -= CGFloat(lines) * cellHeight
        }
        if gestureEnded(event) { carry = 0 }
        return lines
    }

    private func gestureEnded(_ event: NSEvent) -> Bool {
        event.phase.contains(.cancelled)
            || event.momentumPhase.contains(.ended)
            || event.momentumPhase.contains(.cancelled)
            || (event.phase.contains(.ended) && event.momentumPhase.isEmpty)
    }
}

/// A burst owns its original pane. Only completed pages are sent, directly
/// from a wheel event; there is no timer that can replay leftover movement.
@MainActor
final class TerminalPageWheel: NSResponder {
    private var pane: TmuxWheelPane?
    private var lastEvent: TimeInterval?
    private var precise = false
    private var finishedDirectScroll = false
    private var momentumAvailable = false
    private var remainder: CGFloat = 0
    private var lastPage = -TimeInterval.infinity

    func target(for event: NSEvent, checkMouse: Bool, query: () -> TmuxWheelPane?) -> TmuxWheelPane? {
        let momentum = !event.momentumPhase.isEmpty
        let gap = lastEvent.map { event.timestamp - $0 } ?? .infinity
        // Discrete wheels have no end phase. Treat a 200 ms pause as a new burst.
        let starts = gap >= 0.2 || gap < 0 || event.phase.contains(.began)
            || precise != event.hasPreciseScrollingDeltas || (!momentum && finishedDirectScroll)
        lastEvent = event.timestamp
        precise = event.hasPreciseScrollingDeltas
        finishedDirectScroll = momentum || event.phase.contains(.ended) || event.phase.contains(.cancelled)
        if starts {
            remainder = 0
            momentumAvailable = !momentum
            pane = query()
        } else if checkMouse {
            // Returning an event to SwiftTerm requires a fresh positive mouse handshake.
            guard let old = pane, let fresh = query(), old.isSameTarget(as: fresh) else {
                pane = nil
                remainder = 0
                return nil
            }
            if old != fresh { remainder = 0 }
            pane = fresh
        }
        return pane
    }

    func scroll(_ event: NSEvent, rows: Int, cellHeight: CGFloat,
                clock: () -> TimeInterval, send: (Bool) -> Bool) {
        if event.phase.contains(.cancelled) || event.momentumPhase.contains(.cancelled)
            || event.momentumPhase.contains(.ended) {
            reset()
            return
        }
        if event.phase.contains(.ended) {
            remainder = 0
            return
        }
        let momentum = !event.momentumPhase.isEmpty
        guard !momentum || momentumAvailable else { return }
        let delta = event.scrollingDeltaY / (event.hasPreciseScrollingDeltas ? cellHeight : 1)
        guard delta.isFinite, delta != 0 else { return }
        if delta.sign != remainder.sign { remainder = 0 }
        remainder += delta
        // Half a pane in line units, with a two-line floor even on a tiny pane.
        let threshold = max(2, ceil(CGFloat(rows) / 2))
        guard abs(remainder) >= threshold else { return }
        guard clock() - lastPage >= 0.1 else {
            remainder = 0
            return
        }
        // Preserve sub-page travel only. A large event cannot queue a second key.
        remainder = remainder.truncatingRemainder(dividingBy: threshold)
        if momentum { momentumAvailable = false }
        if !send(delta > 0) {
            pane = nil
            remainder = 0
        }
        lastPage = clock()
    }

    func reset() {
        pane = nil
        lastEvent = nil
        remainder = 0
        momentumAvailable = false
    }

    // The tracking area owns no responder behavior and never forwards a mouse event.
    override func mouseExited(with event: NSEvent) { reset() }
}
