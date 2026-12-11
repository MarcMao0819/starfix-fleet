import Foundation

/// One quota per reply kind. A whole write that is exactly one complete reply
/// spends that quota: it passes before the deadline and is dropped after.
/// Every other write passes immediately and unchanged. Bytes are never held.
struct AttachHandshakeGate {
    /// tmux starts its 5s timer after the client connects. This clock starts
    /// when the subprocess is launched, so the allowance is 4 seconds.
    static let allowance: TimeInterval = 4

    private let started: TimeInterval
    private let now: () -> TimeInterval
    private var usedDA1 = false
    private var usedDA2 = false
    private var usedXT = false

    init(started: TimeInterval, now: @escaping () -> TimeInterval) {
        self.started = started
        self.now = now
    }

    /// `nil` drops this whole write. A returned slice is the same bytes.
    mutating func admit(_ data: ArraySlice<UInt8>) -> ArraySlice<UInt8>? {
        guard let kind = Self.kind(of: data) else { return data }
        let fresh: Bool
        switch kind {
        case .da1:
            fresh = !usedDA1
            usedDA1 = true
        case .da2:
            fresh = !usedDA2
            usedDA2 = true
        case .xt:
            fresh = !usedXT
            usedXT = true
        }
        if !fresh || now() - started < Self.allowance { return data }
        return nil
    }

    private enum Kind {
        case da1
        case da2
        case xt
    }

    private static func kind(of data: ArraySlice<UInt8>) -> Kind? {
        if deviceAttributes(data, marker: UInt8(ascii: "?")) { return .da1 }
        if deviceAttributes(data, marker: UInt8(ascii: ">")) { return .da2 }
        if version(data) { return .xt }
        return nil
    }

    /// `ESC [ <marker> <digits and semicolons> c`, including a reply with no parameters.
    private static func deviceAttributes(_ data: ArraySlice<UInt8>, marker: UInt8) -> Bool {
        guard data.count >= 4,
              data.first == 0x1b,
              data.dropFirst().first == UInt8(ascii: "["),
              data.dropFirst(2).first == marker,
              data.last == UInt8(ascii: "c") else { return false }
        return parameterList(data.dropFirst(3).dropLast())
    }

    private static func parameterList(_ body: ArraySlice<UInt8>) -> Bool {
        if body.isEmpty { return true }
        var inNumber = false
        for byte in body {
            if byte == UInt8(ascii: ";") {
                if !inNumber { return false }
                inNumber = false
            } else if byte >= UInt8(ascii: "0"), byte <= UInt8(ascii: "9") {
                inNumber = true
            } else {
                return false
            }
        }
        return inNumber
    }

    /// `ESC P > | <printable body> ESC \`. The body is not matched against a version string.
    private static func version(_ data: ArraySlice<UInt8>) -> Bool {
        guard data.count >= 7,
              data.starts(with: [0x1b, UInt8(ascii: "P"), UInt8(ascii: ">"), UInt8(ascii: "|")]),
              data.dropLast().last == 0x1b,
              data.last == UInt8(ascii: "\\") else { return false }
        let body = data.dropFirst(4).dropLast(2)
        return !body.isEmpty && body.allSatisfy { $0 >= 0x20 && $0 <= 0x7e }
    }
}
