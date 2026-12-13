import Foundation
import AppKit
import Darwin

public final class DiskScanner: @unchecked Sendable {
    public static let shared = DiskScanner()
    
    init() {}
    
    // MARK: - Disk Volume Info
    public func getDiskInfo() -> DiskVolumeInfo {
        let homeURL = URL(fileURLWithPath: NSHomeDirectory())
        do {
            let values = try homeURL.resourceValues(forKeys: [
                .volumeTotalCapacityKey,
                .volumeAvailableCapacityKey,
                .volumeAvailableCapacityForImportantUsageKey
            ])
            let total = Int64(values.volumeTotalCapacity ?? 0)
            let free = Int64(values.volumeAvailableCapacity ?? 0)
            let importantFree = values.volumeAvailableCapacityForImportantUsage ?? free
            let purgeable = max(0, importantFree - free)
            let used = max(0, total - free)
            
            return DiskVolumeInfo(
                totalBytes: total,
                freeBytes: free,
                purgeableBytes: purgeable,
                usedBytes: used
            )
        } catch {
            return DiskVolumeInfo(totalBytes: 0, freeBytes: 0, purgeableBytes: 0, usedBytes: 0)
        }
    }
    
    // MARK: - Swap Usage
    public func getSwapInfo() -> SwapMemoryInfo {
        var vmusage = xsw_usage()
        var size = MemoryLayout<xsw_usage>.size
        if sysctlbyname("vm.swapusage", &vmusage, &size, nil, 0) == 0 {
            return SwapMemoryInfo(
                totalBytes: Int64(vmusage.xsu_total),
                usedBytes: Int64(vmusage.xsu_used),
                freeBytes: Int64(vmusage.xsu_avail)
            )
        }
        return SwapMemoryInfo(totalBytes: 0, usedBytes: 0, freeBytes: 0)
    }
    
    // Allocated bytes are an estimate: APFS clones/snapshots can retain blocks.
    private let sizeLock = NSLock()
    private var sizeCache: [String: FolderMeasurement] = [:]
    private var sizeGeneration: UInt64 = 0

    public func invalidateFolderMeasurements() {
        sizeLock.lock(); defer { sizeLock.unlock() }
        sizeGeneration &+= 1
        sizeCache.removeAll()
    }

    public static func uniqueRoots(_ paths: [String]) -> [String] {
        let roots = Set(paths.map { URL(fileURLWithPath: $0).resolvingSymlinksInPath().standardized.path })
        return roots.sorted().filter { p in !roots.contains { p != $0 && p.hasPrefix($0 + "/") } }
    }

    public func measureFolder(at path: String, useCache: Bool = true,
                              isCancelled: () -> Bool = { Task.isCancelled }) -> FolderMeasurement {
        sizeLock.lock()
        let cached = sizeCache[path]
        let generation = sizeGeneration
        sizeLock.unlock()
        guard !isCancelled() else {
            return FolderMeasurement(logicalBytes: 0, allocatedBytes: 0, complete: false, measuredAt: Date())
        }
        if useCache, let cached, Date().timeIntervalSince(cached.measuredAt) < 300 { return cached }
        var logical: Int64 = 0, allocated: Int64 = 0
        var complete = true, count = 0
        // Дубликаты возможны только у файлов с несколькими жёсткими ссылками.
        var seen = Set<InodeKey>()
        let deadline = ProcessInfo.processInfo.systemUptime + 2
        path.withCString { cStr in
            var pArray: [UnsafeMutablePointer<CChar>?] = [UnsafeMutablePointer(mutating: cStr), nil]
            pArray.withUnsafeMutableBufferPointer { ptr in
                guard let fts = fts_open(ptr.baseAddress, FTS_PHYSICAL | FTS_NOCHDIR | FTS_XDEV, nil) else {
                    complete = false; return
                }
                defer { fts_close(fts) }
                while true {
                    // Cancellation lookup per entry costs more than the cached metadata walk.
                    if count & 63 == 0 && isCancelled() { complete = false; break }
                    errno = 0
                    guard let node = fts_read(fts) else {
                        if errno != 0 { complete = false }
                        break
                    }
                    count += 1
                    if count > 100_000 || ProcessInfo.processInfo.systemUptime >= deadline {
                        complete = false; break
                    }
                    switch Int32(node.pointee.fts_info) {
                    case FTS_F:
                        guard let ptr = node.pointee.fts_statp else { complete = false; continue }
                        let st = ptr.pointee
                        if st.st_nlink <= 1 || seen.insert(InodeKey(dev: st.st_dev, ino: st.st_ino)).inserted {
                            logical += st.st_size
                            allocated += Int64(st.st_blocks) * 512
                        }
                    case FTS_ERR, FTS_DNR, FTS_NS:
                        complete = false
                    default: break
                    }
                }
            }
        }
        let result = FolderMeasurement(logicalBytes: logical, allocatedBytes: allocated,
                                       complete: complete, measuredAt: Date())
        let cancelled = isCancelled()
        sizeLock.lock()
        if !cancelled && generation == sizeGeneration { sizeCache[path] = result }
        sizeLock.unlock()
        return result
    }

