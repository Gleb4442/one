// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "DiskPulse",
    platforms: [
        .macOS(.v15)
    ],
    products: [
        .executable(name: "DiskPulse", targets: ["DiskPulse"])
    ],
    targets: [
        .executableTarget(
            name: "DiskPulse",
            path: "Sources/DiskPulse"
        ),
        .testTarget(
            name: "DiskPulseTests",
            dependencies: ["DiskPulse"],
            path: "Tests/DiskPulseTests"
        ),
    ]
)
