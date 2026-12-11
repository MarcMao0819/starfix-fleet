import AppKit
import Carbon
import Network

enum FleetPermission: String, CaseIterable, Identifiable {
    case terminal, network
    var id: Self { self }
    var title: String { self == .terminal ? "控制 iTerm2" : "访问本地网络" }
    var purpose: String {
        self == .terminal ? "把你写的话送到对应的终端会话。" : "在局域网里检查更新、连接其他电脑的看板。"
    }
    var settingsPane: String { self == .terminal ? "Privacy_Automation" : "Privacy_LocalNetwork" }
}

enum PermissionState: Equatable, Sendable {
    case allowed, denied, unasked, unknown, offline, notInstalled, deferred, unnecessary

    var text: String {
        switch self {
        case .allowed: "已允许"
        case .denied, .unasked: "未允许"
        case .unknown: "待核实"
        case .offline: "连上局域网后再核实"
        case .notInstalled: "没装，用不到"
        case .deferred: "下次用到时再问"
        case .unnecessary: "用不到"
        }
    }
    var canRequest: Bool { self == .unasked || self == .unknown || self == .offline }
    var resolved: Bool { self == .allowed || self == .unnecessary || self == .notInstalled }

    static func automation(_ status: OSStatus) -> Self {
        switch status {
        case noErr: .allowed
        case OSStatus(errAEEventNotPermitted): .denied
        case OSStatus(errAEEventWouldRequireUserConsent): .unasked
        case OSStatus(procNotFound): .deferred
        default: .unknown
        }
    }
}

enum PermissionGuide {
    static func missing(_ states: [FleetPermission: PermissionState], skipped: Set<FleetPermission>,
                        firstRun: Bool) -> [FleetPermission] {
        FleetPermission.allCases.filter { item in
            guard let state = states[item], !skipped.contains(item) else { return false }
            switch state {
            case .denied, .unasked: return true
            case .unknown: return firstRun
            default: return false
            }
        }
    }
}

enum TerminalPermission {
    @MainActor static func check(prompt: Bool) async -> PermissionState {
        let id = ITermBackground.bundleID
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: id).first else {
            return NSWorkspace.shared.urlForApplication(withBundleIdentifier: id) == nil ? .notInstalled : .deferred
        }
        let pid = app.processIdentifier
        return await Task.detached {
            let target = NSAppleEventDescriptor(processIdentifier: pid)
            return PermissionState.automation(AEDeterminePermissionToAutomateTarget(
                target.aeDesc, typeWildCard, typeWildCard, prompt))
        }.value
    }
}

enum LocalPermission {
    // Only use an attached broadcast network. Connecting UDP without sending data
    // evaluates local-network privacy without contacting a peer (Apple TN3179).
    struct Link {
        let address: UInt32
        let mask: UInt32
        func contains(_ other: UInt32) -> Bool {
            other != address && other & mask == address & mask
        }
    }

    private static func addresses() -> (links: [Link], ipv6: [String]) {
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0, let first else { return ([], []) }
        defer { freeifaddrs(first) }
        var links: [Link] = []
        var ipv6: [String] = []
        for entry in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let interface = entry.pointee
            let required = UInt32(IFF_UP | IFF_RUNNING | IFF_BROADCAST)
            guard interface.ifa_flags & required == required, let sa = interface.ifa_addr else { continue }
            if sa.pointee.sa_family == AF_INET, let mask = interface.ifa_netmask {
                let ip = UnsafeRawPointer(sa).load(as: sockaddr_in.self).sin_addr.s_addr.bigEndian
                let bits = UnsafeRawPointer(mask).load(as: sockaddr_in.self).sin_addr.s_addr.bigEndian
                if bits != 0 { links.append(Link(address: ip, mask: bits)) }
            } else if sa.pointee.sa_family == AF_INET6 {
                let addr = UnsafeRawPointer(sa).load(as: sockaddr_in6.self).sin6_addr
                if IPv6Address(addr.dataBytes)?.isLinkLocal == true {
                    let peer = addr.dataBytes == IPv6Address("fe80::1")?.rawValue ? "fe80::2%" : "fe80::1%"
                    ipv6.append(peer + String(cString: interface.ifa_name))
                }
            }
        }
        return (links, ipv6)
    }

    static func isLocalUpdate(_ url: URL) -> Bool {
        guard let host = url.host, let ip = IPv4Address(host) else { return false }
        let address = ip.rawValue.reduce(UInt32(0)) { ($0 << 8) | UInt32($1) }
        let links = addresses().links
        return !links.contains { $0.address == address } && links.contains { $0.contains(address) }
    }

    private static func peer() -> NWEndpoint.Host? {
        let interfaces = addresses()
        for link in interfaces.links {
            // Pick a different usable host in this same subnet, including /31 links.
            let network = link.address & link.mask
            let hostMask = ~link.mask
            guard hostMask != 0 else { continue }
            var host = hostMask == 1 ? link.address ^ 1 : network + 1
            if host == link.address { host += 1 }
            var bytes = host.bigEndian
            return withUnsafeBytes(of: &bytes) { IPv4Address(Data($0)).map(NWEndpoint.Host.ipv4) }
        }
        return interfaces.ipv6.first.map { NWEndpoint.Host($0) }
    }

    @MainActor static func check() async -> PermissionState {
        guard #available(macOS 15, *) else { return .unnecessary }
        guard let peer = peer() else { return .offline }
        let connection = NWConnection(host: peer, port: 9, using: .udp)
        return await withCheckedContinuation { continuation in
            // All completions, including timeout, run on the main actor exactly once.
            var pending: CheckedContinuation<PermissionState, Never>? = continuation
            var lastState = PermissionState.unknown
            let finish: @MainActor @Sendable (PermissionState) -> Void = { state in
                guard let result = pending else { return }
                pending = nil
                connection.stateUpdateHandler = nil
                connection.cancel()
                result.resume(returning: state)
            }
            connection.stateUpdateHandler = { state in
                MainActor.assumeIsolated {
                    switch state {
                    case .ready: finish(.allowed)
                    case .waiting:
                        // The alert can still be on screen. Keep the connection alive so
                        // a grant can move it to ready without a second request.
                        lastState = connection.currentPath?.unsatisfiedReason == .localNetworkDenied ? .denied : .unknown
                    case .failed: finish(.unknown)
                    default: break
                    }
                }
            }
            connection.start(queue: .main)
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) { finish(lastState) }
        }
    }
}

private extension in6_addr {
    var dataBytes: Data { withUnsafeBytes(of: self) { Data($0) } }
}
