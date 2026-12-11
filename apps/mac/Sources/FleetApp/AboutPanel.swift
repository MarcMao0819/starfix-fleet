import AppKit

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

    /// 版本栏：`0.1.0（build 123 · abc1234）`，英文用半角括号。build、提交号都读不到（源码 debug 版）就只写原版本号，不留空括号。
    static func versionText(info: [String: Any], language: String) -> String {
        let version = piece(info, "CFBundleShortVersionString") ?? "0.1.0"
        let build = piece(info, "CFBundleVersion").map { "build " + $0 }
        let commit = piece(info, "FleetCommit")
        let marks = [build, commit].compactMap { $0 }
        guard !marks.isEmpty else { return version }
        let english = language == "en"
        return version + (english ? " (" : "（") + marks.joined(separator: " · ") + (english ? ")" : "）")
    }

    private static func piece(_ info: [String: Any], _ key: String) -> String? {
        guard let raw = info[key] as? String else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}
