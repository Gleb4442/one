import SwiftUI
import AppKit

// Мост к движку автоуборки diskcare.py (Engine/ в репозитории, внутри
// DiskPulse.app — Contents/Resources/engine).
//
// DiskPulse сам ничего из Xcode/агентских каталогов не удаляет: решает и
// удаляет только diskcare.py — по белому списку, мимо живых сборок, сессий
// Claude и защищённых складов SPM. Здесь — чтение его статуса и запуск
// команд. Фоновый тик раз в 5 минут ставит launchd (schedule.sh), не DiskPulse:
// уборка идёт, даже когда DiskPulse закрыт.

public struct DiskCareStatus: Decodable, Sendable {
    public struct Activity: Decodable, Sendable {
        public let builds: Int
        public let booted_sims: Int
        public let live_jobs: Int
        public let claude_sessions: Int?
        public let swap_used_bytes: Int64?
        public let orphans: [Orphan]
    }
    public struct Orphan: Decodable, Sendable, Identifiable {
        public var id: Int { pid }
        public let pid: Int
        public let age_s: Int
        public let cmd: String
    }
    public struct Running: Decodable, Sendable {
        public let trigger: String?
        public let since_epoch: Double?
    }
    public struct Clean: Decodable, Sendable {
        public let ts: String
        public let trigger: String
        public let tier: String
        public let free_before: Int64?
        public let free_after: Int64?
        public let freed_estimate: Int64?
        public let by_sweep: [String: Int64]?
        public let killed: [Orphan]?
    }
    public struct Auto: Decodable, Sendable {
        public let installed: Bool
        public let notify: Bool
    }

    public let level: String
    public let headline: String
    public let free_bytes: Int64?
    public let rate_bytes_per_hour: Int64?
    public let eta_hours_to_critical: Double?
    public let activity: Activity
    public let advice: [String]
    public let note: String?
    public let running: Running?
    public let last_clean: Clean?
    public let history: [Clean]?
    public let auto: Auto
    public let updated_epoch: Double
}

private struct BusyReply: Decodable { let busy: Bool }

/// Где лежит движок и его файлы, и какие пути он держит под защитой.
public enum EngineConfig {
    /// DISKPULSE_ENGINE=<папка Engine> — для разработки; иначе движок внутри .app.
    public static let engineDir: String = {
        if let dir = ProcessInfo.processInfo.environment["DISKPULSE_ENGINE"], !dir.isEmpty { return dir }
        return Bundle.main.resourceURL?.appendingPathComponent("engine").path ?? ""
    }()

    public static let stateDir = NSHomeDirectory() + "/Library/Application Support/diskcare"

    /// Всегда защищённые склады + личные пути из config.json (protect, spm_store).
    public static func protectedPaths() -> [String] {
        var paths = [NSHomeDirectory() + "/Library/Caches/org.swift.swiftpm"]
        if let data = FileManager.default.contents(atPath: stateDir + "/config.json"),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            paths += (obj["protect"] as? [String]) ?? []
            if let store = obj["spm_store"] as? String { paths.append(store) }
        }
        return paths.map { URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath)
            .resolvingSymlinksInPath().standardized.path }
    }

    /// Сам путь, что-то внутри защищённого или что-то, что защищённое содержит.
    public static func isProtected(_ path: String) -> Bool {
        let real = URL(fileURLWithPath: path).resolvingSymlinksInPath().standardized.path
        return protectedPaths().contains { p in
            real == p || real.hasPrefix(p + "/") || p.hasPrefix(real + "/")
        }
    }
}

@MainActor
public final class DiskCareBridge: ObservableObject {
    @Published public private(set) var status: DiskCareStatus?
    @Published public private(set) var isCleaning = false
    @Published public private(set) var lastMessage: String?
    @Published public private(set) var engineMissing = false

    private var scriptsDir: String { EngineConfig.engineDir }
    private var script: String { "\(scriptsDir)/diskcare.py" }
    private var statusPath: String { "\(EngineConfig.stateDir)/status.json" }
    public var reportPath: String { "\(EngineConfig.stateDir)/report.md" }

    public static let sweepLabels: [String: String] = [
        "jobs_tmp": "tmp задач Claude",
        "derived_orphans": "сборки удалённых воркtree",
        "pif": "PIFCache",
        "module_cache": "ModuleCache",
        "docker": "остатки Docker",
        "coredevice_deltas": "дельты iPhone",
        "tool_caches": "кэши npm/VS Code",
        "pkg_prune": "brew/pnpm/uv",
        "derived_idle": "сборки неактивных воркtree",
        "sims": "симуляторы",
        "spm_dedupe": "дубли SPM",
        "worktree_caches": ".build/node_modules",
        "nsird": "NSIRD_*",
    ]

