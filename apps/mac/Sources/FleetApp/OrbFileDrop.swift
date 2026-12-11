import AppKit
import FleetCore
import UniformTypeIdentifiers
import WebKit

/// AppKit continues to deliver the drop to the small target until the drag leaves its bounds.
@MainActor
class OrbFileDropView: NSView {
    private weak var modules: ModuleWindows?
    private var reveal: (() -> Void)?
    private var sequence: Int?
    var trackingFiles: Bool { sequence != nil }

    static var pointerCarriesFiles: Bool {
        NSEvent.pressedMouseButtons & 1 != 0 && !regularFiles(on: NSPasteboard(name: .drag)).isEmpty
    }

    func acceptComposerFiles(owner: ModuleWindows?, reveal: @escaping () -> Void) {
        modules = owner
        self.reveal = reveal
        registerForDraggedTypes([.fileURL])
    }

    private func files(_ sender: NSDraggingInfo) -> [URL] {
        guard window?.isVisible == true, modules?.editing == false, modules?.panels["composer"] != nil,
              sender.draggingSourceOperationMask.contains(.copy) else { return [] }
        return Self.regularFiles(on: sender.draggingPasteboard)
    }

    private static func regularFiles(on pasteboard: NSPasteboard) -> [URL] {
        let urls = pasteboard.readObjects(forClasses: [NSURL.self],
            options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        return urls.filter { (try? $0.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard !files(sender).isEmpty else { return [] }
        sequence = sender.draggingSequenceNumber
        reveal?()
        return .copy
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        sequence == sender.draggingSequenceNumber && modules?.editing == false ? .copy : []
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool { !files(sender).isEmpty }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        let urls = files(sender)
        guard !urls.isEmpty, let bridge = modules?.bridge, let web = bridge.webView else { return false }
        reveal?()
        let attachments = urls.map(DroppedAttachment.init)
        // Reserve the destination draft before any file I/O so a later recipient switch cannot redirect the reply.
        let env = bridge.env
        web.callAsyncJavaScript("return FleetClient.reserveDroppedFiles(files)", arguments: ["files": attachments.map(\.metadata)],
                                in: nil, in: .page) { result in
            guard case .success(let reserved) = result, reserved as? Bool == true else {
                NSSound.beep()
                bridge.invoke("FleetClient", "dropRejected", [:])
                return
            }
            Task {
                for attachment in attachments {
                    let reply = await Task.detached(priority: .utility) { attachment.save(in: env) }.value
                    bridge.invoke("FleetClient", "attachmentSaved", reply)
                }
            }
        }
        finish(sender)
        return true
    }

    private func finish(_ sender: NSDraggingInfo?) {
        guard let sequence, sender == nil || sender?.draggingSequenceNumber == sequence else { return }
        self.sequence = nil
        window?.orderOut(nil)
    }

    override func draggingExited(_ sender: NSDraggingInfo?) { finish(sender) }
    override func draggingEnded(_ sender: NSDraggingInfo) { finish(sender) }
    override func concludeDragOperation(_ sender: NSDraggingInfo?) { finish(sender) }
}


private struct DroppedAttachment: Sendable {
    let url: URL
    let id = UUID().uuidString
    let mime: String

    init(_ url: URL) {
        self.url = url
        mime = UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? ""
    }

    var metadata: [String: String] { ["id": id, "name": url.lastPathComponent, "mime": mime] }

    func save(in env: FleetEnv) -> [String: String] {
        var reply = ["id": id, "path": ""]
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        do {
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            let data = try handle.read(upToCount: Attachments.limit + 1) ?? Data()
            reply["path"] = try Attachments.save(data, name: url.lastPathComponent, mime: mime, env: env).path
        } catch Attachments.SaveError.tooLarge {
            reply["error"] = "tooLarge"
        } catch {
            reply["error"] = "failed"
        }
        return reply
    }
}
