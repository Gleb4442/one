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



/// Секция memory — только добавление: новый status.json с ней и старый без неё
/// оба декодируются; вопрос о памяти несёт свой глагол.
@Test func memorySectionDecodesAndIsOptional() throws {
    let base = #"{"level":"ok","headline":"h","free_bytes":1,"rate_bytes_per_hour":null,"eta_hours_to_critical":null,"activity":{"builds":0,"booted_sims":0,"live_jobs":0,"claude_sessions":0,"swap_used_bytes":null,"orphans":[]},"advice":[],"note":null,"running":null,"last_clean":null,"history":[],"auto":{"installed":false,"notify":true},"updated_epoch":1"#
    let old = try JSONDecoder().decode(DiskCareStatus.self, from: Data((base + "}").utf8))
    #expect(old.memory == nil)

    let memory = #","memory":{"updated_epoch":2,"level":"pressure","raw_level":"pressure","headline":"Память: не хватает","pressure":2,"free_percent":12,"swap_used_bytes":5368709120,"eta_minutes":7.5,"eta_reason":"x","top":[{"name":"Google Chrome","kind":"app","bytes":3221225472,"count":23,"can_close":true,"how":"quit","hint":"закрыть"},{"name":"Claude Code","kind":"claude","bytes":1,"count":3,"can_close":false,"how":null,"hint":null}],"actions":[{"ts":1,"what":"завершён сирота","bytes":1,"ok":true,"auto":true}],"advice":["a"],"future_field":1}}"#
    let fresh = try JSONDecoder().decode(DiskCareStatus.self, from: Data((base + memory).utf8))
    #expect(fresh.memory?.level == "pressure")
    #expect(fresh.memory?.needsAttention == true)
    #expect(fresh.memory?.top?.first?.can_close == true)
    #expect(fresh.memory?.top?.last?.how == nil)

    let decision = #"{"id":"a","sweep":"mem_quit","path":"/Applications/Example.app","short":"Example","bytes":1,"idle_s":0,"title":"Закрыть Example?","explain":"e","safe":"s","expires":1,"verb":"Закрыть"}"#
    let d = try JSONDecoder().decode(DiskDecision.self, from: Data(decision.utf8))
    #expect(d.isMemory && d.verb == "Закрыть")
    let disk = decision.replacingOccurrences(of: #","verb":"Закрыть""#, with: "").replacingOccurrences(of: "mem_quit", with: "tmp_ask")
    let dd = try JSONDecoder().decode(DiskDecision.self, from: Data(disk.utf8))
    #expect(!dd.isMemory && dd.verb == nil)
}

/// Лёгкий замер решает, звать ли движок: предупреждение системы или мало свободной памяти.
@Test func memoryAlarmThresholds() {
    #expect(!DiskMonitor.memoryNeedsCheck(pressureLevel: 1, freePercent: 55))
    #expect(DiskMonitor.memoryNeedsCheck(pressureLevel: 2, freePercent: 55))
    #expect(DiskMonitor.memoryNeedsCheck(pressureLevel: 4, freePercent: nil))
    #expect(DiskMonitor.memoryNeedsCheck(pressureLevel: 1, freePercent: 18))
    #expect(!DiskMonitor.memoryNeedsCheck(pressureLevel: nil, freePercent: nil))
    let (level, free) = DiskMonitor.memoryProbe()
    #expect(level != nil && free != nil)
}
