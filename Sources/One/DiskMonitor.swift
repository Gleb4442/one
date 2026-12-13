import SwiftUI
import AppKit

/// Единые пороги цвета и значка (раньше три копии чисел в health/statusColor/statusIcon).
/// Уровни движка (20 ГБ — «мало», 3 ГБ — авария) независимы: это только вид меню-бара.
public enum DiskThresholds {
    public static let okGB = 30.0
    public static let criticalGB = 15.0
}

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
    
    @Published public var dashboardVisible = false {
        didSet {
            if !dashboardVisible { cancelFullScan() }
            // «Сейчас пишут на диск» опрашивается только при открытой панели.
            care.setActiveTasksVisible(dashboardVisible)
        }
    }
    private var scanTask: Task<Void, Never>?
    private var scanGeneration = UUID()
    private var scanCancellation: ReadOnlyProcessCancellation?
    /// Вкладки браузера читает osascript (до 15 с на браузер): без явной просьбы — не чаще раза в 45 с.
    public static let tabsRefreshInterval: TimeInterval = 45
    private var lastTabsScan = Date.distantPast
    private var pollTask: Task<Void, Never>?
    private var memorySource: DispatchSourceMemoryPressure?
    private var lastMemoryCheck = Date.distantPast

    public init() {
        refreshQuickStats()
        startPolling()
        startMemoryWatch()
    }
    
    deinit {
        scanTask?.cancel()
        scanCancellation?.cancel()
        pollTask?.cancel()
        memorySource?.cancel()
    }

    // MARK: - Оперативная память
    // launchd-тик раз в 5 минут слишком медленный: давление растёт за секунды.
    // Система сама сообщает о предупреждении и критике; между событиями — лёгкий
    // sysctl раз в 15 с. На тревогу — проверка движком не чаще раза в минуту.

    /// Не чаще: движок зовёт ps и top (~0,5 с).
    public static let memoryDebounce: TimeInterval = 60
    /// Проверять заранее, когда свободной памяти меньше (kern.memorystatus_level).
    nonisolated public static let memoryEarlyPercent = 20

    private func startMemoryWatch() {
        let source = DispatchSource.makeMemoryPressureSource(eventMask: [.warning, .critical], queue: .main)
        source.setEventHandler { [weak self] in
            MainActor.assumeIsolated { self?.memoryAlarm() }
        }
        source.resume()
        memorySource = source
    }

    /// Нужна ли проверка движком по лёгкому замеру: 1 норма, 2 предупреждение, 4 критично.
    nonisolated public static func memoryNeedsCheck(pressureLevel: Int?, freePercent: Int?) -> Bool {
        if let level = pressureLevel, level >= 2 { return true }
        if let free = freePercent, free <= memoryEarlyPercent { return true }
        return false
    }

    /// (уровень давления, свободно %) из sysctl — без процессов и прав.
    nonisolated public static func memoryProbe() -> (Int?, Int?) {
        func read(_ name: String) -> Int? {
            var value: Int32 = 0
            var size = MemoryLayout<Int32>.size
            return sysctlbyname(name, &value, &size, nil, 0) == 0 ? Int(value) : nil
        }
        return (read("kern.memorystatus_vm_pressure_level"), read("kern.memorystatus_level"))
    }

    /// И системное событие, и опрос идут через один дебаунс.
    private func memoryAlarm() {
        let now = Date()
        guard now.timeIntervalSince(lastMemoryCheck) >= Self.memoryDebounce else { return }
        lastMemoryCheck = now
        care.checkMemory()
    }

    private func pollMemory(counter: Int) {
        if counter % 5 == 0 {   // ≈15 с
            let (level, free) = Self.memoryProbe()
            if Self.memoryNeedsCheck(pressureLevel: level, freePercent: free) { memoryAlarm(); return }
        }
        // Панель открыта — строка «Память» свежая раз в минуту.
        if dashboardVisible && counter % 20 == 0 { memoryAlarm() }
    }
    
    private func startPolling() {
        pollTask = Task { [weak self] in
            var counter = 0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 3_000_000_000) // 3 seconds
                guard !Task.isCancelled, let self = self else { break }
                counter += 1
                // Keep the fast path while visible or at critically low space.
                // Hidden dashboards refresh on the same cadence as the memory probe.
                if self.dashboardVisible || self.diskInfo.freeBytes < 8 * 1024 * 1024 * 1024 || counter % 5 == 0 {
                    self.refreshQuickStats()
                }
                // Deliver queued messages promptly, but refresh the idle heartbeat
                // every 15 seconds (the engine considers it fresh for 30).
                if counter % 5 == 0 || FileManager.default.fileExists(atPath: EngineConfig.notifyQueuePath) {
                    PulseNotificationManager.shared.drainQueue()
                }
                self.pollMemory(counter: counter)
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
    
    public func refreshFullScan(forceTabs: Bool = false) {
        guard !isScanning else { return }
        isScanning = true
        let reuseTabs = !forceTabs && Date().timeIntervalSince(lastTabsScan) < Self.tabsRefreshInterval
        let cachedTabs = webTabs
        
        let generation = UUID()
        scanGeneration = generation
        let cancellation = ReadOnlyProcessCancellation()
        scanCancellation = cancellation
        scanTask = Task.detached(priority: .userInitiated) { [weak self] in
            guard !Task.isCancelled else { return }
            let appsList = DiskScanner.shared.scanApps()
            guard !Task.isCancelled else { return }
            let tabsList = reuseTabs ? cachedTabs : DiskScanner.shared.scanWebTabs(cancellation: cancellation)
            guard !Task.isCancelled else { return }
            let devList = DiskScanner.shared.scanDeveloperCaches()
            guard !Task.isCancelled else { return }
            let procsList = DiskScanner.shared.scanTopHeavyProcesses()
            let disk = DiskScanner.shared.getDiskInfo()
            let swap = DiskScanner.shared.getSwapInfo()

            guard !Task.isCancelled else { return }
            await MainActor.run { [weak self] in
                guard let self, self.scanGeneration == generation else { return }
                self.scanTask = nil
                self.scanCancellation = nil
                self.diskInfo = disk
                self.swapInfo = swap
                self.apps = appsList
                self.webTabs = tabsList
                if !reuseTabs { self.lastTabsScan = Date() }
                self.devCaches = devList
                self.topProcesses = procsList
                self.isScanning = false
                self.lastRefreshed = Date()
            }
        }
    }
    
    public func cancelFullScan() {
        scanGeneration = UUID()
        scanTask?.cancel(); scanTask = nil
        scanCancellation?.cancel(); scanCancellation = nil
        isScanning = false
    }

    // MARK: - Health & Benchmarks
    public var health: DiskHealthInfo {
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        if diskInfo.totalBytes == 0 {
            return DiskHealthInfo(title: L("Нет данных о диске"), subtitle: L("Не удалось прочитать ёмкость тома. Повторите обновление."), color: .secondary, icon: "questionmark.circle", freeGB: 0)
        } else if freeGB >= DiskThresholds.okGB {
            return DiskHealthInfo(
                title: L("Диск в порядке"),
                subtitle: L("Свободно достаточно места для обычной работы."),
                color: .green,
                icon: "checkmark.circle.fill",
                freeGB: freeGB
            )
        } else if freeGB >= DiskThresholds.criticalGB {
            return DiskHealthInfo(
                title: L("Память поджимает"),
                subtitle: L("Запас места уменьшается. Для крупных сборок потребуется больше."),
                color: .orange,
                icon: "exclamationmark.triangle.fill",
                freeGB: freeGB
            )
        } else {
            return DiskHealthInfo(
                title: L("Критически мало места!"),
                subtitle: L("Запас мал. Проверьте план очистки и текущие сборки."),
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
        safeReclaimableBytes.map { "≈" + DiskCareBridge.bytes($0) } ?? L("Нужен свежий план")
    }

    // MARK: - Safe 1-Click Clean All
    // Раньше здесь стиралось содержимое всего DerivedData, складов SPM и медиа
    // Telegram — в том числе под идущими сборками параллельных сессий. Теперь
    // это делает diskcare.py по белому списку.
    public func cleanAllSafe(deep: Bool = false, selection: CleanupPlan.Selection) {
        care.clean(deep: deep, selection: selection)
    }
    
    // MARK: - Menu Bar Visuals
    public var statusTitle: String {
        guard diskInfo.totalBytes > 0 else { return "Disk" }
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        return String(format: "%.1f GB", freeGB)
    }
    
    public var statusColor: Color {
        let freeGB = Double(diskInfo.freeBytes) / (1024 * 1024 * 1024)
        if freeGB < DiskThresholds.criticalGB {
            return .red
        } else if freeGB < DiskThresholds.okGB {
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
        if freeGB < DiskThresholds.criticalGB || ["refilling", "critical"].contains(care.status?.level ?? "") {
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
    
    public func cleanAppCache(app: AppResourceItem, selection: CleanupPlan.Selection) {
        let paths = supportedCachePaths(app.cachePaths)
        guard !paths.isEmpty else { showStatus(L("Очистка через настройки приложения")); return }
        care.clean(cachePaths: paths, selection: selection)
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

    public func cleanDevCache(item: DeveloperCacheItem, selection: CleanupPlan.Selection) {
        guard !item.isProtected else { return }
        if item.cleanedByEngine {
            care.clean(only: ["derived_orphans", "pif", "module_cache"], selection: selection)
        } else if DiskScanner.isCleanableCache(item.path) {
            care.clean(cachePaths: [item.path], selection: selection)
        } else if item.path == NSHomeDirectory() + "/.npm" {
            care.clean(only: ["tool_caches"], selection: selection)
        } else { showStatus(L("Этот каталог доступен только для просмотра")) }
    }

    public func closeWebTab(tab: WebTabItem) {
        Task.detached(priority: .utility) {
            let closed = DiskScanner.shared.closeWebTab(tab: tab)
            await MainActor.run {
                self.showStatus(closed ? L("Закрыта вкладка \(tab.title)") : L("Вкладка изменилась, неоднозначна или браузер не ответил"))
                self.refreshFullScan(forceTabs: true)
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
