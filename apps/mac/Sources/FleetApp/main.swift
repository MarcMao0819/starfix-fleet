import AppKit
import Foundation
import FleetCore
import QuietTestWindows

LegacyBundleMigration.finishIfNeeded()

let args = Array(CommandLine.arguments.dropFirst())

if args.contains("--version") {
    print("Starfix " + (LocalVersion.label(language: "zh") ?? "开发版"))
    exit(0)
}

var smokePath: String?
var checkUpdate = false
var idx = 0
while idx < args.count {
    if args[idx] == "--smoke" {
        guard idx + 1 < args.count else {
            fputs("用法：FleetApp [--smoke <输出文件>]\n", stderr)
            exit(2)
        }
        smokePath = args[idx + 1]
        idx += 2
    } else if args[idx] == "--check-update" {
        checkUpdate = true
        idx += 1
    } else {
        idx += 1
    }
}

// 测试另开一份时用。不把已经开着的那份叫到前台。
let allowParallel = ProcessInfo.processInfo.environment["FLEET_ALLOW_PARALLEL"] == "1"
let quietTests = FleetQuietTestWindowsEnabled()
if !quietTests && smokePath == nil && DisplayEnvironment.suite == nil && !allowParallel {
    let identifier = Bundle.main.bundleIdentifier ?? ""
    let peers = identifier.isEmpty
        ? []
        : NSRunningApplication.runningApplications(withBundleIdentifier: identifier).map(\.processIdentifier)
    if case .activateExisting(let pid) = SingleInstance.choose(
        myPID: ProcessInfo.processInfo.processIdentifier,
        peerPIDs: peers,
        smoke: false
    ) {
        NSRunningApplication(processIdentifier: pid)?.activate(options: [.activateAllWindows])
        exit(0)
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let present = UpdateLaunch.presentsInterface(checkOnLaunch: checkUpdate, parallel: allowParallel)
    let background = smokePath != nil || !present || PreviewCapture.floatingPlaneDemo || PreviewCapture.sendConfirmDemo
    app.setActivationPolicy(quietTests ? .prohibited : (background ? .accessory : .regular))
    let session = FleetSession(smokeOutputPath: smokePath, checkUpdateOnLaunch: checkUpdate)
    let delegate = AppDelegate(session: session)
    app.delegate = delegate
    app.run()
}
