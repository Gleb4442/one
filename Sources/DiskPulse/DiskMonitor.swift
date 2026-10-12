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
    
    private var pollTask: Task<Void, Never>?
    
    public init() {
        refreshQuickStats()
        refreshFullScan()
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
                counter += 1
                if counter % 5 == 0 { // Every 15 seconds
                    self.refreshFullScan()
                }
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
        if freeGB >= 30.0 {
            return DiskHealthInfo(
                title: "Диск в порядке",
                subtitle: "Система работает быстро. Свободно достаточно места.",
                color: .green,
                icon: "checkmark.circle.fill",
                freeGB: freeGB
            )
        } else if freeGB >= 15.0 {
            return DiskHealthInfo(
                title: "Память поджимает",
                subtitle: "Места мало. Рекомендуется иметь от 25 ГБ для быстрой работы.",
                color: .orange,
                icon: "exclamationmark.triangle.fill",
                freeGB: freeGB
            )
        } else {
            return DiskHealthInfo(
                title: "Критически мало места!",
                subtitle: "SSD переполнен! Для нормальной работы macOS нужно от 25 ГБ.",
                color: .red,
                icon: "exclamationmark.octagon.fill",
                freeGB: freeGB
            )
        }
    }
    
    // Total safe reclaimable bytes
    public var safeReclaimableBytes: Int64 {
        var total: Int64 = 0
        for dev in devCaches {
            total += dev.sizeBytes
        }
        for app in apps where app.name.contains("Telegram") || app.bundleId.contains("Telegram") {
            total += app.cacheBytes
        }
        if swapInfo.usedBytes > 1_000_000_000 {
            total += (swapInfo.usedBytes / 2) // estimated reclaimable swap
        }
        return total
    }
    
    public var safeReclaimableFormatted: String {
        ByteCountFormatter.string(fromByteCount: safeReclaimableBytes, countStyle: .file)
    }
    
    // Top 3 Culprits for instant visibility
    public var top3Culprits: [UnifiedCulpritItem] {
        var list: [UnifiedCulpritItem] = []
        
        // 1. Dev Caches (Xcode, SPM)
        if let heaviestDev = devCaches.first {
            list.append(UnifiedCulpritItem(
                title: heaviestDev.name,
                subtitle: heaviestDev.description,
                sizeFormatted: heaviestDev.sizeFormatted,
                sizeBytes: heaviestDev.sizeBytes,
                iconName: heaviestDev.iconName,
                iconColor: .blue,
                actionLabel: "Очистить",
                isDevCache: true,
                targetPath: heaviestDev.path
            ))
        }
        
        // 2. Telegram or heavy app cache
        if let telegram = apps.first(where: { $0.name.contains("Telegram") }), telegram.cacheBytes > 100_000_000 {
            list.append(UnifiedCulpritItem(
                title: "Кэш Telegram",
                subtitle: "Скачанные медиафайлы, видео и голосовые",
                sizeFormatted: telegram.cacheFormatted,
                sizeBytes: telegram.cacheBytes,
                iconName: "paperplane.fill",
                iconColor: .cyan,
                actionLabel: "Очистить",
                isDevCache: false,
                targetPath: telegram.cachePaths.first
            ))
        }
        
        // 3. Swap / Browser tabs pressure
        if swapInfo.usedBytes > 1_500_000_000 {
            list.append(UnifiedCulpritItem(
                title: "Сброшенные вкладки (Swap)",
                subtitle: "Память браузеров, вытесненная на SSD",
                sizeFormatted: swapInfo.usedFormatted,
                sizeBytes: swapInfo.usedBytes,
                iconName: "memorychip.fill",
                iconColor: .orange,
                actionLabel: "Сбросить",
                isDevCache: false,
                targetPath: nil
            ))
        } else if devCaches.count > 1 {
            let secondDev = devCaches[1]
            list.append(UnifiedCulpritItem(
                title: secondDev.name,
                subtitle: secondDev.description,
                sizeFormatted: secondDev.sizeFormatted,
                sizeBytes: secondDev.sizeBytes,
                iconName: secondDev.iconName,
                iconColor: .purple,
                actionLabel: "Очистить",
                isDevCache: true,
                targetPath: secondDev.path
            ))
        }
        
        return list.sorted { $0.sizeBytes > $1.sizeBytes }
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
        for path in app.cachePaths {
            _ = DiskScanner.shared.cleanDirectoryContents(at: path)
        }
        showStatus("Очищен кэш \(app.name)")
        refreshFullScan()
    }
    
    public func cleanDevCache(item: DeveloperCacheItem) {
        if item.isProtected { return }
        if item.cleanedByEngine {
            care.clean(deep: true, only: ["derived_orphans", "derived_idle", "pif", "module_cache"])
            return
        }
        _ = DiskScanner.shared.cleanDirectoryContents(at: item.path)
        showStatus("Очищен \(item.name)")
        refreshFullScan()
    }
    
    public func cleanByPath(path: String, name: String) {
        _ = DiskScanner.shared.cleanDirectoryContents(at: path)
        showStatus("Очищен \(name)")
        refreshFullScan()
    }
    
    public func closeWebTab(tab: WebTabItem) {
        DiskScanner.shared.closeWebTab(tab: tab)
        showStatus("Закрыта вкладка \(tab.title)")
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 500_000_000)
            self?.refreshFullScan()
        }
    }
    
    public func terminateProcess(pid: Int32, name: String) {
        kill(pid, SIGTERM)
        showStatus("Завершен процесс \(name)")
        refreshFullScan()
    }
    
    public func purgeSystemMemory() {
        showStatus("Сброс неактивной памяти...")
        Task.detached(priority: .userInitiated) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/sbin/purge")
            try? proc.run()
            proc.waitUntilExit()
            
            await MainActor.run {
                self.showStatus("Сброс памяти выполнен")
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
