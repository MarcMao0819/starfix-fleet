import CoreGraphics
import Testing

@testable import FleetApp

struct PasteBigTests {
    private let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
    private let editor = CGRect(x: 200, y: 90, width: 440, height: 110)

    @Test func upperChatAndLowerAccessoriesLeaveOnlyTheSpaceBelowStatus() {
        let chat = CGRect(x: editor.minX, y: editor.maxY, width: editor.width, height: 540)
        let bar = CGRect(x: editor.minX, y: editor.minY - 40, width: editor.width, height: 40)
        let status = CGRect(x: editor.midX, y: 755, width: 90, height: 24)
        let fit = ComposerTextFit(composer: editor, neighbors: [chat], dock: [bar], side: .bottom,
                                  obstacles: [status], screen: screen)
        #expect(fit.fromBottom)
        #expect(fit.limit == 125)

        let grown = ComposerTextFit.resized(editor, to: CGSize(width: editor.width, height: fit.limit),
                                            fromBottom: fit.fromBottom)
        let lifted = chat.offsetBy(dx: 0, dy: grown.height - editor.height)
        #expect(grown.minY == bar.maxY && grown.maxY == lifted.minY)
        #expect(lifted.maxY == status.minY)
        let atLimit = ComposerTextFit(composer: grown, neighbors: [lifted], dock: [bar], side: .bottom,
                                      obstacles: [status], screen: screen)
        #expect(atLimit.limit == grown.height)
        let cleared = ComposerTextFit.resized(grown, to: editor.size, fromBottom: atLimit.fromBottom)
        #expect(cleared == editor)
        #expect(lifted.offsetBy(dx: 0, dy: cleared.maxY - grown.maxY) == chat)
    }

    @Test func ceilingAndSideBarConstrainGrowthOnOffsetDisplays() {
        let display = screen.offsetBy(dx: -1100, dy: 350)
        let composer = editor.offsetBy(dx: -1100, dy: 350)
        let chat = CGRect(x: composer.minX, y: composer.maxY, width: composer.width,
                          height: display.maxY - composer.maxY)
        let fit = ComposerTextFit(composer: composer, neighbors: [chat], dock: [], side: nil,
                                  obstacles: [], screen: display)
        #expect(fit.limit == composer.height)
        let alone = ComposerTextFit(composer: composer, neighbors: [], dock: [], side: nil,
                                    obstacles: [], screen: display)
        #expect(!alone.fromBottom)
        #expect(alone.limit == composer.maxY - display.minY)
        let column = ComposerTextFit(composer: composer, neighbors: [], dock: [], side: .right,
                                     obstacles: [], screen: display)
        #expect(column.limit == composer.height)
    }
}
