import Darwin
import Foundation

/// Only the non-secret identity survives discovery.
struct BoardInstance: Decodable, Equatable, Sendable {
    let port: Int
    let instance: String
    let pid: Int32

    static func read(_ file: URL, diagnose: (String) -> Void) -> Data? {
        let fd = open(file.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY | O_CLOEXEC)
        guard fd >= 0 else {
            if errno != ENOENT { diagnose("凭据文件不合格") }
            return nil
        }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_uid == geteuid(), info.st_nlink == 1,
              (info.st_mode & 0o7777) & ~mode_t(0o600) == 0,
              info.st_size <= 16 * 1024 else {
            diagnose("凭据文件不合格")
            return nil
        }
        guard let bytes = try? handle.read(upToCount: 16 * 1024 + 1), bytes.count <= 16 * 1024 else { return nil }
        return bytes
    }

    func isOrigin(of url: URL) -> Bool {
        url.scheme == "http" && url.host == "127.0.0.1" && url.port == port && url.user == nil && url.password == nil
    }

    /// The token never comes from the file: only the board this app started gets the token kept in memory.
    func proof(for url: URL, file: URL, demo: Bool, owner: BoardOwner?, diagnose: (String) -> Void) throws -> String? {
        guard !demo, isOrigin(of: url) else { return nil }
        guard let data = Self.read(file, diagnose: diagnose),
              let current = try? JSONDecoder().decode(Self.self, from: data), current == self else {
            throw URLError(.userAuthenticationRequired)
        }
        guard let owner, owner.pid == pid else { return nil }
        return owner.token
    }
}

/// The owner token this app handed to the board process it started, on that process's standard input.
struct BoardOwner: Sendable {
    let pid: Int32
    let token: String
}

public struct BoardManagementReply: Sendable {
    static let maximumBytes = 8 * 1024 * 1024
    public let status: Int
    public let bodyJSON: String
    public let image: Data?
    public let imageType: String?
    public var json: Data { Data(bodyJSON.utf8) }

    init(status: Int, data: Data = Data(), proof: String? = nil) {
        image = nil
        imageType = nil
        guard data.count <= Self.maximumBytes else {
            self.status = 502
            bodyJSON = "{}"
            return
        }
        self.status = status
        // Serialize only the object that passed inspection, off the WebKit thread.
        guard let object = try? JSONSerialization.jsonObject(with: data),
              !Self.containsPrivateField(object, proof: proof),
              let encoded = try? JSONSerialization.data(withJSONObject: object, options: .withoutEscapingSlashes) else {
            bodyJSON = "{}"
            return
        }
        bodyJSON = String(decoding: encoded, as: UTF8.self)
    }

    static let maximumImageBytes = 10 * 1024 * 1024

    init(imageStatus status: Int, data: Data, contentType: String?) {
        let allowed = ["image/png", "image/jpeg", "image/gif", "image/webp"]
        let type = contentType?.lowercased()
        let accepted = status == 200 && !data.isEmpty && data.count <= Self.maximumImageBytes
            && type.map(allowed.contains) == true
        self.status = status == 200 && !accepted ? 502 : status
        bodyJSON = "{}"
        image = accepted ? data : nil
        imageType = accepted ? type : nil
    }

    /// The board refused a window that holds no owner token for it; the page asks for the window that started it.
    static var notBoardOwner: BoardManagementReply {
        BoardManagementReply(status: 403, data: Data(#"{"error":"not_board_owner"}"#.utf8))
    }

    private static func containsPrivateField(_ obj: Any, proof: String?) -> Bool {
        if let text = obj as? String {
            return proof.map { text.range(of: $0, options: [.literal, .caseInsensitive]) != nil } ?? false
        }
        if let dict = obj as? [String: Any] {
            return dict.contains { key, value in
                key.caseInsensitiveCompare("owner_token") == .orderedSame || key.caseInsensitiveCompare("X-Starfix-Owner") == .orderedSame ||
                    containsPrivateField(key, proof: proof) || containsPrivateField(value, proof: proof)
            }
        }
        return (obj as? [Any])?.contains { containsPrivateField($0, proof: proof) } ?? false
    }
}

enum BoardManagement {
    static func allowed(_ method: String, url: URL) -> Bool {
        guard BoardFetch.isAllowed(url), let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.fragment == nil else { return false }
        switch method {
        case "POST": return parts.query == nil && ["/api/case-propose", "/api/reseat", "/api/member-create", "/api/member-close", "/api/delivery-dismiss"].contains(parts.percentEncodedPath)
        case "GET": return ["/api/board", "/api/reseat-status", "/api/member-options", "/api/member-close-preview", "/api/member-operation",
                            "/api/peer-chat/peers", "/api/peer-chat/log",
                            "/api/owner-room/log", "/api/owner-room/file"].contains(parts.percentEncodedPath)
        default: return false
        }
    }
}
