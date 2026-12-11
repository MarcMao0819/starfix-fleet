import Darwin
import Foundation

public enum OwnerChat {
    public enum RoomDeliveryState: String, Encodable, Sendable {
        case delivered, queued, unconfirmed, failed, recalled
    }

    private struct Record: Encodable {
        let ts: String
        let from: String
        let to: String
        let text: String
        let deliveryId: String?
        let recipientKey: String?
        let room: Bool?
        let deliveryState: RoomDeliveryState?
    }

    public static func append(from: String, to: String, text: String, at: Date = Date(), file: URL,
                              deliveryId: String? = nil, recipientKey: String? = nil) throws {
        try append(Record(ts: AskInbox.formatLocalTimestamp(at), from: from, to: to, text: text,
                          deliveryId: deliveryId, recipientKey: recipientKey, room: nil, deliveryState: nil), to: file)
    }

    public static func appendRoom(to name: String, text: String, at: Date = Date(), file: URL,
                                  deliveryId: String, recipientKey: String, state: RoomDeliveryState) throws {
        try append(Record(ts: AskInbox.formatLocalTimestamp(at), from: "负责人", to: name, text: text,
                          deliveryId: deliveryId, recipientKey: recipientKey, room: true, deliveryState: state), to: file)
    }

    private static func append(_ record: Record, to file: URL) throws {
        let fm = FileManager.default
        let parent = file.deletingLastPathComponent()
        try fm.createDirectory(at: parent, withIntermediateDirectories: true)

        let encoded = try JSONEncoder().encode(record)
        var lineData = encoded
        lineData.append(0x0A)

        let fd = Darwin.open(file.path, O_WRONLY | O_CREAT | O_APPEND, 0o666)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        try handle.write(contentsOf: lineData)
        try handle.close()
    }
}
