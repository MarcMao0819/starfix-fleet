import Foundation
import FleetCore

/// Fixed interface copy for native forms. User-authored text is supplied only as an argument.
@MainActor
enum FormCopy {
    static var language = SettingsStore.load(homeDirectory: HomeDirectory.current()).language ?? "zh"

    static func text(_ key: String, _ values: String...) -> String {
        let template = language == "en"
            ? Bundle.module.localizedString(forKey: key, value: key, table: "FormEnglish")
            : key
        return values.isEmpty ? template : String(format: template, arguments: values)
    }
}
