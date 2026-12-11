// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "FleetMac",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(name: "FleetCore", targets: ["FleetCore"]),
        .executable(name: "FleetApp", targets: ["FleetApp"]),
    ],
    dependencies: [
        .package(url: "https://github.com/migueldeicaza/SwiftTerm", from: "1.2.0"),
    ],
    targets: [
        .target(
            name: "FleetCore"
        ),
        .target(name: "QuietTestWindows"),
        .executableTarget(
            name: "FleetApp",
            dependencies: [
                "FleetCore",
                "QuietTestWindows",
                .product(name: "SwiftTerm", package: "SwiftTerm"),
            ],
            resources: [
                .copy("Resources/web"),
                .copy("Resources/changelog.json"),
                .copy("Resources/FormEnglish.strings"),
                .copy("Resources/iterm-preview.py"),
            ]
        ),
        .testTarget(
            name: "FleetAppTests",
            dependencies: ["FleetApp", "FleetCore", "QuietTestWindows"],
            resources: [.copy("Fixtures/claude-streaming.json"), .copy("Fixtures/alternate-wheel.c")]
        ),
        .testTarget(
            name: "FleetCoreTests",
            dependencies: ["FleetCore"],
            resources: [.copy("Fixtures/claude-composers.json")]
        ),
    ]
)
