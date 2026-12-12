// swift-tools-version: 6.0
// Fast unit tests for the app's pure logic (App/Core) on the Mac: `swift test`.
// The iOS app itself is built from App.xcodeproj, which compiles the same App/ folder.
import PackageDescription

let package = Package(
    name: "AppCore",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [.library(name: "AppCore", targets: ["AppCore"])],
    targets: [
        .target(name: "AppCore", path: "App/Core"),
        .testTarget(name: "AppCoreTests", dependencies: ["AppCore"], path: "Tests/AppCoreTests"),
    ]
)
