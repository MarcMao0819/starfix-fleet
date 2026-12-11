import Foundation
import Testing
@testable import FleetCore

/// `GET /api/peer-chat/peers` rows and the four link states.
@Suite struct PeerChatPeersTests {
    static let reply = """
    {"at": "1999-01-02T10:00:00Z", "peers": [
      {"id": "card-desk", "kind": "card", "alias": "旁边那台", "fp8": null,
       "secretary_name": "书记甲", "connection": "connected", "secretary_live": "waiting",
       "last_connected_at": "1999-01-02T09:59:58Z", "queued": 2, "blocked": "host_key_unknown",
       "revoked_by_peer": false, "legacy": true},
      {"id": "up-0011223344556677", "kind": "upstream", "alias": "楼上那台", "fp8": "Ab12Cd34",
       "secretary_name": null, "connection": "disconnected", "secretary_live": null,
       "last_connected_at": null, "queued": 0, "blocked": null, "revoked_by_peer": true, "legacy": false},
      {"id": "../escape", "kind": "card", "alias": "坏 id", "connection": "connected"},
      {"id": "", "kind": "card", "alias": "空 id", "connection": "connected"},
      {"id": "a b", "kind": "card", "alias": "带空格", "connection": "connected"},
      {"id": "\(String(repeating: "x", count: 65))", "kind": "card", "alias": "太长", "connection": "connected"},
      {"id": "fine", "kind": "mirror", "alias": "不认识的种类", "connection": "connected"},
      {"id": "noalias", "kind": "card", "connection": "connected"}
    ]}
    """

    @Test func everyFieldIsReadAsTheContractNamesIt() throws {
        let peers = try #require(PeerChatPeer.parse(Data(Self.reply.utf8)))
        #expect(peers.map(\.id) == ["card-desk", "up-0011223344556677"], "bad ids, kinds and rows without alias are dropped")
        let card = peers[0], upstream = peers[1]
        #expect(card == PeerChatPeer(id: "card-desk", kind: .card, alias: "旁边那台", fp8: nil,
                                     secretaryName: "书记甲", connection: "connected", secretaryLive: "waiting",
                                     lastConnectedAt: "1999-01-02T09:59:58Z", queued: 2, blocked: "host_key_unknown",
                                     revokedByPeer: false, legacy: true))
        #expect(upstream == PeerChatPeer(id: "up-0011223344556677", kind: .upstream, alias: "楼上那台", fp8: "Ab12Cd34",
                                         secretaryName: nil, connection: "disconnected", secretaryLive: nil,
                                         lastConnectedAt: nil, queued: 0, blocked: nil, revokedByPeer: true, legacy: false))
        #expect(PeerChatPeer.parse(Data(#"{"error": "forbidden"}"#.utf8)) == nil)
        #expect(PeerChatPeer.parse(Data("not json".utf8)) == nil)
        #expect(PeerChatPeer.parse(Data(#"{"peers": []}"#.utf8)) == [])
    }

    @Test func idsAreLimitedToFileNameCharacters() {
        for good in ["a", "up-0011223344556677", "A.b_c-9", String(repeating: "z", count: 64)] { #expect(PeerChatPeer.validID(good), "\(good)") }
        for bad in ["", "../x", "a/b", "a b", "名字", String(repeating: "z", count: 65)] { #expect(!PeerChatPeer.validID(bad), "\(bad)") }
    }

    @Test func fourStatesFollowConnectionThenTheSecretary() {
        func presence(_ connection: String, _ live: String?, kind: PeerChatPeer.Kind = .card) -> PeerChatPeer.Presence {
            PeerChatPeer(id: "p", kind: kind, alias: "a", connection: connection, secretaryLive: live).presence
        }
        #expect(presence("disconnected", "busy") == .offline, "disconnected is offline whatever the secretary did last")
        #expect(presence("disconnected", nil) == .offline)
        #expect(presence("connected", "exited") == .offline)
        #expect(presence("connected", "busy") == .busy && presence("connected", "waiting") == .busy)
        #expect(presence("connected", "idle") == .idle)
        #expect(presence("connected", nil) == .online)
        #expect(presence("connected", nil, kind: .upstream) == .online && presence("disconnected", nil, kind: .upstream) == .offline,
                "upstreams only have online and offline")
    }
}
