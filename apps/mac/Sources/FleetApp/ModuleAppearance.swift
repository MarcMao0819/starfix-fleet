import AppKit

/// The same bundled token file supplies the WebKit stylesheet and the native panel chrome.
@MainActor
struct ModuleAppearance: Decodable {
    struct Piece: Decodable {
        let radius, width, height, minWidth, minHeight: CGFloat
        let resize: String
    }
    struct SystemPalette: Decodable {
        let accent, fill, glass: String
        let glassOpacity, hairOpacity: CGFloat
    }
    let shadow: [String: [String: [[CGFloat]]]]
    let motion: [String: Double]
    static func seconds(_ token: String) -> Double { (current?.motion[token] ?? 0) / 1000 }
    let modules: [String: Piece]
    let system: SystemPalette
    static func piece(_ id: String) -> Piece? {
        current?.modules[id.hasPrefix("quota-") ? "quota-cell" : id]
    }
    static func systemColor(_ key: KeyPath<SystemPalette, String>) -> NSColor {
        color(current?.system[keyPath: key]) ?? .systemBlue
    }
    let size: [String: CGFloat]
    let color: [String: [String: String]]
    let systemShadow: Bool

    static let resource: Data? = WebResources.locateWebDirectory()
        .flatMap { try? Data(contentsOf: $0.appendingPathComponent("module-tokens.json")) }
    static let current = resource.flatMap { try? JSONDecoder().decode(Self.self, from: $0) }

    static func length(_ token: String) -> CGFloat { current?.size[token] ?? NSFont.smallSystemFontSize }

    static func ink(_ token: String, appearance: NSAppearance) -> NSColor {
        let scheme = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? "dark" : "light"
        return color(current?.color[scheme]?[token]) ?? .labelColor
    }

    private static func color(_ raw: String?) -> NSColor? {
        guard let raw, let rgb = UInt32(raw.dropFirst(), radix: 16) else { return nil }
        return NSColor(
            srgbRed: CGFloat(rgb >> 16) / 255, green: CGFloat((rgb >> 8) & 255) / 255,
            blue: CGFloat(rgb & 255) / 255, alpha: 1)
    }
}
