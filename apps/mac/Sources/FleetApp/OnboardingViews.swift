import AppKit

@MainActor
class OnboardingPanel: NSWindowController, NSWindowDelegate {
    let body = NSStackView()
    var onClose: (() -> Void)?
    var canClose = true
    private let scroller: NSScrollView

    init(title: String, size: NSSize) {
        let panel = NSPanel(contentRect: NSRect(origin: .zero, size: size),
                            styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        let document = OnboardingDocumentView()
        let scroll = NSScrollView()
        self.scroller = scroll
        super.init(window: panel)
        panel.title = title
        panel.delegate = self
        panel.isReleasedWhenClosed = false
        panel.minSize = NSSize(width: min(size.width, 520), height: 350)
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        document.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = document
        panel.contentView = scroll

        body.orientation = .vertical
        body.alignment = .leading
        body.spacing = 13
        body.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(body)
        NSLayoutConstraint.activate([
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            document.leadingAnchor.constraint(equalTo: scroll.contentView.leadingAnchor),
            document.topAnchor.constraint(equalTo: scroll.contentView.topAnchor),
            body.topAnchor.constraint(equalTo: document.topAnchor, constant: 22),
            body.leadingAnchor.constraint(equalTo: document.leadingAnchor, constant: 24),
            body.trailingAnchor.constraint(equalTo: document.trailingAnchor, constant: -24),
            body.bottomAnchor.constraint(equalTo: document.bottomAnchor, constant: -22),
        ])
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    func show(from parent: NSWindow?) {
        guard let window else { return }
        if let parent, parent.isVisible, parent.attachedSheet == nil {
            parent.beginSheet(window) { [weak self] _ in self?.onClose?() }
        } else {
            window.center()
            window.makeKeyAndOrderFront(nil)
        }
    }

    func dismiss() {
        guard let window, canClose else { return }
        if let parent = window.sheetParent { parent.endSheet(window) }
        else { window.close() }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if sender.sheetParent != nil {
            dismiss()
            return false
        }
        return canClose
    }

    func windowWillClose(_ notification: Notification) { onClose?() }

    func add(_ view: NSView, to stack: NSStackView? = nil, fill: Bool = true) {
        let stack = stack ?? body
        stack.addArrangedSubview(view)
        if fill { view.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true }
    }

    func scrollToTop() {
        scroller.contentView.scroll(to: .zero)
        scroller.reflectScrolledClipView(scroller.contentView)
    }

    func heading(_ text: String) -> NSTextField {
        let label = NSTextField(wrappingLabelWithString: text)
        label.font = .systemFont(ofSize: 15, weight: .semibold)
        return label
    }

    func note(_ text: String) -> NSTextField {
        let label = NSTextField(wrappingLabelWithString: text)
        label.font = .systemFont(ofSize: 12)
        label.textColor = .secondaryLabelColor
        label.isSelectable = true
        return label
    }

    func field(_ title: String, _ control: NSView, hint: String, in stack: NSStackView) {
        let group = NSStackView()
        group.orientation = .vertical
        group.alignment = .leading
        group.spacing = 4
        let label = NSTextField(labelWithString: title)
        label.font = .systemFont(ofSize: 13, weight: .medium)
        control.setAccessibilityLabel(title)
        add(label, to: group)
        add(control, to: group)
        add(note(hint), to: group)
        add(group, to: stack)
    }

    func button(_ title: String, _ selector: Selector) -> NSButton {
        NSButton(title: title, target: self, action: selector)
    }
}

final private class OnboardingDocumentView: NSView {
    override var isFlipped: Bool { true }
}
