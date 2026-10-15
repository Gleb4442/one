import SwiftUI
import AppKit

public struct DiskHealthInfo {
    public let title: String
    public let subtitle: String
    public let color: Color
    public let icon: String
    public let freeGB: Double
    public let normalBenchmarkGB: Double = 25.0
}

public struct UnifiedCulpritItem: Identifiable, Sendable {
    public var id: String { title }
    public let title: String
    public let subtitle: String
    public let sizeFormatted: String
    public let sizeBytes: Int64
    public let iconName: String
    public let iconColor: Color
    public let actionLabel: String
    public let isDevCache: Bool
    public let targetPath: String?
}

@MainActor
public final class DiskMonitor: ObservableObject {
    @Published public var diskInfo: DiskVolumeInfo = DiskVolumeInfo(totalBytes: 0, freeBytes: 0, purgeableBytes: 0, usedBytes: 0)
    @Published public var swapInfo: SwapMemoryInfo = SwapMemoryInfo(totalBytes: 0, usedBytes: 0, freeBytes: 0)
    @Published public var apps: [AppResourceItem] = []
    @Published public var webTabs: [WebTabItem] = []
    @Published public var devCaches: [DeveloperCacheItem] = []
    @Published public var topProcesses: [ProcessTabItem] = []
    @Published public var isScanning: Bool = false
    @Published public var isCleaningAll: Bool = false
    @Published public var lastRefreshed: Date = Date()
    @Published public var statusMessage: String? = nil
    
    public let care = DiskCareBridge()
    
    public var dashboardVisible = false
    private var pollTask: Task<Void, Never>?
    
    public init() {
        refreshQuickStats()
        startPolling()
    }
    
    deinit {
        pollTask?.cancel()
    }
    
