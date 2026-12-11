import Foundation

/// One secretary in another fleet, as `GET /api/peer-chat/peers` lists it.
public struct PeerChatPeer: Equatable, Sendable {
    /// A card on this Mac, or an upstream that paired with this Mac.
    public enum Kind: String, Sendable { case card, upstream }

    /// The four link states.
    public enum Presence: String, Sendable {
        case offline, busy, idle, online
    }

    public let id: String
    public let kind: Kind
    public let alias: String
    /// Upstreams only: the first 8 characters of the signing key fingerprint.
    public let fp8: String?
    public let secretaryName: String?
    /// `connected` or `disconnected`.
    public let connection: String
    /// `busy`, `waiting`, `idle`, `exited` or nil; always nil for upstreams.
    public let secretaryLive: String?
    public let lastConnectedAt: String?
    public let queued: Int
    public let blocked: String?
    public let revokedByPeer: Bool
    public let legacy: Bool

    public init(id: String, kind: Kind, alias: String, fp8: String? = nil, secretaryName: String? = nil,
                connection: String, secretaryLive: String? = nil, lastConnectedAt: String? = nil, queued: Int = 0,
                blocked: String? = nil, revokedByPeer: Bool = false, legacy: Bool = false) {
        self.id = id
        self.kind = kind
        self.alias = alias
        self.fp8 = fp8
        self.secretaryName = secretaryName
        self.connection = connection
        self.secretaryLive = secretaryLive
        self.lastConnectedAt = lastConnectedAt
        self.queued = queued
        self.blocked = blocked
        self.revokedByPeer = revokedByPeer
        self.legacy = legacy
    }

    /// Disconnected or `exited` is offline; `busy` and `waiting` are busy; `idle` is idle; connected without a live state is online.
    public var presence: Presence {
        guard connection == "connected" else { return .offline }
        if kind == .upstream { return .online }
        switch secretaryLive {
        case "exited": return .offline
        case "busy", "waiting": return .busy
        case "idle": return .idle
        default: return .online
        }
    }

    /// Ids are used as file names by the board, so only `[A-Za-z0-9._-]{1,64}` is accepted.
    public static func validID(_ id: String) -> Bool {
        (1...64).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            (byte >= 0x30 && byte <= 0x39) || (byte >= 0x41 && byte <= 0x5A) || (byte >= 0x61 && byte <= 0x7A)
                || byte == 0x2E || byte == 0x5F || byte == 0x2D
        }
    }

    /// The `peers` array of the board reply; rows without a valid id, kind or alias are dropped. Nil when the reply has no such array.
    public static func parse(_ data: Data) -> [PeerChatPeer]? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = object["peers"] as? [[String: Any]] else { return nil }
        return rows.compactMap { row in
            guard let id = row["id"] as? String, validID(id),
                  let kind = (row["kind"] as? String).flatMap(Kind.init(rawValue:)),
                  let alias = row["alias"] as? String else { return nil }
            return PeerChatPeer(id: id, kind: kind, alias: alias, fp8: row["fp8"] as? String,
                                secretaryName: row["secretary_name"] as? String,
                                connection: (row["connection"] as? String) ?? "disconnected",
                                secretaryLive: row["secretary_live"] as? String,
                                lastConnectedAt: row["last_connected_at"] as? String,
                                queued: (row["queued"] as? Int) ?? 0, blocked: row["blocked"] as? String,
                                revokedByPeer: (row["revoked_by_peer"] as? Bool) ?? false,
                                legacy: (row["legacy"] as? Bool) ?? false)
        }
    }
}
