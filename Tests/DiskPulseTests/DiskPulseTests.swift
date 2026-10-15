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
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Caches/com.example.app"))
    #expect(!DiskScanner.isCleanableCache(home + "/Library/Containers/com.example.app/Data/Library/Caches"))
    #expect(!DiskScanner.isCleanableCache(home + "/.npm"))
    #expect(DiskScanner.isCleanableCache(home + "/Library/Caches/Google/Chrome/Default/Cache"))
    #expect(DiskScanner.isCleanableCache(home + "/Library/Caches/go-build"))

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


@Test func measurementsDeduplicateHardlinksAndKeepLogicalSize() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let original = root.appendingPathComponent("cache")
    try Data(repeating: 42, count: 1_048_576).write(to: original)
    try FileManager.default.linkItem(at: original, to: root.appendingPathComponent("hardlink"))
    let measured = DiskScanner.shared.measureFolder(at: root.path, useCache: false)
    #expect(measured.complete)
    #expect(measured.logicalBytes == 1_048_576)
    #expect(measured.allocatedBytes > 0 && measured.allocatedBytes <= measured.logicalBytes)
    #expect(DiskScanner.uniqueRoots([root.path, root.path, original.path]) == [root.path])
}

@Test func missingDirectoryIsNotReportedAsEmpty() {
    let measured = DiskScanner.shared.measureFolder(at: "/no-such-diskpulse-regression-path", useCache: false)
    #expect(!measured.complete)
}

@Test func unknownTabMemoryIsNotInvented() {
    let tab = WebTabItem(title: "Example", url: "https://example.com", domain: "example.com",
                         browserName: "Example", browserBundleId: "com.example", memoryBytes: nil)
    #expect(tab.memoryFormatted == "RAM —")
}

@Test func failedCleanupSummaryIsHonest() throws {
    let json = #"{"ts":"test","trigger":"app","tier":"safe","free_before":1000,"free_after":900,"freed_estimate":0,"by_sweep":{},"killed":[],"failed":["denied"],"skipped":["busy"],"completed_items":0,"freed_df":-100}"#
    let clean = try JSONDecoder().decode(DiskCareStatus.Clean.self, from: Data(json.utf8))
    let summary = DiskCareBridge.summary(clean)
    #expect(summary.contains("Ошибок: 1"))
    #expect(summary.contains("Пропущено: 1"))
    #expect(summary.contains("Нет завершённых пунктов"))
    #expect(!summary.contains("Освобождено"))
}


@Test func tabTitlesDoNotBreakRecordsOrDuplicateIDs() throws {
    let raw = #"[{"title":"title ||| ### \" quoted","url":"https://example.com/path"},{"title":"title ||| ### \" quoted","url":"https://example.com/path"}]"#
    let rows = try JSONDecoder().decode([DiskScanner.BrowserTabRecord].self, from: Data(raw.utf8))
    let tabs = DiskScanner.tabItems(records: rows, browser: "Example", bundle: "com.example")
    #expect(tabs.count == 2)
    #expect(tabs[0].title.contains("||| ###"))
    #expect(tabs[0].id != tabs[1].id)
    #expect(tabs.allSatisfy { $0.memoryBytes == nil })
}


@Test func sparseFileDoesNotCountAsFullyAllocated() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let file = root.appendingPathComponent("sparse")
    FileManager.default.createFile(atPath: file.path, contents: Data())
    let handle = try FileHandle(forWritingTo: file)
    try handle.truncate(atOffset: 16 * 1024 * 1024)
    try handle.close()
    let measurement = DiskScanner.shared.measureFolder(at: root.path, useCache: false)
    #expect(measurement.complete)
    #expect(measurement.logicalBytes == 16 * 1024 * 1024)
    #expect(measurement.allocatedBytes < measurement.logicalBytes)
}

@Test func notificationQueueDrainAndDecode() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }

    let queuePath = root.appendingPathComponent("notify-queue.json").path
    let sample = [
        QueuedNotification(id: "test-1", title: "Заголовок", text: "Описание", ts: Date().timeIntervalSince1970)
    ]
    let data = try JSONEncoder().encode(sample)
    try data.write(to: URL(fileURLWithPath: queuePath))
    #expect(FileManager.default.fileExists(atPath: queuePath))

    let drained = PulseNotificationManager.shared.drainQueue(from: queuePath)
    #expect(!FileManager.default.fileExists(atPath: queuePath))
    #expect(drained.count == 1)
    #expect(drained.first?.title == "Заголовок")
}

