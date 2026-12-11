import AppKit
import Foundation
import FleetCore

struct PreviewRun: Decodable, Sendable {
    let fg, bg: Int
    let bold: Bool
    let cells: [String]
}

struct PreviewUpdate: Decodable, Sendable {
    let token, kind: String
    let top, floor, bg, cursorX, cursorY: Int?
    let rows: [[PreviewRun]]?
}

@MainActor
final class ITermPreviewConnection {
    static let shared = ITermPreviewConnection()
    var running: Bool { process?.isRunning == true }
    private var process: Process?
    private var input: FileHandle?
    private let writer = DispatchQueue(label: "fleet.preview.commands")
    private var listeners: [String: (PreviewUpdate?) -> Void] = [:]

    func watch(_ session: String, token: String, receive: @escaping (PreviewUpdate?) -> Void) {
        guard fleetFeatures.preview.enabled else { receive(nil); return }
        do {
            if process == nil { try launch() }
            listeners[token] = receive
            command("watch", token, ["session": session])
        } catch {
            receive(nil)
        }
    }

    func stop(_ token: String) {
        guard listeners.removeValue(forKey: token) != nil else { return }
        write(["op": "stop", "token": token])
    }

    func command(_ op: String, _ token: String, _ fields: [String: Any] = [:]) {
        guard listeners[token] != nil else { return }
        var message = fields
        message["op"] = op
        message["token"] = token
        write(message)
    }

    func shutdown() {
        listeners.removeAll()
        let sink = input
        input = nil
        writer.async { try? sink?.close() }
        let child = process
        process = nil
        if let child, child.isRunning { child.terminate() }
    }

    private func write(_ message: [String: Any]) {
        guard let input, var data = try? JSONSerialization.data(withJSONObject: message) else { return }
        data.append(10)
        let packet = data
        writer.async { try? input.write(contentsOf: packet) }
    }

    private func launch() throws {
        let packaged = Bundle.main.url(forResource: "FleetMac_FleetApp", withExtension: "bundle")
            .flatMap(Bundle.init(url:))
        guard let script = packaged?.url(forResource: "iterm-preview", withExtension: "py")
                ?? Bundle.module.url(forResource: "iterm-preview", withExtension: "py") else {
            throw CocoaError(.fileNoSuchFile)
        }
        let child = Process()
        let requests = Pipe(), replies = Pipe()
        child.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        child.arguments = ["python3", "-B", script.path]
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = AgentProgram.searchPaths(environment).joined(separator: ":")
        child.environment = environment
        child.standardInput = requests
        child.standardOutput = replies
        child.standardError = FileHandle.nullDevice
        try child.run()
        let sink = requests.fileHandleForWriting
        _ = fcntl(sink.fileDescriptor, F_SETNOSIGPIPE, 1)
        input = sink
        process = child
        let source = replies.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async {
            var pending = Data()
            let decoder = JSONDecoder()
            while true {
                let chunk = source.availableData
                if chunk.isEmpty { break }
                pending.append(chunk)
                while let newline = pending.firstIndex(of: 10) {
                    let line = pending[..<newline]
                    if let frame = try? decoder.decode(PreviewUpdate.self, from: line) {
                        DispatchQueue.main.async { self.listeners[frame.token]?(frame) }
                    }
                    pending.removeSubrange(...newline)
                }
            }
            child.waitUntilExit()
            DispatchQueue.main.async {
                guard self.process === child else { return }
                self.process = nil
                self.input = nil
                let callbacks = self.listeners.values
                self.listeners.removeAll()
                callbacks.forEach { $0(nil) }
            }
        }
    }
}
