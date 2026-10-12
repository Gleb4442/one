import Foundation
import AppKit
import Darwin

public final class DiskScanner: @unchecked Sendable {
    public static let shared = DiskScanner()
    
    private init() {}
    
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
    
    // MARK: - Fast Folder Size using POSIX fts
    public func calculateFolderSize(at path: String) -> Int64 {
        guard FileManager.default.fileExists(atPath: path) else { return 0 }
        var total: Int64 = 0
        path.withCString { cStr in
            var pArray: [UnsafeMutablePointer<CChar>?] = [UnsafeMutablePointer(mutating: cStr), nil]
            pArray.withUnsafeMutableBufferPointer { ptr in
                guard let fts = fts_open(ptr.baseAddress, FTS_PHYSICAL | FTS_NOCHDIR, nil) else { return }
                defer { fts_close(fts) }
                while let node = fts_read(fts) {
                    if node.pointee.fts_info == FTS_F {
                        total += node.pointee.fts_statp.pointee.st_size
                    }
                }
            }
        }
        return total
    }
    
    // MARK: - All System Processes Snapshot
    private func getAllRunningProcesses() -> [(pid: pid_t, name: String, rss: UInt64)] {
        let numPids = proc_listpids(UInt32(PROC_ALL_PIDS), 0, nil, 0)
        guard numPids > 0 else { return [] }
        
        var pids = [pid_t](repeating: 0, count: Int(numPids) / MemoryLayout<pid_t>.size)
        let bytesRead = proc_listpids(UInt32(PROC_ALL_PIDS), 0, &pids, Int32(MemoryLayout<pid_t>.size * pids.count))
        guard bytesRead > 0 else { return [] }
        
        var list: [(pid: pid_t, name: String, rss: UInt64)] = []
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
                    list.append((pid: pid, name: procName, rss: info.pti_resident_size))
                }
            }
        }
        return list
    }
    
    // MARK: - Real Browser Tabs Discovery
    public func scanWebTabs() -> [WebTabItem] {
        let runningApps = NSWorkspace.shared.runningApplications
        var allWebTabs: [WebTabItem] = []
        let allProcs = getAllRunningProcesses()
        
        // 1. Google Chrome
        if runningApps.contains(where: { $0.bundleIdentifier == "com.google.Chrome" }) {
            let chromeRenderers = allProcs
                .filter { $0.name.contains("Chrome Helper") || $0.name.contains("Google Chrome") }
                .sorted { $0.rss > $1.rss }
            
            let script = """
            tell application "Google Chrome"
                set res to ""
                repeat with w in windows
                    repeat with t in tabs of w
                        set res to res & (title of t) & "|||" & (URL of t) & "###"
                    end repeat
                end repeat
                return res
            end tell
            """
            let rawTabs = executeAppleScript(script)
            var index = 0
            for raw in rawTabs {
                let rendererMem = (index < chromeRenderers.count) ? chromeRenderers[index].rss : 150_000_000
                allWebTabs.append(WebTabItem(
                    title: raw.title,
                    url: raw.url,
                    domain: raw.domain,
                    browserName: "Google Chrome",
                    browserBundleId: "com.google.Chrome",
                    memoryBytes: rendererMem
                ))
                index += 1
            }
        }
        
        // 2. Safari
        if runningApps.contains(where: { $0.bundleIdentifier == "com.apple.Safari" }) {
            let safariRenderers = allProcs
                .filter { $0.name.contains("com.apple.WebKit.WebContent") || $0.name.contains("Safari") }
                .sorted { $0.rss > $1.rss }
            
            let script = """
            tell application "Safari"
                set res to ""
                repeat with w in windows
                    repeat with t in tabs of w
                        set res to res & (name of t) & "|||" & (URL of t) & "###"
                    end repeat
                end repeat
                return res
            end tell
            """
            let rawTabs = executeAppleScript(script)
            var index = 0
            for raw in rawTabs {
                let rendererMem = (index < safariRenderers.count) ? safariRenderers[index].rss : 140_000_000
                allWebTabs.append(WebTabItem(
                    title: raw.title,
                    url: raw.url,
                    domain: raw.domain,
                    browserName: "Safari",
                    browserBundleId: "com.apple.Safari",
                    memoryBytes: rendererMem
                ))
                index += 1
            }
        }
        
        // 3. Brave Browser
        if runningApps.contains(where: { $0.bundleIdentifier == "com.brave.Browser" }) {
            let braveRenderers = allProcs
                .filter { $0.name.contains("Brave") }
                .sorted { $0.rss > $1.rss }
            
            let script = """
            tell application "Brave Browser"
                set res to ""
                repeat with w in windows
                    repeat with t in tabs of w
                        set res to res & (title of t) & "|||" & (URL of t) & "###"
                    end repeat
                end repeat
                return res
            end tell
            """
            let rawTabs = executeAppleScript(script)
            var index = 0
            for raw in rawTabs {
                let rendererMem = (index < braveRenderers.count) ? braveRenderers[index].rss : 150_000_000
                allWebTabs.append(WebTabItem(
                    title: raw.title,
                    url: raw.url,
                    domain: raw.domain,
                    browserName: "Brave",
                    browserBundleId: "com.brave.Browser",
                    memoryBytes: rendererMem
                ))
                index += 1
            }
        }
        
        return allWebTabs.sorted { $0.memoryBytes > $1.memoryBytes }
    }
    
    private func executeAppleScript(_ scriptText: String) -> [(title: String, url: String, domain: String)] {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        proc.arguments = ["-e", scriptText]
        let pipe = Pipe()
        proc.standardOutput = pipe
        
        do {
            try proc.run()
            proc.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            guard let str = String(data: data, encoding: .utf8) else { return [] }
            
            var items: [(title: String, url: String, domain: String)] = []
            let chunks = str.components(separatedBy: "###")
            for chunk in chunks where !chunk.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                let parts = chunk.components(separatedBy: "|||")
                if parts.count >= 2 {
                    let title = parts[0].trimmingCharacters(in: .whitespacesAndNewlines)
                    let url = parts[1].trimmingCharacters(in: .whitespacesAndNewlines)
                    var domain = ""
                    if let u = URL(string: url), let host = u.host {
                        domain = host.replacingOccurrences(of: "www.", with: "")
                    }
                    if !title.isEmpty && !url.isEmpty {
                        items.append((title: title, url: url, domain: domain))
                    }
                }
            }
            return items
        } catch {
            return []
        }
    }
    
    public func closeWebTab(tab: WebTabItem) {
        let escapedURL = tab.url.replacingOccurrences(of: "\"", with: "\\\"")
        let script: String
        if tab.browserBundleId.contains("Chrome") {
            script = """
            tell application "Google Chrome"
                repeat with w in windows
                    repeat with t in tabs of w
                        if URL of t is "\(escapedURL)" then
                            close t
                            return
                        end if
                    end repeat
                end repeat
            end tell
            """
        } else if tab.browserBundleId.contains("Safari") {
            script = """
            tell application "Safari"
                repeat with w in windows
                    repeat with t in tabs of w
                        if URL of t is "\(escapedURL)" then
                            close t
                            return
                        end if
                    end repeat
                end repeat
            end tell
            """
        } else {
            script = ""
        }
        
        if !script.isEmpty {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            proc.arguments = ["-e", script]
            try? proc.run()
            proc.waitUntilExit()
        }
    }
    
    // MARK: - Running Apps & Caches Scan
    public func scanApps() -> [AppResourceItem] {
        let home = NSHomeDirectory()
        let fm = FileManager.default
        let runningApps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        let allProcs = getAllRunningProcesses()
        
        var results: [AppResourceItem] = []
        var processedBundleIds = Set<String>()
        
        for app in runningApps {
            guard let name = app.localizedName, !name.isEmpty else { continue }
            let bundleId = app.bundleIdentifier ?? ""
            if !bundleId.isEmpty && processedBundleIds.contains(bundleId) { continue }
            if !bundleId.isEmpty { processedBundleIds.insert(bundleId) }
            
            let cleanName = name.replacingOccurrences(of: " Browser", with: "")
            
            let matchingProcs = allProcs.filter { proc in
                proc.pid == app.processIdentifier ||
                proc.name.localizedCaseInsensitiveContains(cleanName) ||
                (bundleId.contains("Chrome") && proc.name.localizedCaseInsensitiveContains("Chrome")) ||
                (bundleId.contains("Aside") && proc.name.localizedCaseInsensitiveContains("Aside")) ||
                (bundleId.contains("Telegram") && proc.name.localizedCaseInsensitiveContains("Telegram"))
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
            
            var totalCacheSize: Int64 = 0
            for dir in cacheDirs {
                totalCacheSize += calculateFolderSize(at: dir)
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
                cachePaths: cacheDirs
            ))
        }
        
        return results.sorted { $0.totalImpactBytes > $1.totalImpactBytes }
    }
    
    // MARK: - Top Heavy Individual Processes (Non-Tab Daemons & Apps)
    public func scanTopHeavyProcesses() -> [ProcessTabItem] {
        let allProcs = getAllRunningProcesses()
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
            if fm.fileExists(atPath: c.path) {
                let size = calculateFolderSize(at: c.path)
                if size > 1_000_000 {
                    list.append(DeveloperCacheItem(
                        name: c.name,
                        path: c.path,
                        description: c.desc,
                        sizeBytes: size,
                        iconName: c.icon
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
        let home = URL(fileURLWithPath: NSHomeDirectory()).resolvingSymlinksInPath().path
        let real = URL(fileURLWithPath: path).resolvingSymlinksInPath().standardized.path
        if EngineConfig.isProtected(real) { return false }
        let caches = home + "/Library/Caches/"
        if real.hasPrefix(caches), real.count > caches.count { return true }
        if real == home + "/.npm" { return true }
        // ~/Library/Containers/<id>/Data/Library/Caches — кэш песочницы приложения.
        let containers = home + "/Library/Containers/"
        if real.hasPrefix(containers) {
            let rest = real.dropFirst(containers.count).split(separator: "/")
            return rest.count >= 4 && rest[1] == "Data" && rest[2] == "Library" && rest[3] == "Caches"
        }
        return false
    }

    public func cleanDirectoryContents(at path: String) -> (success: Bool, error: String?) {
        let fm = FileManager.default
        guard Self.isCleanableCache(path) else { return (false, "Не кэш — DiskPulse это не удаляет") }
        guard fm.fileExists(atPath: path) else { return (true, nil) }
        
        do {
            let items = try fm.contentsOfDirectory(atPath: path)
            for item in items {
                let itemPath = "\(path)/\(item)"
                try? fm.removeItem(atPath: itemPath)
            }
            return (true, nil)
        } catch {
            return (false, error.localizedDescription)
        }
    }
}
