import AppKit
import FleetCore

enum LocalVersion {
    static var info: [String: Any] {
        let bundle = Bundle.main.infoDictionary ?? [:]
        #if DEBUG
        // 直接从源码运行时没有应用包。此处只供显示，不参与更新判定。
        if bundle["CFBundleShortVersionString"] == nil, bundle["CFBundleVersion"] == nil {
            return source
        }
        #endif
        return bundle
    }

    #if DEBUG
    private static let source: [String: String] = {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../../..").standardizedFileURL
        guard let raw = try? String(contentsOf: root.appendingPathComponent("VERSION"), encoding: .utf8),
              let version = UpdateVersion.publicVersion(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else { return [:] }
        var info = ["CFBundleShortVersionString": version]
        let git = Process()
        git.executableURL = URL(fileURLWithPath: "/usr/bin/git")
        git.arguments = ["-C", root.path, "rev-list", "--count", "HEAD"]
        let pipe = Pipe()
        git.standardOutput = pipe
        git.standardError = FileHandle.nullDevice
        guard (try? git.run()) != nil else { return info }
        git.waitUntilExit()
        if git.terminationStatus == 0,
           let build = UpdateVersion.parse(String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)) {
            info["CFBundleVersion"] = String(build)
        }
        return info
    }()
    #endif

    static func label(info: [String: Any] = LocalVersion.info, language: String) -> String? {
        let version = UpdateVersion.publicVersion(info["CFBundleShortVersionString"] as? String)
        guard let build = UpdateVersion.parse(info["CFBundleVersion"] as? String) else { return version }
        return UpdateVersion.display(version, build: build, language: language)
    }
}

/// 拼标准关于面板的选项。纯函数：只看入参，不读 Bundle、不碰窗口，方便单测。
enum AboutPanel {
    static func options(info: [String: Any], date: Date?, language: String) -> [NSApplication.AboutPanelOptionKey: Any] {
        var options: [NSApplication.AboutPanelOptionKey: Any] = [
            .applicationName: "Starfix",
            .applicationVersion: versionText(info: info, language: language),
        ]
        if let date {
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: language == "en" ? "en_US" : "zh_CN")
            formatter.dateStyle = .long
            options[.version] = formatter.string(from: date)
        }
        return options
    }

    static func versionText(info: [String: Any], language: String) -> String {
        let label = LocalVersion.label(info: info, language: language) ?? (language == "en" ? "Development" : "开发版")
        guard let commit = (info["FleetCommit"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !commit.isEmpty else { return label }
        return label + " · " + commit
    }
}