    private var pollTask: Task<Void, Never>?

    public init() {
        engineMissing = !FileManager.default.fileExists(atPath: script)
        loadFromDisk()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                // Файл пишет launchd-тик раз в 5 минут; во время чистки — чаще.
                let fast = self?.isBusy ?? false
                try? await Task.sleep(nanoseconds: fast ? 2_000_000_000 : 15_000_000_000)
                self?.loadFromDisk()
            }
        }
    }

    deinit { pollTask?.cancel() }

    /// Чистит прямо сейчас кто угодно: кнопка, launchd или хук сессии.
    public var isBusy: Bool {
        if isCleaning { return true }
        guard let r = status?.running, let since = r.since_epoch else { return false }
        return Date().timeIntervalSince1970 - since < 20 * 60
    }

    public func loadFromDisk() {
        guard let data = FileManager.default.contents(atPath: statusPath),
              let s = try? JSONDecoder().decode(DiskCareStatus.self, from: data) else { return }
        status = s
    }

    /// Свежий статус (ps + statfs, ~0,3 с) — при открытии панели.
    public func refresh() {
        guard !engineMissing, !isCleaning else { return }
        let script = self.script
        Task.detached(priority: .utility) {
            let out = Self.runPython([script, "status", "--json"])
            await MainActor.run { self.apply(out) }
        }
    }

    /// deep = true — ещё и сборки неактивных воркtree и симуляторы мёртвых задач.
    public func clean(deep: Bool = false, only: [String] = []) {
        guard !engineMissing, !isCleaning else { return }
        isCleaning = true
        lastMessage = nil
        var args = [script, "clean", "--trigger", "app", "--json"]
        if deep { args.append("--deep") }
        if !only.isEmpty { args += ["--only", only.joined(separator: ",")] }
        let before = status?.last_clean?.ts
        Task.detached(priority: .userInitiated) {
            let out = Self.runPython(args)
            await MainActor.run {
                self.isCleaning = false
                if let d = out, let busy = try? JSONDecoder().decode(BusyReply.self, from: d), busy.busy {
                    self.lastMessage = "Уже идёт автоуборка — дождись её"
                    self.loadFromDisk()
                    return
                }
                self.apply(out)
                guard let c = self.status?.last_clean, c.ts != before else {
                    self.lastMessage = "Не удалось запустить уборку"
                    return
                }
                self.lastMessage = Self.summary(c)
            }
        }
    }

    public func setAuto(_ on: Bool) {
        runSchedule([on ? "install" : "uninstall"])
    }

    public func setNotify(_ on: Bool) {
        runSchedule(["notify", on ? "on" : "off"])
    }

    public func copyReportForAgent() {
        guard let text = try? String(contentsOfFile: reportPath, encoding: .utf8) else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        lastMessage = "Отчёт скопирован — можно вставить агенту"
    }

    public static func summary(_ c: DiskCareStatus.Clean) -> String {
        let top = (c.by_sweep ?? [:]).sorted { $0.value > $1.value }.prefix(3)
            .map { "\(sweepLabels[$0.key] ?? $0.key) \(bytes($0.value))" }
        let freed = c.freed_estimate ?? 0
        if top.isEmpty && (c.killed ?? []).isEmpty { return "Мусора не нашлось — место занято живой работой" }
        var s = "Освобождено \(bytes(freed))"
        if !top.isEmpty { s += ": " + top.joined(separator: ", ") }
        if let k = c.killed, !k.isEmpty { s += "; завершено мёртвых процессов: \(k.count)" }
        return s
    }

    public static func bytes(_ b: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: b, countStyle: .file)
    }

    // MARK: - Процессы

    private func apply(_ out: Data?) {
        guard let d = out, let s = try? JSONDecoder().decode(DiskCareStatus.self, from: d) else {
            loadFromDisk()
            return
        }
        status = s
    }

    private func runSchedule(_ args: [String]) {
        let path = "\(scriptsDir)/schedule.sh"
        let script = self.script
        Task.detached(priority: .utility) {
            _ = Self.run("/bin/bash", [path] + args)
            let out = Self.runPython([script, "status", "--json"])
            await MainActor.run { self.apply(out) }
        }
    }

    nonisolated private static func runPython(_ args: [String]) -> Data? {
        run("/usr/bin/python3", args)
    }

    nonisolated private static func run(_ exe: String, _ args: [String]) -> Data? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe)
        p.arguments = args
        var env = ProcessInfo.processInfo.environment
        // Приложение из Finder получает урезанный PATH; движку нужны brew/xcrun/lsof.
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return data
    }
}
