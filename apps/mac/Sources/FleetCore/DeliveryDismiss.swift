import Foundation

/// A historical delivery is identified by both fields, independently of the current chat.
public struct DeliveryDismiss: Sendable {
    public let id: String
    public let key: String

    // The WebKit bridge has a stable id/key message; the board wire names live here.
    private static let targetMemberField = "key"
    public var boardBody: [String: String] { ["id": id, Self.targetMemberField: key] }

    public init?(body: Any?) {
        guard let body = body as? [String: String], body.count == 2,
              let id = body["id"], !id.isEmpty, let key = body["key"], !key.isEmpty else { return nil }
        self.id = id
        self.key = key
    }

    private struct Receipt: Decodable {
        let id: String
        let status: String
        let text: String
    }

    public func record(_ response: BoardManagementReply, in env: FleetEnv) throws -> Bool {
        guard response.status == 200, let receipt = try? JSONDecoder().decode(Receipt.self, from: response.json),
              receipt.id == id, receipt.status == "recalled", !receipt.text.isEmpty else { return false }
        let name = FleetTable.read(env).members.first { $0.key == key }?.name ?? key
        try OwnerChat.append(from: "负责人", to: name, text: "（已撤回，没发出去）" + receipt.text,
                             file: env.ownerChat, deliveryId: id, recipientKey: key)
        return true
    }
}