    private struct InodeKey: Hashable { let dev: Int32; let ino: UInt64 }

    public func calculateFolderSize(at path: String) -> Int64 {
        measureFolder(at: path).allocatedBytes
    }

    // MARK: - All System Processes Snapshot
    private func getAllRunningProcesses() -> [(pid: pid_t, name: String, rss: UInt64, executable: String)] {
        let numPids = proc_listpids(UInt32(PROC_ALL_PIDS), 0, nil, 0)
        guard numPids > 0 else { return [] }
        
        // Запас: процессы, появившиеся между двумя вызовами, иначе обрезали бы список.
        var pids = [pid_t](repeating: 0, count: Int(numPids) / MemoryLayout<pid_t>.size + 64)
        let bytesRead = proc_listpids(UInt32(PROC_ALL_PIDS), 0, &pids, Int32(MemoryLayout<pid_t>.size * pids.count))
        guard bytesRead > 0 else { return [] }
        pids = Array(pids.prefix(Int(bytesRead) / MemoryLayout<pid_t>.size))
        
        var list: [(pid: pid_t, name: String, rss: UInt64, executable: String)] = []
        var nameBuffer = [CChar](repeating: 0, count: 1024)
        
        for pid in pids where pid > 0 {
            let nameLen = proc_name(pid, &nameBuffer, UInt32(nameBuffer.count))
            if nameLen > 0 {
                let procName = nameBuffer.withUnsafeBufferPointer { ptr in
                    String(cString: ptr.baseAddress!)
                }
                var info = proc_taskinfo()
                let size = Int32(MemoryLayout<proc_taskinfo>.size)
                if proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &info, size) == size {
                    var pathBuffer = [CChar](repeating: 0, count: 4096)
                    let len = proc_pidpath(pid, &pathBuffer, UInt32(pathBuffer.count))
                    let executable = len > 0 ? pathBuffer.withUnsafeBufferPointer { String(cString: $0.baseAddress!) } : ""
                    list.append((pid: pid, name: procName, rss: info.pti_resident_size, executable: executable))
                }
            }
        }
        return list
    }
    
    private var cachedProcesses: (Date, [(pid: pid_t, name: String, rss: UInt64, executable: String)])?
    private func processSnapshot() -> [(pid: pid_t, name: String, rss: UInt64, executable: String)] {
        sizeLock.lock(); let cached = cachedProcesses; sizeLock.unlock()
        if let cached, Date().timeIntervalSince(cached.0) < 2 { return cached.1 }
        let processes = getAllRunningProcesses()
        sizeLock.lock(); cachedProcesses = (Date(), processes); sizeLock.unlock()
        return processes
    }

    // MARK: - Real Browser Tabs Discovery
    public func scanWebTabs() -> [WebTabItem] { scanWebTabs(cancellation: nil) }

    func scanWebTabs(cancellation: ReadOnlyProcessCancellation?) -> [WebTabItem] {
        let running = Set(NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier))
        let browsers = [("com.google.Chrome", "Google Chrome", "title"),
                        ("com.apple.Safari", "Safari", "name"),
                        ("com.brave.Browser", "Brave Browser", "title")]
        var tabs: [WebTabItem] = []
        for (bundle, browser, titleProperty) in browsers where running.contains(bundle) {
            if Task.isCancelled { break }
            // JSON preserves arbitrary page titles and URLs without ad-hoc separators.
            let script = """
            const rows = [];
            Application("\(browser)").windows().forEach(w => {
                w.tabs().forEach(t => rows.push({title: t.\(titleProperty)(), url: t.url()}));
            });
            JSON.stringify(rows);
            """
            guard let data = try? DiskCareBridge.run("/usr/bin/osascript",
                ["-l", "JavaScript", "-e", script], timeout: 15, cancellation: cancellation),
                !Task.isCancelled,
                let rows = try? JSONDecoder().decode([BrowserTabRecord].self, from: data) else { continue }
            tabs += Self.tabItems(records: rows, browser: browser, bundle: bundle)
        }
        return tabs
    }

    public struct BrowserTabRecord: Decodable, Sendable {
        public let title: String
        public let url: String
    }

    public static func tabItems(records: [BrowserTabRecord], browser: String, bundle: String) -> [WebTabItem] {
        records.map { row in
            WebTabItem(title: row.title, url: row.url,
                       domain: URL(string: row.url)?.host ?? "", browserName: browser,
                       browserBundleId: bundle, memoryBytes: nil)
        }
    }

    public func closeWebTab(tab: WebTabItem) -> Bool {
        let names = ["com.google.Chrome": "Google Chrome", "com.apple.Safari": "Safari", "com.brave.Browser": "Brave Browser"]
        guard let browser = names[tab.browserBundleId] else { return false }
        let titleProperty = tab.browserBundleId == "com.apple.Safari" ? "name" : "title"
        // Page-controlled strings are argv data, never interpolated script code.
        // Duplicate URLs/titles are ambiguous: refuse rather than close the wrong tab.
        let script = """
        on run argv
            set hits to 0
            tell application "\(browser)"
                repeat with w in windows
                    repeat with t in tabs of w
                        if (URL of t is item 1 of argv) and (\(titleProperty) of t is item 2 of argv) then
                            set hits to hits + 1
                            set targetTab to t
                        end if
                    end repeat
                end repeat
                if hits is 1 then
                    close targetTab
                    return "closed"
                end if
            end tell
            return "ambiguous"
        end run
        """
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", script, tab.url, tab.title]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return false }
        let timeout = DispatchWorkItem { if p.isRunning { p.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + 15, execute: timeout)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit(); timeout.cancel()
        return p.terminationStatus == 0 && String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) == "closed"
    }

    // MARK: - Running Apps & Caches Scan
    public func scanApps() -> [AppResourceItem] {
        let home = NSHomeDirectory()
        let fm = FileManager.default
        let runningApps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        let allProcs = processSnapshot()
        
        var results: [AppResourceItem] = []
        var processedBundleIds = Set<String>()
        
        for app in runningApps {
            if Task.isCancelled { break }
            guard let name = app.localizedName, !name.isEmpty else { continue }
            let bundleId = app.bundleIdentifier ?? ""
            if !bundleId.isEmpty && processedBundleIds.contains(bundleId) { continue }
            if !bundleId.isEmpty { processedBundleIds.insert(bundleId) }
            
            let appRoot = app.bundleURL?.resolvingSymlinksInPath().path
            let matchingProcs = allProcs.filter { proc in
                proc.pid == app.processIdentifier ||
                (appRoot.map { !proc.executable.isEmpty && proc.executable.hasPrefix($0 + "/") } ?? false)
            }

            let totalMemory = matchingProcs.reduce(0) { $0 + $1.rss }
            let sortedTabs = matchingProcs
                .sorted { $0.rss > $1.rss }
                .map { proc -> ProcessTabItem in
                    let isHelper = proc.name.contains("Helper") || proc.name.contains("Renderer")
                    return ProcessTabItem(
                        pid: proc.pid,
                        name: proc.name,
                        memoryBytes: proc.rss,
                        isTabOrRenderer: isHelper
                    )
                }
            
            // Find cache locations
            var cacheDirs: [String] = []
            
            if !bundleId.isEmpty {
                let standardCache = "\(home)/Library/Caches/\(bundleId)"
                if fm.fileExists(atPath: standardCache) { cacheDirs.append(standardCache) }
            }
            
            let nameCache = "\(home)/Library/Caches/\(name)"
            if fm.fileExists(atPath: nameCache) && !cacheDirs.contains(nameCache) {
                cacheDirs.append(nameCache)
            }
            
            if bundleId.contains("Telegram") || name.contains("Telegram") {
                // Только кэш песочницы. Group Container Telegram — это аккаунт и
                // локальная база переписки, а не кэш: его не трогаем никогда.
                let containerCache = "\(home)/Library/Containers/ru.keepcoder.Telegram/Data/Library/Caches"
                if fm.fileExists(atPath: containerCache) && !cacheDirs.contains(containerCache) {
                    cacheDirs.append(containerCache)
                }
            }
            
            if bundleId.contains("Chrome") || name.contains("Chrome") {
                let googleCache = "\(home)/Library/Caches/Google"
                if fm.fileExists(atPath: googleCache) && !cacheDirs.contains(googleCache) {
                    cacheDirs.append(googleCache)
                }
            }
            
            if bundleId.contains("Aside") || name.contains("Aside") {
                let asideCache = "\(home)/Library/Caches/Aside"
                if fm.fileExists(atPath: asideCache) && !cacheDirs.contains(asideCache) {
                    cacheDirs.append(asideCache)
                }
            }
            
            cacheDirs = Self.uniqueRoots(cacheDirs)
            var totalCacheSize: Int64 = 0
            var totalLogicalSize: Int64 = 0
            var cacheComplete = true
            for dir in cacheDirs {
                let measurement = measureFolder(at: dir)
                totalCacheSize += measurement.allocatedBytes
                totalLogicalSize += measurement.logicalBytes
                cacheComplete = cacheComplete && measurement.complete
            }
            
            results.append(AppResourceItem(
                pid: app.processIdentifier,
                name: name,
                bundleId: bundleId,
                isRunning: true,
                memoryBytes: totalMemory,
                tabCount: matchingProcs.count,
                topTabs: Array(sortedTabs.prefix(6)),
                cacheBytes: totalCacheSize,
                cachePaths: cacheDirs,
                cacheMeasurementComplete: cacheComplete,
                logicalCacheBytes: totalLogicalSize
            ))
        }
        
        return results.sorted { $0.memoryBytes > $1.memoryBytes }
    }
    
    // MARK: - Top Heavy Individual Processes (Non-Tab Daemons & Apps)
    public func scanTopHeavyProcesses() -> [ProcessTabItem] {
        let allProcs = processSnapshot()
        return allProcs
            .filter { $0.rss > 80_000_000 }
            .sorted { $0.rss > $1.rss }
            .prefix(20)
            .map { proc in
                let isHelper = proc.name.contains("Helper") || proc.name.contains("Renderer") || proc.name.contains("tab")
                return ProcessTabItem(
                    pid: proc.pid,
                    name: proc.name,
                    memoryBytes: proc.rss,
                    isTabOrRenderer: isHelper
                )
            }
    }
    
    // MARK: - Developer & System Caches
    public func scanDeveloperCaches() -> [DeveloperCacheItem] {
        let home = NSHomeDirectory()
        let fm = FileManager.default
        
        let candidates: [(name: String, path: String, desc: String, icon: String)] = [
            ("Xcode DerivedData", "\(home)/Library/Developer/Xcode/DerivedData", "Build artifacts and indexes", "hammer.fill"),
            ("SwiftPM Global Cache", "\(home)/Library/Caches/org.swift.swiftpm", "Swift package clones & artifacts", "swift"),
            ("Go Build Cache", "\(home)/Library/Caches/go-build", "Compiled Go packages", "shippingbox.fill"),
            ("Homebrew Cache", "\(home)/Library/Caches/Homebrew", "Downloaded formulas & bottles", "mug.fill"),
            ("Playwright Browsers", "\(home)/Library/Caches/ms-playwright", "Downloaded test browser binaries", "network"),
            ("npm Cache", "\(home)/.npm", "Node package manager cache", "shippingbox"),
            ("Antigravity Cache", "\(home)/Library/Caches/com.google.antigravity", "AI CLI / Editor cache", "sparkles")
        ]
        
        var list: [DeveloperCacheItem] = []
        for c in candidates {
            if Task.isCancelled { break }
            if fm.fileExists(atPath: c.path) {
                let measurement = measureFolder(at: c.path)
                let size = measurement.allocatedBytes
                if size > 1_000_000 {
                    list.append(DeveloperCacheItem(
                        name: c.name,
                        path: c.path,
                        description: c.desc,
                        sizeBytes: size,
                        iconName: c.icon,
                        measurementComplete: measurement.complete,
                        logicalBytes: measurement.logicalBytes
                    ))
                }
            }
        }
        return list.sorted { $0.sizeBytes > $1.sizeBytes }
    }
    
    // MARK: - Cache Cleaning

    /// Последний рубеж для кнопок «очистить кэш»: только настоящие кэши, которые
    /// приложения пересоздают сами. Group Containers, Application Support,
    /// DerivedData и всё под защитой движка — никогда.
    public static func isCleanableCache(_ path: String) -> Bool {
        let home = NSHomeDirectory()
        let real = URL(fileURLWithPath: path).resolvingSymlinksInPath().standardized.path
        guard real == path, !EngineConfig.isProtected(real) else { return false }
        if real == home + "/Library/Caches/go-build" { return true }
        let prefixes = [home + "/Library/Caches/Google/Chrome/",
                        home + "/Library/Caches/BraveSoftware/Brave-Browser/"]
        for prefix in prefixes where real.hasPrefix(prefix) {
            let parts = real.dropFirst(prefix.count).split(separator: "/")
            if parts.count == 2 && (parts[0] == "Default" || parts[0].hasPrefix("Profile ")) && parts[1] == "Cache" { return true }
        }
        let firefox = home + "/Library/Caches/Firefox/Profiles/"
        if real.hasPrefix(firefox) {
            let parts = real.dropFirst(firefox.count).split(separator: "/")
            return parts.count == 2 && parts[1] == "cache2"
        }
        return false
    }
}
