import Foundation
import AppKit
import SwiftUI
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
    // Memory signal is additive and read-only; the UI must tolerate it being absent.
    if let memory = status.memory {
        #expect(["ok", "tight", "pressure", "critical"].contains(memory.level))
    }
}

/// «Что удалить»: окно и отчёт движка читаются приложением. Сам движок здесь в режиме off —
/// ничего не ищет на этом Mac, только отдаёт форму ответа.
@Test func spaceChecklistContractDecodes() throws {
    let repo = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    let state = FileManager.default.temporaryDirectory
        .appendingPathComponent("diskpulse-space-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: state) }
    try Data(#"{"heuristics":{"space_checklist":"off"}}"#.utf8).write(to: state.appendingPathComponent("config.json"))

    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    p.arguments = [repo.appendingPathComponent("Engine/diskcare.py").path, "space-options", "--json"]
    var env = ProcessInfo.processInfo.environment
    env["DISKCARE_STATE_DIR"] = state.path
    p.environment = env
    let pipe = Pipe()
    p.standardOutput = pipe
    try p.run()
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    #expect(p.terminationStatus == 0)
    let empty = try JSONDecoder().decode(SpaceOptions.self, from: data)
    #expect(empty.items.isEmpty && empty.header.hasSuffix("Что из этого удалить?"))

    let sample = Data("""
    {"plan_id":"test-plan","header":"h","free_bytes":2,"need_bytes":6,"updated_epoch":1,"footer":"Не трогаю: x — y.","manual":[],
     "items":[{"id":"a1","kind":"docker","title":"Docker","bytes":5,"explain":"e","lost":"l","safety":"redownload",
               "action":{"type":"command","argv":["docker","system","prune","-a","-f"]}}]}
    """.utf8)
    let options = try JSONDecoder().decode(SpaceOptions.self, from: sample)
    #expect(options.items.first?.safety == "redownload" && options.footer != nil)
    let report = try JSONDecoder().decode(SpaceApplyReport.self, from: Data("""
    {"ok":true,"free_before":1,"free_after":3,"freed":2,
     "results":[{"id":"a1","title":"Docker","ok":true,"freed":2,"reason":null},
                {"id":"b2","title":"X","ok":false,"freed":0,"reason":"в папку писали"}]}
    """.utf8))
    #expect(report.results.count == 2 && report.results[1].reason == "в папку писали")
    let crisis = try JSONDecoder().decode(CrisisExplain.self, from: Data(#"{"headline":"h","lines":[],"since":5,"space_checklist":true}"#.utf8))
    #expect(crisis.space_checklist == true && crisis.since == 5)
}

@Test func memoryStatusDecodesAndOldStatusStillDecodes() throws {
    let withMemory = Data("""
    {"level":"low","headline":"h","activity":{"builds":0,"booted_sims":0,"live_jobs":0,"orphans":[]},
     "advice":[],"auto":{"installed":false,"notify":true},"updated_epoch":1,
     "memory":{"level":"critical","headline":"m","updated_epoch":1,"pressure":4,"swap_used_bytes":7,
               "top":[{"name":"X","kind":"claude","bytes":1,"count":1,"can_close":false}]}}
    """.utf8)
    let decoded = try JSONDecoder().decode(DiskCareStatus.self, from: withMemory)
    #expect(decoded.memory?.level == "critical")
    #expect(decoded.memory?.top?.first?.can_close == false)

    let old = Data("""
    {"level":"ok","headline":"h","activity":{"builds":0,"booted_sims":0,"live_jobs":0,"orphans":[]},
     "advice":[],"auto":{"installed":false,"notify":true},"updated_epoch":1}
    """.utf8)
    #expect(try JSONDecoder().decode(DiskCareStatus.self, from: old).memory == nil)
    #expect(try JSONDecoder().decode(DiskCareStatus.self, from: old).attribution == nil)

    let smart = Data("""
    {"level":"low","headline":"h","activity":{"builds":0,"booted_sims":0,"live_jobs":0,"orphans":[]},
     "advice":[],"auto":{"installed":false,"notify":true},"updated_epoch":1,
     "attribution":{"since_s":1200,"top":[{"label":"DerivedData (Xcode)","category":"agent","delta_bytes":15032385536,"size_bytes":20}]},
     "pins":{"paths":["~/Developer/x"],"jobs":["abc12345"]}}
    """.utf8)
    let s = try JSONDecoder().decode(DiskCareStatus.self, from: smart)
    #expect(s.attribution?.top.first?.label == "DerivedData (Xcode)")
    #expect(s.pins?.jobs == ["abc12345"])
    #expect(EnginePresentation.advice(s, original: "").contains("DerivedData"))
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
    #expect(summary.contains(L("Ошибок: \(1)")))
    #expect(summary.contains(L("Пропущено: \(1)")))
    #expect(summary.contains(L("Нет завершённых пунктов; часть файлов могла быть удалена")))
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

    let manager = PulseNotificationManager()
    manager.markDeliverable(true)
    let drained = manager.drainQueue(from: queuePath)
    #expect(!FileManager.default.fileExists(atPath: queuePath))
    #expect(drained.count == 1)
    #expect(drained.first?.title == "Заголовок")
}


@Test func languageSelectionAndSystemFallback() {
    #expect(InterfaceLanguage.allCases.count == 8)
    #expect(InterfaceLanguage.resolve("de", preferred: ["ru-RU"]) == .german)
    #expect(InterfaceLanguage.resolve("system", preferred: ["es-MX"]) == .spanish)
    #expect(InterfaceLanguage.resolve("system", preferred: ["zh-TW"]) == .chinese)
    #expect(InterfaceLanguage.resolve("system", preferred: ["uk-UA", "fr-FR"]) == .french)
    #expect(InterfaceLanguage.resolve("invalid", preferred: ["uk-UA"]) == .english)
}

@Test func translationsPreserveArgumentsAndHaveCompleteCoverage() throws {
    let expected = Set(InterfaceLanguage.allCases.filter { $0 != .russian }.map(\.rawValue))
    let placeholder = try NSRegularExpression(pattern: #"\{\d+\}"#)
    func tokens(_ value: String) -> [String] {
        let s = value as NSString
        return placeholder.matches(in: value, range: NSRange(location: 0, length: s.length))
            .map { s.substring(with: $0.range) }.sorted()
    }
    for (key, translations) in PulseCatalog.entries {
        #expect(Set(translations.keys) == expected)
        for text in translations.values {
            #expect(!text.isEmpty)
            #expect(tokens(text) == tokens(key))
        }
    }
    #expect(L("Очистить кэш «\("Example {1}")»?", language: .english) == "Clear cache for “Example {1}”?")
    #expect(L("\("10 GB") из \("100 GB")", language: .german) == "10 GB von 100 GB belegt")
    #expect(L("Отмена", language: .arabic) == "إلغاء")
    #expect(L("Отмена", language: .russian) == "Отмена")
}

@MainActor @Test func compactPanelContentOnlyScrollsAboveItsHeightLimit() {
    func fittedHeight(_ contentHeight: CGFloat) -> CGFloat {
        let controller = NSHostingController(rootView:
            PulseCappedScroll(height: 176) { Color.clear.frame(height: contentHeight) }
                .frame(width: 360)
                .fixedSize(horizontal: false, vertical: true)
        )
        return controller.sizeThatFits(in: CGSize(width: 360, height: 610)).height
    }

    #expect(fittedHeight(42) == 42)
    #expect(fittedHeight(400) == 176)
}

@MainActor @Test func quickPanelHasNoWindowChrome() {
    let panel = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: 440, height: 610))
    #expect(!panel.styleMask.contains(.titled))
    #expect(!panel.styleMask.contains(.resizable))
    #expect(panel.hasShadow)
    #expect(!panel.isOpaque)
    #expect(panel.backgroundColor == .clear)
    #expect(panel.canBecomeKey)
}

@MainActor @Test func dockReopenUsesPersistentManagementWindow() {
    let application = NSApplication.shared
    let delegate = AppDelegate()
    #expect(!delegate.applicationShouldHandleReopen(application, hasVisibleWindows: false))
    let window = application.windows.first { $0.title == "DiskPulse" && $0.styleMask.contains(.titled) }
    #expect(window != nil)
    guard let window else { return }
    #expect(window.isVisible)
    #expect(!window.isReleasedWhenClosed)
    #expect(window.styleMask.contains(.resizable))
    // SwiftUI must not size the window: it once shrank to 688×633, then to 1 pt wide.
    let content = window.contentRect(forFrameRect: window.frame).size
    #expect(content.width >= 720 && content.height >= 560)
    window.close()
    #expect(!window.isVisible)
    #expect(!delegate.applicationShouldHandleReopen(application, hasVisibleWindows: false))
    #expect(window.isVisible)
    #expect(application.windows.filter { $0.title == "DiskPulse" && $0.styleMask.contains(.titled) }.count == 1)
    window.close()
}

// MARK: - Audit fixes

private func queueSandbox() throws -> (dir: URL, queue: String) {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return (dir, dir.appendingPathComponent("notify-queue.json").path)
}

/// A running app owns delivery even if macOS banners are disabled.
@Test func heartbeatIsIndependentOfNotificationPermission() throws {
    let (dir, queue) = try queueSandbox()
    defer { try? FileManager.default.removeItem(at: dir) }
    let beat = dir.appendingPathComponent("app-heartbeat").path
    let manager = PulseNotificationManager()
    _ = manager.drainQueue(from: queue)
    #expect(FileManager.default.fileExists(atPath: beat))
    manager.markDeliverable(true)
    _ = manager.drainQueue(from: queue)
    #expect(FileManager.default.fileExists(atPath: beat))
    manager.clearHeartbeat(in: dir.path)
    #expect(!FileManager.default.fileExists(atPath: beat))
}

/// A busy engine must never freeze the main actor or lose queued notifications.
@Test func drainRetriesWithoutBlockingOnTheEnginesQueueLock() throws {
    let (dir, queue) = try queueSandbox()
    defer { try? FileManager.default.removeItem(at: dir) }
    let sample = [QueuedNotification(id: "n1", title: "t", text: "x", ts: Date().timeIntervalSince1970)]
    try JSONEncoder().encode(sample).write(to: URL(fileURLWithPath: queue))
    let lockFD = open(dir.appendingPathComponent("notify-queue.lock").path, O_CREAT | O_RDWR, 0o600)
    #expect(lockFD >= 0)
    defer { close(lockFD) }
    #expect(flock(lockFD, LOCK_EX) == 0)
    let manager = PulseNotificationManager()
    manager.markDeliverable(true)
    let start = ProcessInfo.processInfo.systemUptime
    #expect(manager.drainQueue(from: queue).isEmpty)
    let elapsed = ProcessInfo.processInfo.systemUptime - start
    #expect(elapsed < 0.1)
    #expect(FileManager.default.fileExists(atPath: queue))
    flock(lockFD, LOCK_UN)
    #expect(manager.drainQueue(from: queue).count == 1)
    #expect(!FileManager.default.fileExists(atPath: queue))
    print("PERF busy_queue_ms=\(elapsed * 1000)")
}

private final class LockedBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: T
    init(_ value: T) { stored = value }
    var value: T {
        get { lock.lock(); defer { lock.unlock() }; return stored }
        set { lock.lock(); defer { lock.unlock() }; stored = newValue }
    }
}

@Test func planItemsCarryStableKeys() throws {
    let keyed = #"{"sweep":"pif","tier":"safe","description":"PIFCache: 12 файлов","bytes":1,"approximate":false,"rebuild":"r","key":"/p/PIFCache"}"#
    let legacy = #"{"sweep":"pif","tier":"safe","description":"PIFCache: 12 файлов","bytes":1,"approximate":false,"rebuild":"r"}"#
    let a = try JSONDecoder().decode(CleanupPlan.Item.self, from: Data(keyed.utf8))
    let b = try JSONDecoder().decode(CleanupPlan.Item.self, from: Data(legacy.utf8))
    #expect(a.key == "/p/PIFCache")
    #expect(a.id == "pif|/p/PIFCache")
    #expect(b.key == nil)
    #expect(b.id == "pif|PIFCache: 12 файлов")
}

@Test func manyDistinctFilesAreAllCounted() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    for i in 0..<50 { try Data(repeating: 1, count: 1000).write(to: root.appendingPathComponent("f\(i)")) }
    let shared = root.appendingPathComponent("shared")
    try Data(repeating: 2, count: 4000).write(to: shared)
    for i in 0..<5 { try FileManager.default.linkItem(at: shared, to: root.appendingPathComponent("link\(i)")) }
    let measured = DiskScanner.shared.measureFolder(at: root.path, useCache: false)
    #expect(measured.complete)
    #expect(measured.logicalBytes == 50 * 1000 + 4000)   // unique files once, hard links deduplicated
}

@MainActor @Test func healthColourAndIconShareOneSetOfThresholds() {
    let monitor = DiskMonitor()
    let gb: Int64 = 1024 * 1024 * 1024
    func set(_ free: Int64) {
        monitor.diskInfo = DiskVolumeInfo(totalBytes: 500 * gb, freeBytes: free * gb, purgeableBytes: 0, usedBytes: (500 - free) * gb)
    }
    set(Int64(DiskThresholds.okGB) + 1)
    #expect(monitor.health.icon == "checkmark.circle.fill" && monitor.statusColor == .green)
    set(Int64(DiskThresholds.criticalGB) + 1)
    #expect(monitor.health.icon == "exclamationmark.triangle.fill" && monitor.statusColor == .orange)
    set(Int64(DiskThresholds.criticalGB) - 1)
    #expect(monitor.health.icon == "exclamationmark.octagon.fill" && monitor.statusColor == .red)
    #expect(monitor.statusIcon == "exclamationmark.triangle.fill")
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
    #expect(!dd.isMemory && dd.verb == nil && dd.session_title == nil)
    let named = disk.replacingOccurrences(of: #""expires":1"#, with: #""expires":1,"session_title":"Improve search""#)
    let titled = try JSONDecoder().decode(DiskDecision.self, from: Data(named.utf8))
    #expect(titled.session_title == "Improve search")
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

@Test func agentsStatusDecodesAndAdviceIsOneAtATime() throws {
    func status(claude: String, codex: String) throws -> AgentsStatus {
        let json = "{\"v\":1,\"claude\":\(claude),\"codex\":\(codex)}"
        return try JSONDecoder().decode(AgentsStatus.self, from: Data(json.utf8))
    }
    func agent(present: Bool = true, connected: Bool = false, working: Bool = false,
               approval: Bool = false, pathOK: Bool = true) -> String {
        "{\"present\":\(present),\"connected\":\(connected),\"working\":\(working),\"needs_approval\":\(approval)," +
        "\"path_ok\":\(pathOK),\"legacy_guard\":false,\"last_seen\":null,\"error\":null}"
    }
    // A new user with both agents installed: offer Claude first, then Codex.
    var s = try status(claude: agent(), codex: agent())
    #expect(AgentsAdvice.next(s, dismissed: []) == .connect("claude"))
    #expect(AgentsAdvice.next(s, dismissed: ["connect.claude"]) == .connect("codex"))
    #expect(AgentsAdvice.next(s, dismissed: ["connect.claude", "connect.codex"]) == nil)
    // Codex connected but its hooks not approved yet: explain /hooks.
    s = try status(claude: agent(connected: true, working: true), codex: agent(connected: true, approval: true))
    #expect(AgentsAdvice.next(s, dismissed: []) == .approveCodex)
    #expect(AgentsAdvice.next(s, dismissed: ["approve.codex"]) == nil)
    // Everything working: nothing to say. Agent not installed: never offered.
    s = try status(claude: agent(connected: true, working: true), codex: agent(present: false))
    #expect(AgentsAdvice.next(s, dismissed: []) == nil)
    // App moved: hooks point to an old path → reconnect.
    s = try status(claude: agent(connected: true, pathOK: false), codex: agent(present: false))
    #expect(AgentsAdvice.next(s, dismissed: []) == .reconnect("claude"))
    #expect(AgentsAdvice.next(nil, dismissed: []) == nil)
    #expect(L("Подключить \("Codex") к менеджеру ресурсов?", language: .english) == "Connect Codex to the resource manager?")
}

@Test func panelShowsEngineRefusalInsteadOfPythonStackTrace() {
    let reason = "Уже идёт уборка — повторите позже"
    let trace = "Traceback (most recent call last):\n  File \"engine.py\", line 1\n__main__.Refused: " + reason
    #expect(ContentView.statusText(trace) == localizedDiagnostic(reason))
    #expect(ContentView.statusText("Traceback (most recent call last):\nOSError: private diagnostic") == L("Не удалось выполнить действие"))
    #expect(ContentView.statusText("Some files were skipped") == "Some files were skipped")
}
