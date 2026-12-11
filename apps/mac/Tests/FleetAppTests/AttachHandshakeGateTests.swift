import AppKit
import Foundation
import Testing
@testable import FleetApp

private let da1 = Array("\u{1b}[?65;4;1;2;6;21;22;17;28c".utf8)
private let da2 = Array("\u{1b}[>65;20;1c".utf8)
private let xt = Array("\u{1b}P>|OtherTerm 7:\u{1b}\\".utf8)
private let productXT = Array("\u{1b}P>|SwiftTerm 1.99.4+v1.99.4:\u{1b}\\".utf8)

private final class HandshakeClock: @unchecked Sendable {
    var time: TimeInterval
    init(_ time: TimeInterval) { self.time = time }
}

private func kept(_ gate: inout AttachHandshakeGate, _ bytes: [UInt8]) -> [UInt8]? {
    gate.admit(bytes[...]).map(Array.init)
}

private func kept(at time: TimeInterval, _ bytes: [UInt8]) -> [UInt8]? {
    var gate = AttachHandshakeGate(started: 0, now: { time })
    return kept(&gate, bytes)
}

@Suite
struct AttachHandshakeGateTests {
    @Test func aTimelyReplyPasses() {
        #expect(kept(at: 0, da1) == da1)
        #expect(kept(at: 3.9, da2) == da2)
        #expect(kept(at: 3.9, xt) == xt)
        #expect(kept(at: 1, productXT) == productXT)
    }

    @Test func aLateReplyIsDropped() {
        #expect(kept(at: 4, da1) == nil)
        #expect(kept(at: 4.1, da2) == nil)
        #expect(kept(at: 9, xt) == nil)
        #expect(kept(at: 9, productXT) == nil)
    }

    @Test func keysAroundATimelyReplyStayInOrder() {
        var gate = AttachHandshakeGate(started: 0, now: { 1 })
        let writes = [[UInt8]("x".utf8), da1, da2, xt, [UInt8]("y".utf8)]
        #expect(writes.compactMap { kept(&gate, $0) } == writes)
    }

    @Test func keysAroundALateReplyKeepOrderWithoutTheReply() {
        var gate = AttachHandshakeGate(started: 0, now: { 9 })
        #expect(kept(&gate, [UInt8]("x".utf8)) == [UInt8]("x".utf8))
        #expect(kept(&gate, da1) == nil)
        #expect(kept(&gate, da2) == nil)
        #expect(kept(&gate, xt) == nil)
        #expect(kept(&gate, [UInt8]("y".utf8)) == [UInt8]("y".utf8))
    }

    @Test func aLoneEscapeIsWrittenImmediatelyWithNoFollowingWrite() {
        var gate = AttachHandshakeGate(started: 0, now: { 9 })
        let escape = [UInt8(0x1b)]
        var writes: [[UInt8]] = []
        if let outgoing = kept(&gate, escape) {
            writes.append(outgoing)
        }
        #expect(writes == [escape])
    }

    @Test func theSameKindPassesAfterItsQuotaIsUsed() {
        let clock = HandshakeClock(1)
        var gate = AttachHandshakeGate(started: 0, now: { clock.time })
        #expect(kept(&gate, da1) == da1)
        clock.time = 9
        #expect(kept(&gate, da1) == da1)
        #expect(kept(&gate, da2) == nil)
        #expect(kept(&gate, da2) == da2)
    }

    @Test func aDroppedReplyStillSpendsItsQuota() {
        var gate = AttachHandshakeGate(started: 0, now: { 9 })
        #expect(kept(&gate, xt) == nil)
        #expect(kept(&gate, xt) == xt)
    }

    @Test func aSplitReplyPassesUnchangedAndDoesNotSpendTheQuota() {
        let clock = HandshakeClock(0)
        var gate = AttachHandshakeGate(started: 0, now: { clock.time })
        let mid = da1.count / 2
        let head = Array(da1[..<mid])
        let tail = Array(da1[mid...])
        #expect(kept(&gate, head) == head)
        #expect(kept(&gate, tail) == tail)
        clock.time = 9
        #expect(kept(&gate, da1) == nil)
    }

    @Test func prefixesPassUnchanged() {
        var gate = AttachHandshakeGate(started: 0, now: { 9 })
        for text in ["\u{1b}[", "\u{1b}[?", "\u{1b}[>", "\u{1b}P>|"] {
            let bytes = Array(text.utf8)
            #expect(kept(&gate, bytes) == bytes)
        }
        let broken = Array("\u{1b}[?65;c".utf8)
        #expect(kept(&gate, broken) == broken)
        let emptyVersion = [UInt8(0x1b), UInt8(ascii: "P"), UInt8(ascii: ">"), UInt8(ascii: "|"), 0x1b, UInt8(ascii: "\\")]
        #expect(kept(&gate, emptyVersion) == emptyVersion)
        #expect(kept(&gate, da1) == nil)
    }

    @Test func anExtraByteKeepsTheWriteAndTheQuota() {
        let clock = HandshakeClock(9)
        var gate = AttachHandshakeGate(started: 0, now: { clock.time })
        let mixed = da1 + [UInt8]("z".utf8)
        #expect(kept(&gate, mixed) == mixed)
        #expect(kept(&gate, da1) == nil)
    }

    @Test func aBareCompleteReplyIsRecognized() {
        #expect(kept(at: 9, Array("\u{1b}[?c".utf8)) == nil)
        #expect(kept(at: 9, Array("\u{1b}[>c".utf8)) == nil)
        #expect(kept(at: 1, Array("\u{1b}[?c".utf8)) == Array("\u{1b}[?c".utf8))
    }
}

@Suite @MainActor
struct AttachHandshakeViewTests {
    private let frame = NSRect(x: 0, y: 0, width: 80, height: 40)

    @Test func anUnarmedViewPassesAReply() {
        _ = NSApplication.shared
        let view = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        #expect(view.filterOutgoing(da1[...]).map(Array.init) == da1)
    }

    @Test func anArmedViewDropsOnlyTheLateWholeReply() {
        _ = NSApplication.shared
        let view = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        let clock = HandshakeClock(0)
        view.beginAttachHandshake(now: { clock.time })
        clock.time = 4
        let escape = [UInt8(0x1b)]
        #expect(view.filterOutgoing(escape[...]).map(Array.init) == escape)
        #expect(view.filterOutgoing(da1[...]) == nil)
        #expect(view.filterOutgoing(da1[...]).map(Array.init) == da1)
        #expect(view.filterOutgoing(Array("\u{1b}[?".utf8)[...]).map(Array.init) == Array("\u{1b}[?".utf8))
    }
}
