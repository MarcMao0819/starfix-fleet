import AppKit
import Combine
import FleetCore
import OSLog

@MainActor
final class MemoryPressureMonitor {
    private var policy = MemoryPressurePolicy()
    private var source: DispatchSourceMemoryPressure?
    private var sampler: DispatchSourceTimer?
    private var processLevel: MemoryLevel = .normal
    private var kernelLevel: MemoryLevel = .normal
    private let logger = Logger(subsystem: "org.multi-agent-commander.fleet", category: "MemoryPressure")
    private var lastDecision: String?
    private var roster: AnyCancellable?
    private let language: () -> String
    private let preferences: UserDefaults
    private let onNotice: ((String) -> Void)?
    private var alert: NSAlert?

    init(preferences: UserDefaults = DisplayEnvironment.preferences.defaults,
         onNotice: ((String) -> Void)? = nil, language: @escaping () -> String) {
        self.preferences = preferences
        self.onNotice = onNotice
        self.language = language
    }

    func start() {
        guard source == nil else { return }
        let events = DispatchSource.makeMemoryPressureSource(eventMask: [.normal, .warning, .critical], queue: .main)
        source = events
        events.setEventHandler { [weak self] in
            guard let self, let event = self.source?.data else { return }
            self.receive(event, at: ProcessInfo.processInfo.systemUptime)
        }
        events.resume()

        // Process-directed notifications can stay quiet under system-wide pressure.
        let timer = DispatchSource.makeTimerSource(queue: .main)
        sampler = timer
        timer.schedule(deadline: .now(), repeating: .seconds(3), leeway: .milliseconds(500))
        timer.setEventHandler { [weak self] in
            guard let self, let level = Self.readKernelLevel() else { return }
            self.sample(level, at: ProcessInfo.processInfo.systemUptime)
        }
        timer.resume()
    }

    private static func readKernelLevel() -> MemoryLevel? {
        var raw: Int32 = 0
        var size = MemoryLayout.size(ofValue: raw)
        guard sysctlbyname("kern.memorystatus_vm_pressure_level", &raw, &size, nil, 0) == 0 else { return nil }
        switch raw {
        case 1: return .normal
        case 2: return .warning
        case 4: return .critical
        default: return nil
        }
    }

    func sample(_ level: MemoryLevel, at uptime: TimeInterval) {
        let changed = level != kernelLevel
        kernelLevel = level
        evaluate(at: uptime, origin: "kernel", logEvent: changed)
    }

    func receive(_ event: DispatchSource.MemoryPressureEvent, at uptime: TimeInterval) {
        if event.contains(.critical) { processLevel = .critical }
        else if event.contains(.warning) { processLevel = .warning }
        else if event.contains(.normal) { processLevel = .normal }
        else { return }
        logger.notice("dispatch mask=\(event.rawValue) uptime=\(uptime)")
        evaluate(at: uptime, origin: "dispatch", logEvent: true)
    }

    private func evaluate(at uptime: TimeInterval, origin: String, logEvent: Bool) {
        let level: MemoryLevel
        if processLevel == .critical || kernelLevel == .critical { level = .critical }
        else if processLevel == .warning || kernelLevel == .warning { level = .warning }
        else { level = .normal }

        let decision: String
        switch policy.decision(level, at: uptime, enabled: MemoryAdvice.enabled(in: preferences), language: language()) {
        case .normal: decision = "normal"
        case .disabled: decision = "disabled"
        case .cooldown: decision = "cooldown"
        case .ongoing: decision = "ongoing"
        case let .present(text):
            decision = "present"
            if let onNotice { onNotice(text) } else { present(text) }
        }
        if logEvent || lastDecision != decision {
            logger.notice("source=\(origin, privacy: .public) kernel=\(String(describing: self.kernelLevel), privacy: .public) process=\(String(describing: self.processLevel), privacy: .public) decision=\(decision, privacy: .public) uptime=\(uptime)")
        }
        lastDecision = decision
    }

    func bind(_ feed: FleetFeed?) {
        roster?.cancel()
        policy.update([], at: Date().timeIntervalSince1970)
        roster = feed?.$state.sink { [weak self] state in
            self?.policy.update(state.memoryMembers, unconfirmed: state.unconfirmedMemoryMembers,
                                at: Date().timeIntervalSince1970)
        }
    }

    func stop() {
        source?.cancel()
        source = nil
        sampler?.cancel()
        sampler = nil
        processLevel = .normal
        kernelLevel = .normal
        lastDecision = nil
        bind(nil)
        alert?.window.orderOut(nil)
        alert = nil
    }

    private func present(_ text: String) {
        let box = alert ?? NSAlert()
        if alert == nil {
            box.alertStyle = .warning
            let close = box.addButton(withTitle: "")
            close.target = self
            close.action = #selector(dismiss)
            alert = box
        }
        box.messageText = text
        box.buttons.first?.title = language() == "en" ? "OK" : "知道了"
        box.layout()
        box.window.level = .floating
        box.window.center()
        box.window.orderFrontRegardless()
    }

    @objc private func dismiss() {
        alert?.window.orderOut(nil)
        alert = nil
    }
}
