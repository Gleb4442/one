import Foundation
import Testing
@testable import DiskPulse

/// The UI and the Python engine talk through status.json. If either side
/// renames a field, this fails before a broken build reaches anyone.
@Test func engineStatusDecodes() throws {
    let repo = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    let state = FileManager.default.temporaryDirectory
        .appendingPathComponent("diskpulse-contract-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: state) }

    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    p.arguments = [repo.appendingPathComponent("Engine/diskcare.py").path, "status", "--json"]
    var env = ProcessInfo.processInfo.environment
    env["DISKCARE_STATE_DIR"] = state.path
    p.environment = env
    let pipe = Pipe()
    p.standardOutput = pipe
    try p.run()
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    #expect(p.terminationStatus == 0)

    let status = try JSONDecoder().decode(DiskCareStatus.self, from: data)
    #expect(["ok", "tight", "low", "refilling", "critical"].contains(status.level))
    #expect(!status.headline.isEmpty)
}

/// "Clear cache" buttons may only ever empty real caches.
@Test func cacheCleanerRefusesUserData() {
    let home = NSHomeDirectory()
    #expect(DiskScanner.isCleanableCache(home + "/Library/Caches/com.example.app"))
    #expect(DiskScanner.isCleanableCache(home + "/Library/Containers/com.example.app/Data/Library/Caches"))
    #expect(DiskScanner.isCleanableCache(home + "/.npm"))

    #expect(!DiskScanner.isCleanableCache(home + "/Library/Caches"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Caches/org.swift.swiftpm"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Application Support/Google/Chrome"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Containers/com.example.app/Data/Documents"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Developer/Xcode/DerivedData"))
    #expect(!DiskScanner.isCleanableCache(home + "/Documents"))
    #expect(!DiskScanner.isCleanableCache(home))
    #expect(!DiskScanner.isCleanableCache("/"))
}