    private func startPolling() {
        pollTask = Task { [weak self] in
            var counter = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 3_000_000_000) // 3 seconds
                guard let self = self else { break }
                self.refreshQuickStats()
                PulseNotificationManager.shared.drainQueue()
                counter += 1
                // Expensive scans only while visible; low space gets a shorter interval.
                let interval = self.diskInfo.freeBytes < 20 * 1024 * 1024 * 1024 ? 10 : 20
                if self.dashboardVisible && counter % interval == 0 { self.refreshFullScan() }
            }
        }
    }
    
    public func refreshQuickStats() {
        let newDisk = DiskScanner.shared.getDiskInfo()
        let newSwap = DiskScanner.shared.getSwapInfo()
        if newDisk.freeBytes != diskInfo.freeBytes || newDisk.totalBytes != diskInfo.totalBytes || newDisk.purgeableBytes != diskInfo.purgeableBytes {
            self.diskInfo = newDisk
        }
        if newSwap.usedBytes != swapInfo.usedBytes || newSwap.totalBytes != swapInfo.totalBytes {
            self.swapInfo = newSwap
        }
    }
    
    public func refreshFullScan() {
        guard !isScanning else { return }
        isScanning = true
        
        Task.detached(priority: .userInitiated) {
            let disk = DiskScanner.shared.getDiskInfo()
            let swap = DiskScanner.shared.getSwapInfo()
            let appsList = DiskScanner.shared.scanApps()
            let tabsList = DiskScanner.shared.scanWebTabs()
            let devList = DiskScanner.shared.scanDeveloperCaches()
            let procsList = DiskScanner.shared.scanTopHeavyProcesses()
            
            await MainActor.run {
                self.diskInfo = disk
                self.swapInfo = swap
                self.apps = appsList
                self.webTabs = tabsList
                self.devCaches = devList
                self.topProcesses = procsList
                self.isScanning = false
                self.lastRefreshed = Date()
            }
        }
    }
    
    // MARK: - Health & Benchmarks
    public var health: DiskHealthInfo {
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        if diskInfo.totalBytes == 0 {
            return DiskHealthInfo(title: "Нет данных о диске", subtitle: "Не удалось прочитать ёмкость тома. Повторите обновление.", color: .secondary, icon: "questionmark.circle", freeGB: 0)
        } else if freeGB >= 30.0 {
            return DiskHealthInfo(
                title: "Диск в порядке",
                subtitle: "Свободно достаточно места для обычной работы.",
                color: .green,
                icon: "checkmark.circle.fill",
                freeGB: freeGB
            )
        } else if freeGB >= 15.0 {
            return DiskHealthInfo(
                title: "Память поджимает",
                subtitle: "Запас места уменьшается. Для крупных сборок потребуется больше.",
                color: .orange,
                icon: "exclamationmark.triangle.fill",
                freeGB: freeGB
            )
        } else {
            return DiskHealthInfo(
                title: "Критически мало места!",
                subtitle: "Запас мал. Проверьте план очистки и текущие сборки.",
                color: .red,
                icon: "exclamationmark.octagon.fill",
                freeGB: freeGB
            )
        }
    }
    
    public var safeReclaimableBytes: Int64? {
        guard let plan = care.plan, plan.isFresh else { return nil }
        return plan.safe_bytes
    }

    public var safeReclaimableFormatted: String {
        safeReclaimableBytes.map { "≈" + DiskCareBridge.bytes($0) } ?? "Нужен свежий план"
    }

    // MARK: - Safe 1-Click Clean All
    // Раньше здесь стиралось содержимое всего DerivedData, складов SPM и медиа
    // Telegram — в том числе под идущими сборками параллельных сессий. Теперь
    // это делает diskcare.py по белому списку.
    public func cleanAllSafe(deep: Bool = false) {
        care.clean(deep: deep)
    }
    
    // MARK: - Menu Bar Visuals
    public var statusTitle: String {
        guard diskInfo.totalBytes > 0 else { return "Disk" }
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        return String(format: "%.1f GB", freeGB)
    }
    
    public var statusColor: Color {
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        if freeGB < 15 {
            return .red
        } else if freeGB < 30 {
            return .orange
        } else {
            return .green
        }
    }
    
    public var statusIcon: String {
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        if care.isBusy {
            return "sparkles"
        }
        if freeGB < 15 || ["refilling", "critical"].contains(care.status?.level ?? "") {
            return "exclamationmark.triangle.fill"
        } else {
            return "internaldrive.fill"
        }
    }
    
    // MARK: - Actions
    public func revealInFinder(path: String) {
        let url = URL(fileURLWithPath: path)
        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: url.path)
    }
    
    public func cleanAppCache(app: AppResourceItem) {
        let paths = supportedCachePaths(app.cachePaths)
        guard !paths.isEmpty else { showStatus("Очистка через настройки приложения"); return }
        care.clean(cachePaths: paths)
    }

    public func supportedCachePaths(_ roots: [String]) -> [String] {
        // Cache discovery is broader than deletion authority.
        let home = NSHomeDirectory()
        var paths = roots.filter(DiskScanner.isCleanableCache)
        let patterns = [home + "/Library/Caches/Google/Chrome",
                        home + "/Library/Caches/BraveSoftware/Brave-Browser"]
        for root in patterns where roots.contains(where: { root == $0 || root.hasPrefix($0 + "/") }) {
            if let profiles = try? FileManager.default.contentsOfDirectory(atPath: root) {
                for profile in profiles {
                    let path = root + "/" + profile + "/Cache"
                    if DiskScanner.isCleanableCache(path) { paths.append(path) }
                }
            }
        }
        return DiskScanner.uniqueRoots(paths)
    }

    public func cleanDevCache(item: DeveloperCacheItem) {
        guard !item.isProtected else { return }
        if item.cleanedByEngine {
            care.clean(only: ["derived_orphans", "pif", "module_cache"])
        } else if DiskScanner.isCleanableCache(item.path) {
            care.clean(cachePaths: [item.path])
        } else if item.path == NSHomeDirectory() + "/.npm" {
            care.clean(only: ["tool_caches"])
        } else { showStatus("Этот каталог доступен только для просмотра") }
    }

    public func closeWebTab(tab: WebTabItem) {
        Task.detached(priority: .utility) {
            let closed = DiskScanner.shared.closeWebTab(tab: tab)
            await MainActor.run {
                self.showStatus(closed ? "Закрыта вкладка \(tab.title)" : "Вкладка изменилась, неоднозначна или браузер не ответил")
                self.refreshFullScan()
            }
        }
    }

    private func showStatus(_ msg: String) {
        self.statusMessage = msg
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if self?.statusMessage == msg {
                self?.statusMessage = nil
            }
        }
    }
}
