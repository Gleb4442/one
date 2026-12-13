// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "One",
    platforms: [
        .macOS(.v15)
    ],
    products: [
        .executable(name: "One", targets: ["One"])
    ],
    targets: [
        .executableTarget(
            name: "One",
            path: "Sources/One"
        ),
        .testTarget(
            name: "OneTests",
            dependencies: ["One"],
            path: "Tests/OneTests"
        ),
    ]
)
