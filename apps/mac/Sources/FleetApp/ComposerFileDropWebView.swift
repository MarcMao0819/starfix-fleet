import WebKit

/// Keep the text target under a file drag until WebKit finishes or the drag leaves this popup.
@MainActor
final class ComposerFileDropWebView: FirstClickWebView {
    private weak var modules: ModuleWindows?
    private var sequence: Int?
    private var pendingFit: [String: Any]?
    private weak var measurementSource: WKWebView?

    func enableComposerFileDrops(in modules: ModuleWindows) {
        self.modules = modules
    }

    func holdHeightMeasurement(_ body: [String: Any], from source: WKWebView) -> Bool {
        guard sequence != nil else { return false }
        pendingFit = body
        measurementSource = source
        return true
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        if let modules, !modules.editing,
           sender.draggingPasteboard.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) {
            sequence = sender.draggingSequenceNumber
        }
        return super.draggingEntered(sender)
    }

    private func finish(_ sender: NSDraggingInfo?) {
        guard let sequence, sender == nil || sender?.draggingSequenceNumber == sequence else { return }
        self.sequence = nil
        let latest = pendingFit
        pendingFit = nil
        if let latest, let measurementSource, let modules, modules.panels["composer"]?.moduleView === self {
            modules.receive(latest, source: measurementSource)
        }
        measurementSource = nil
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        super.draggingExited(sender)
        finish(sender)
    }

    override func draggingEnded(_ sender: NSDraggingInfo) {
        super.draggingEnded(sender)
        finish(sender)
    }

    override func concludeDragOperation(_ sender: NSDraggingInfo?) {
        super.concludeDragOperation(sender)
        finish(sender)
    }
}
