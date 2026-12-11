import Foundation
import FleetCore

/// One owner message from the peer chat panel, as the page sent it (`postNative({type:'peerSay', id, peer, text})`).
struct PeerSayRequest: Equatable, Sendable {
    static let maxBytes = 4000

    let id: String
    let peer: String
    let text: String

    /// Nil when a field is missing or malformed; such a request never starts a process.
    init?(_ body: [String: Any]) {
        guard let id = body["id"] as? String, id.range(of: #"^[0-9a-f]{32}$"#, options: .regularExpression) != nil,
              let peer = body["peer"] as? String, peer.range(of: #"^[A-Za-z0-9._-]{1,64}$"#, options: .regularExpression) != nil,
              let text = body["text"] as? String, !text.isEmpty, text.utf8.count <= Self.maxBytes else { return nil }
        self.id = id
        self.peer = peer
        self.text = text
    }
}

/// The answer the page matches to its message by `id`: the first word of the helper's last line and its exit status.
struct PeerSayReply: Equatable, Sendable {
    let id: String
    let code: String
    let exit: Int

    static func invalid(_ id: String) -> PeerSayReply { PeerSayReply(id: id, code: "INVALID", exit: 1) }
    /// No answer in time. The message may already be queued, so the page must not put the text back.
    static func timedOut(_ id: String) -> PeerSayReply { PeerSayReply(id: id, code: "TIMEOUT", exit: 4) }

    /// `Fleet.receivePeerSay({id, code, exit})`; the strings are passed as JSON string literals.
    @MainActor var script: String {
        "window.Fleet && window.Fleet.receivePeerSay({id: \(WebBridge.jsStringLiteral(id)), code: \(WebBridge.jsStringLiteral(code)), exit: \(exit)});"
    }
}

/// Owner messages go through the same `fleet-peer.py say` the secretary uses, marked `--from owner`.
enum PeerChatBridge {
    static let timeout: TimeInterval = 60

    /// Checks the page's fields on the main thread, then waits for the helper off it.
    @MainActor
    static func handle(_ body: [String: Any], env: FleetEnv, python: URL = URL(fileURLWithPath: "/usr/bin/python3"),
                       timeout: TimeInterval = PeerChatBridge.timeout, reply: @escaping @MainActor (PeerSayReply) -> Void) {
        guard let request = PeerSayRequest(body) else {
            reply(.invalid((body["id"] as? String) ?? ""))
            return
        }
        Task { @MainActor in
            reply(await say(request, env: env, python: python, timeout: timeout))
        }
    }

    static func say(_ request: PeerSayRequest, env: FleetEnv, python: URL = URL(fileURLWithPath: "/usr/bin/python3"),
                    timeout: TimeInterval = PeerChatBridge.timeout) async -> PeerSayReply {
        let script = env.scriptsDir.appendingPathComponent("fleet-peer.py")
        let arguments = ["say", request.peer, "-", "--from", "owner", "--request-id", request.id]
        let (output, status) = await PeerCommand.exchange(script: script, arguments: arguments, input: request.text,
                                                          fleetHome: env.fleetHome, python: python, timeout: timeout)
        switch output {
        case .timedOut: return .timedOut(request.id)
        case .notInstalled: return PeerSayReply(id: request.id, code: PeerCommandResult.notInstalled.code, exit: 1)
        case .finished(let data):
            let code = PeerCommandResult.parse(String(decoding: data, as: UTF8.self)).code
            return PeerSayReply(id: request.id, code: code, exit: Int(status ?? 1))
        }
    }
}
