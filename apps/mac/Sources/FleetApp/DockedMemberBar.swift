import AppKit
import WebKit
import FleetCore

/// Horizontal presentation inside the same MemberDrawer window that normally lives at the screen edge.
@MainActor
final class DockedMemberBar: NSView {
    private let grip = ModuleGrip()
    private(set) var memberView: WKWebView?
    private var names: [String:String] = [:]
    private(set) var toolTips: [String:String] = [:]
    private(set) var preferredWidth: CGFloat = 148
    func setRows(_ rows: [[String:Any]]) {
        names.removeAll(keepingCapacity:true)
        toolTips.removeAll(keepingCapacity:true)
        for row in rows {
            if let key = row["key"] as? String, let name = row["name"] as? String {
                names[key] = name
                let explicitTitle = (row["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                let fallback = [name,row["vendor"] as? String,row["seatLabel"] as? String].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator:" · ")
                toolTips[key] = explicitTitle.isEmpty ? fallback : explicitTitle
            }
        }
        let font = NSFont.systemFont(ofSize:12,weight:.medium)
        let depth = rows.compactMap { $0["depth"] as? Int }.max() ?? 0
        preferredWidth = CGFloat(depth) * RailPillLayout.levelStep + min(224,max(168,ceil(names.values.map { ($0 as NSString).size(withAttributes:[.font:font]).width }.max() ?? 0) + 88))
    }
    func install(_ view: WKWebView?) {
        memberView?.removeFromSuperview()
        memberView = view
        if let view {
            view.setValue(false,forKey:"drawsBackground")
            view.frame = bounds; view.autoresizingMask = [.width,.height]
            addSubview(view,positioned:.below,relativeTo:grip)
        }
    }
    var side: SeamDetector.Edge = .top {
        didSet { if oldValue != side { needsLayout = true } }
    }
    var dragToSide: ((CGPoint, Bool) -> Void)? { didSet { grip.positionDock = dragToSide } }
    var language = "zh"
    var pick: ((String) -> Void)?
    var enter: ((String, String) -> Void)?
    static let returnPreference = "dockRailReturnComposerOnEnter"

    static func frame(above composer: CGRect, side: SeamDetector.Edge = .top) -> CGRect {
        let h = ceil(46 * scale(for:composer.width))
        let w = ceil(148 * scale(for:composer.height))
        switch side {
        case .top: return CGRect(x:composer.minX,y:composer.maxY,width:composer.width,height:h)
        case .bottom: return CGRect(x:composer.minX,y:composer.minY-h,width:composer.width,height:h)
        case .left: return CGRect(x:composer.minX-w,y:composer.minY,width:w,height:composer.height)
        case .right: return CGRect(x:composer.maxX,y:composer.minY,width:w,height:composer.height)
        }
    }
    static func side(at point: CGPoint, around r: CGRect) -> SeamDetector.Edge {
        let dx = (point.x-r.midX)/max(1,r.width)
        let dy = (point.y-r.midY)/max(1,r.height)
        return abs(dx) > abs(dy) ? (dx < 0 ? .left : .right) : (dy < 0 ? .bottom : .top)
    }

    private static func scale(for width: CGFloat) -> CGFloat { min(1.5, max(0.70, width / 500)) }

    override init(frame: NSRect) {
        super.init(frame: frame)
        addSubview(grip)
        grip.isHidden = true
    }
    required init?(coder: NSCoder) { nil }

    func edit(_ composer: ModulePanel?, active: Bool) {
        grip.targetPanel = composer
        grip.displayTitle = L("成员栏", "Member bar", language)
        grip.isHidden = !active;needsDisplay=true
    }

    override func layout() { super.layout(); grip.frame = bounds }

    func showMenu(for key: String) {
        let menu: NSMenu?
        if let name = names[key] { menu = self.menu(key: key, name: name) }
        else { menu = displayMenu?() }
        menu?.popUp(positioning:nil,at:NSEvent.mouseLocation,in:nil)
    }
    var toggleGroup: ((String) -> Void)?
    func showOverflow(_ keys: [String], groups: [String:String]) {
        let menu = NSMenu()
        for key in keys {
            guard let name = names[key] else { continue }
            let action = key == "@unassigned" ? #selector(toggle(_:)) : #selector(choose(_:))
            let item = menu.addItem(withTitle:name,action:action,keyEquivalent:"")
            item.target = self; item.representedObject = key; item.toolTip = toolTips[key]
            if key != "@unassigned", let state = groups[key] {
                let toggle = menu.addItem(withTitle:(state == "open" ? L("收起 ", "Collapse ", language) : L("展开 ", "Expand ", language)) + name, action:#selector(toggle(_:)),keyEquivalent:"")
                toggle.target = self; toggle.representedObject = key
            }
        }
        menu.popUp(positioning:nil,at:NSEvent.mouseLocation,in:nil)
    }
    @objc private func choose(_ sender:NSMenuItem) { if let key=sender.representedObject as? String { pick?(key) } }
    @objc private func toggle(_ sender:NSMenuItem) { if let key=sender.representedObject as? String { toggleGroup?(key) } }
    var displayMenu: (() -> NSMenu?)?
    override func menu(for event: NSEvent) -> NSMenu? { displayMenu?() }

    func menu(key: String, name: String) -> NSMenu {
        let menu = NSMenu()
        let open = menu.addItem(withTitle: L("进入 Starfix 看他", "Open member in Starfix", language),
                                action: #selector(openMember(_:)), keyEquivalent: "")
        open.target = self
        open.representedObject = [key, name]
        menu.addItem(.separator())
        menu.addItem(withTitle: L("进入时输入框", "When entering Starfix", language), action: nil, keyEquivalent: "")
        let follow = DisplayEnvironment.preferences.defaults.bool(forKey: Self.returnPreference)
        for (index, text) in [L("留在原位不动", "Keep on desktop", language), L("跟着回到窗口", "Return to window", language)].enumerated() {
            let item = menu.addItem(withTitle: text, action: #selector(changePreference(_:)), keyEquivalent: "")
            item.target = self
            item.tag = index
            item.state = (index == 1) == follow ? .on : .off
        }
        if let displayMenu = displayMenu?() {
            menu.addItem(.separator())
            for item in displayMenu.items where item.representedObject as? DisplayChoice == .moveMode || item.representedObject as? DisplayChoice == .resetAll {
                if let entry = item.copy() as? NSMenuItem { menu.addItem(entry) }
            }
        }
        return menu
    }
    @objc private func openMember(_ sender: NSMenuItem) {
        guard let pair = sender.representedObject as? [String], pair.count == 2 else { return }
        enter?(pair[0], pair[1])
    }
    @objc private func changePreference(_ sender: NSMenuItem) {
        DisplayEnvironment.preferences.defaults.set(sender.tag == 1, forKey: Self.returnPreference)
    }
}
