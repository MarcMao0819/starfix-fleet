import AppKit
import Testing
@testable import FleetApp

@Suite @MainActor
struct MemberLookIconTests {
    @Test func agyIconIsThePrerenderedTransparentPNG() throws {
        let image = try #require(MemberLook.icons["agy"], "agy 图标要能从 quota-icons 读出来")
        #expect(image.isValid)
        #expect(image.size == CGSize(width: 256, height: 256), "预渲染成 256×256，不靠 CoreSVG 现场解 SVG")
        // 四角透明：没有把整张色块当图标画出来。
        let rep = try #require(NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: 256, pixelsHigh: 256, bitsPerSample: 8, samplesPerPixel: 4,
            hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        NSGraphicsContext.saveGraphicsState()
        let context = try #require(NSGraphicsContext(bitmapImageRep: rep))
        NSGraphicsContext.current = context
        image.draw(in: NSRect(x: 0, y: 0, width: 256, height: 256), from: .zero, operation: .sourceOver, fraction: 1)
        NSGraphicsContext.restoreGraphicsState()
        for x in [0, 255] { for y in [0, 255] {
            #expect((rep.colorAt(x: x, y: y)?.alphaComponent ?? 1) == 0, "角上要透明")
        } }
        #expect((rep.colorAt(x: 128, y: 128)?.alphaComponent ?? 0) > 0.9, "中间是图标本体")
        let directory = WebResources.locateWebDirectory()?.appendingPathComponent("quota-icons")
        #expect(FileManager.default.fileExists(atPath: directory?.appendingPathComponent("agy.png").path ?? ""))
        #expect(!FileManager.default.fileExists(atPath: directory?.appendingPathComponent("agy.svg").path ?? "/nonexistent"))
    }
}
