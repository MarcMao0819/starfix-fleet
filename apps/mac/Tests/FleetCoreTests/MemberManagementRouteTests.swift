import Foundation
import Testing
@testable import FleetCore

struct MemberManagementRouteTests {
    @Test func managementReadRoutes() throws {
        for route in ["member-options", "member-close-preview?member=sample", "member-operation?request_id=sample"] {
            let url = try #require(URL(string: "http://127.0.0.1:8100/api/" + route))
            #expect(BoardManagement.allowed("GET", url: url))
            #expect(!BoardManagement.allowed("POST", url: url))
        }
    }

    /// The peer chat panel reads its list and history through the owner forward; only these two reads are added.
    @Test func peerChatAddsExactlyTwoReads() throws {
        let base = "http://127.0.0.1:8100/api/"
        for route in ["peer-chat/peers", "peer-chat/log?peer=desk&since=0&limit=50"] {
            let url = try #require(URL(string: base + route))
            #expect(BoardManagement.allowed("GET", url: url))
            for method in ["POST", "PUT", "DELETE", "PATCH"] { #expect(!BoardManagement.allowed(method, url: url)) }
        }
        for route in ["peer-chat", "peer-chat/", "peer-chat/say", "peer-chat/peers/x", "peer-chat/log/../peers", "peer-chat/Peers",
                      "peer-chat/peers#x", "peer-chat%2Fpeers"] {
            let url = try #require(URL(string: base + route))
            #expect(!BoardManagement.allowed("GET", url: url), "\(route)")
        }
        let reads = ["board", "reseat-status", "member-options", "member-close-preview", "member-operation", "peer-chat/peers", "peer-chat/log"]
        let probes = reads + ["case-propose", "reseat", "member-create", "member-close", "delivery-dismiss", "say", "transcript", "peer-say"]
        let allowed = try probes.filter { BoardManagement.allowed("GET", url: try #require(URL(string: base + $0))) }
        #expect(allowed == reads, "the GET list is the five existing reads plus the two peer chat reads")
    }
}
