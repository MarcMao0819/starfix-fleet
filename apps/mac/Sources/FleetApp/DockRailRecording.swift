import AppKit
import ScreenCaptureKit

/// The preview records an explicit allowlist of its own windows. Display coordinates keep the
/// recording stable while panels appear, move and leave the visible screen.
@available(macOS 15, *)
@MainActor
final class DockRailRecording: NSObject, SCRecordingOutputDelegate {
    private var stream: SCStream?
    private var output: SCRecordingOutput?
    private var finished = false

    static func start(on screen: NSScreen, around region: CGRect, windows: [NSWindow], to url: URL) async throws -> DockRailRecording {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly:false)
        let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
        guard let display = content.displays.first(where:{ $0.displayID == number?.uint32Value }) else {
            throw CocoaError(.fileReadUnknown)
        }
        let ids = Set(windows.map { CGWindowID($0.windowNumber) })
        let selected = content.windows.filter { ids.contains($0.windowID) &&
            $0.owningApplication?.processID == ProcessInfo.processInfo.processIdentifier }
        guard !selected.isEmpty, Set(selected.map(\.windowID)) == ids else { throw CocoaError(.fileReadUnknown) }
        let filter = SCContentFilter(display:display, including:selected)
        return try await start(on: screen, around: region, filter: filter, to: url)
    }

    // 送达时原生会新建短命窗口。按本进程过滤才能录到这段飞行，同时排除桌面和其他应用。
    static func startForCurrentApp(on screen: NSScreen, around region: CGRect, to url: URL) async throws -> DockRailRecording {
        let content = try await SCShareableContent.currentProcess
        let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
        guard let display = content.displays.first(where: { $0.displayID == number?.uint32Value }),
              let app = content.applications.first(where: { $0.processID == ProcessInfo.processInfo.processIdentifier })
        else { throw CocoaError(.fileReadUnknown) }
        let filter = SCContentFilter(display: display, including: [app], exceptingWindows: [])
        return try await start(on: screen, around: region, filter: filter, to: url)
    }

    var seconds: Double { output?.recordedDuration.seconds ?? 0 }

    private static func start(on screen: NSScreen, around region: CGRect, filter: SCContentFilter,
                              to url: URL) async throws -> DockRailRecording {
        let cropped = region.integral.intersection(screen.frame)
        guard !cropped.isEmpty else { throw CocoaError(.fileReadUnknown) }
        let config = SCStreamConfiguration()
        config.sourceRect = CGRect(x:cropped.minX-screen.frame.minX,y:screen.frame.maxY-cropped.maxY,width:cropped.width,height:cropped.height)
        config.width = max(2,Int(cropped.width)/2*2)
        config.height = max(2,Int(cropped.height)/2*2)
        config.minimumFrameInterval = CMTime(value:1,timescale:30)
        config.showsCursor = false
        let stream = SCStream(filter:filter, configuration:config, delegate:nil)
        let recorder = DockRailRecording()
        let settings = SCRecordingOutputConfiguration()
        settings.outputURL = url
        let output = SCRecordingOutput(configuration:settings,delegate:recorder)
        try stream.addRecordingOutput(output)
        recorder.stream = stream
        recorder.output = output
        try await stream.startCapture()
        return recorder
    }

    nonisolated func recordingOutputDidFinishRecording(_ recordingOutput: SCRecordingOutput) {
        Task { @MainActor in self.finished = true }
    }
    func stop() async throws {
        try await stream?.stopCapture()
        for _ in 0..<100 where !finished { try await Task.sleep(for:.milliseconds(50)) }
        guard finished else { throw CocoaError(.fileWriteUnknown) }
    }
}
