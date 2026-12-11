import AppKit
import SwiftUI

@MainActor
final class PermissionsWindow: NSObject, ObservableObject, NSWindowDelegate {
    @Published private(set) var states: [FleetPermission: PermissionState] = [:]
    @Published private(set) var rows: [FleetPermission] = []
    @Published private(set) var busy = false
    private let defaults: UserDefaults
    private let reviewedKey = "permissionGuide.reviewed"
    private let skippedKey = "permissionGuide.skipped"
    private let checkedKey = "permissionGuide.networkDecisionObserved"
    private var skipped: Set<FleetPermission> {
        get { Set((defaults.stringArray(forKey: skippedKey) ?? []).compactMap(FleetPermission.init(rawValue:))) }
        set { defaults.set(newValue.map(\.rawValue).sorted(), forKey: skippedKey) }
    }
    private(set) var window: NSWindow?
    private var automatic = false
    private var firstRun = false
    private var checkedNetwork = false
    private var revision = 0
    private var networkCheck: Task<PermissionState, Never>?
    private var started = false
    var defersAutomaticUpdate: Bool {
        isVisible && (busy || (automatic && rows.contains(.network) && states[.network] == .unknown))
    }
    private var isVisible: Bool { window?.isVisible == true }

    init(defaults: UserDefaults) { self.defaults = defaults }

    func start(firstRun: Bool) {
        started = true
        self.firstRun = firstRun && !defaults.bool(forKey: reviewedKey)
        automatic = true
        refresh()
    }

    func show() {
        automatic = false
        rows = FleetPermission.allCases
        present(userInitiated: true)
        refresh()
    }

    func becameActive() {
        if isVisible && !busy { refresh() }
    }

    // Also learn from the updater's normal, on-link request on existing installations.
    func observedLocalUpdate() {
        guard started, !busy else { return }
        Task {
            let state = await networkState()
            record(state, for: .network)
            considerOpening()
        }
    }

    private func networkState() async -> PermissionState {
        if let networkCheck { return await networkCheck.value }
        let check = Task { await LocalPermission.check() }
        networkCheck = check
        let state = await check.value
        networkCheck = nil
        return state
    }

    func refresh() {
        guard !busy else { return }
        revision += 1
        let current = revision
        Task {
            let terminal = await TerminalPermission.check(prompt: false)
            guard current == revision else { return }
            record(terminal, for: .terminal)
            if #available(macOS 15, *) {
                if checkedNetwork || defaults.bool(forKey: checkedKey) {
                    let network = await networkState()
                    guard current == revision else { return }
                    record(network, for: .network)
                } else if states[.network] == nil {
                    record(.unknown, for: .network)
                }
            } else {
                record(.unnecessary, for: .network)
            }
            considerOpening()
        }
    }

    private func record(_ state: PermissionState, for item: FleetPermission) {
        states[item] = state
        if state.resolved { skipped.remove(item) }
        if item == .network && (state == .allowed || state == .denied) {
            defaults.set(true, forKey: checkedKey)
        }
    }

    private func considerOpening() {
        guard automatic, !busy, states.count == FleetPermission.allCases.count else { return }
        if !defaults.bool(forKey: reviewedKey) { defaults.set(true, forKey: reviewedKey) }
        let missing = PermissionGuide.missing(states, skipped: skipped, firstRun: firstRun)
        if isVisible {
            for item in missing where !rows.contains(item) { rows.append(item) }
        } else if !missing.isEmpty {
            rows = firstRun ? FleetPermission.allCases : missing
            present(userInitiated: false)
        }
    }

    func requestAll() {
        guard !busy else { return }
        busy = true
        revision += 1
        let current = revision
        let items = rows
        Task {
            for item in items {
                guard current == revision, isVisible else { break }
                guard states[item]?.canRequest == true else { continue }
                switch item {
                case .terminal: record(await TerminalPermission.check(prompt: true), for: item)
                case .network:
                    checkedNetwork = true
                    record(await networkState(), for: item)
                }
            }
            busy = false
            if isVisible { refresh() }
        }
    }

    func settings(_ item: FleetPermission) {
        if item == .network { checkedNetwork = true }
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?" + item.settingsPane) {
            NSWorkspace.shared.open(url)
        }
    }

    func close() { window?.performClose(nil) }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        for item in rows where states[item]?.resolved != true && states[item] != .deferred {
            skipped.insert(item)
        }
        return true
    }

    func windowWillClose(_ notification: Notification) {
        revision += 1
        automatic = true
        checkedNetwork = false
    }

    func refreshLanguage() {
        window?.title = FormCopy.text("权限")
        objectWillChange.send()
    }

    func present(userInitiated: Bool) {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 510, height: 330),
                             styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
            w.title = FormCopy.text("权限")
            w.contentMinSize = NSSize(width: 350, height: 330)
            w.contentView = NSHostingView(rootView: PermissionPage(model: self))
            w.isReleasedWhenClosed = false
            w.delegate = self
            w.center()
            window = w
        }
        if userInitiated { window?.makeKeyAndOrderFront(nil) }
        else { window?.orderFront(nil) }
    }
}

private struct PermissionPage: View {
    @ObservedObject var model: PermissionsWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(FormCopy.text("Starfix 权限")).font(.title2.bold())
            Text(FormCopy.text("可以一起申请，也可以等用到时再决定。"))
                .foregroundStyle(.secondary)
            ScrollView {
                VStack(spacing: 0) {
                    ForEach(model.rows) { item in
                        let state = model.states[item]
                        VStack(alignment: .leading, spacing: 5) {
                            HStack {
                                Text(FormCopy.text(item.title)).fontWeight(.semibold)
                                Spacer()
                                Text(state.map { FormCopy.text($0.text) } ?? FormCopy.text("正在核实")).foregroundStyle(state == .allowed ? Color.green : .secondary)
                            }
                            Text(FormCopy.text(item.purpose)).foregroundStyle(.secondary)
                            if state == .denied || (state == .unknown && item == .network) {
                                Button(FormCopy.text("打开系统设置")) { model.settings(item) }.controlSize(.small)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                        if item != model.rows.last { Divider() }
                    }
                }
                .background(.background, in: RoundedRectangle(cornerRadius: 9))
            }
            HStack {
                Spacer()
                Button(model.rows.allSatisfy { model.states[$0]?.resolved == true } ? FormCopy.text("完成") : FormCopy.text("跳过"), action: model.close)
                Button(model.busy ? FormCopy.text("正在申请…") : FormCopy.text("全部申请"), action: model.requestAll)
                    .keyboardShortcut(.defaultAction)
                    .disabled(model.busy || !model.rows.contains { model.states[$0]?.canRequest == true })
            }
        }
        .padding(20)
    }
}
