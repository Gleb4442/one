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
    /// Read-only memory signal from the engine (absent in status files of older engines).
    public struct Memory: Decodable, Sendable {
        public struct Top: Decodable, Sendable {
            public let name: String
            public let rss_bytes: Int64
            public let active_work: Bool
        }
        public let level: String
        public let pressure: String?
        public let swap_used_bytes: Int64?
        public let swap_total_bytes: Int64?
        public let swap_rate_bytes_per_hour: Int64?
        public let headroom_bytes: Int64?
        public let eta_hours_to_swap_full: Double?
        public let top: [Top]?
    }
    public struct Orphan: Decodable, Sendable, Identifiable {
        public var id: Int { pid }
        public let pid: Int
        public let age_s: Int
        public let cmd: String
        public var identity: String? = nil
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
        public var freed_df: Int64? = nil
        public var completed_items: Int? = nil
        public var skipped: [String]? = nil
        public var failed: [String]? = nil
    }
    public struct Auto: Decodable, Sendable {
        public let installed: Bool
        public let notify: Bool
        public var deep: Bool? = nil
    }

    public let level: String
    public let headline: String
    public let free_bytes: Int64?
    public let rate_bytes_per_hour: Int64?
    public let eta_hours_to_critical: Double?
    public let activity: Activity
    public var memory: Memory? = nil
    public let advice: [String]
    public let note: String?
    public let running: Running?
    public let last_clean: Clean?
    public let history: [Clean]?
    public let auto: Auto
    public let updated_epoch: Double
}

private struct BusyReply: Decodable { let busy: Bool; let error: String? }

public struct CleanupPlan: Decodable, Sendable {
    public struct Item: Decodable, Sendable, Identifiable {
        public var id: String { sweep + "|" + (key ?? description) }
        public let sweep: String
        public let tier: String
        public let description: String
        public let bytes: Int64
        public let approximate: Bool
        public let rebuild: String
        /// Стабильный идентификатор пункта (путь, udid, команда); у старого движка его нет.
        public var key: String? = nil
    }
    public let id: String
    public let updated_epoch: Double
    public let deep: Bool
    public let safe_bytes: Int64
    public let deep_bytes: Int64
    public let items: [Item]
    public let skipped: [String]
    public let failed: [String]
    public var isFresh: Bool { (0...120).contains(Date().timeIntervalSince1970 - updated_epoch) }
}

/// Где лежит движок и его файлы, и какие пути он держит под защитой.
public enum EngineConfig {
    /// DISKPULSE_ENGINE=<папка Engine> — для разработки; иначе движок внутри .app.
    public static let engineDir: String = {
        if let dir = ProcessInfo.processInfo.environment["DISKPULSE_ENGINE"], !dir.isEmpty { return dir }
        return Bundle.main.resourceURL?.appendingPathComponent("engine").path ?? ""
    }()

    public static let stateDir = ProcessInfo.processInfo.environment["DISKCARE_STATE_DIR"] ??
        NSHomeDirectory() + "/Library/Application Support/diskcare"

    public static var notifyQueuePath: String {
        stateDir + "/notify-queue.json"
    }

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
    @Published public private(set) var plan: CleanupPlan?
    @Published public private(set) var isPlanning = false
    @Published public private(set) var planError: String?
    private var planGeneration = UUID()

    private var scriptsDir: String { EngineConfig.engineDir }
    private var script: String { "\(scriptsDir)/diskcare.py" }
    private var statusPath: String { "\(EngineConfig.stateDir)/status.json" }
    public var reportPath: String { "\(EngineConfig.stateDir)/report.md" }

    public static var sweepLabels: [String: String] { [
        "jobs_tmp": L("tmp задач Claude"),
        "derived_orphans": L("сборки удалённых воркtree"),
        "pif": "PIFCache",
        "module_cache": "ModuleCache",
        "docker": L("остатки Docker"),
        "coredevice_deltas": L("дельты iPhone"),
        "tool_caches": L("кэши npm/VS Code"),
        "pkg_prune": "brew/pnpm/uv",
        "derived_idle": L("сборки неактивных воркtree"),
        "sims": L("симуляторы"),
        "spm_dedupe": L("дубли SPM"),
        "worktree_caches": ".build/node_modules",
        "nsird": "NSIRD_*",
    ] }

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
            let out = try? Self.runPython([script, "status", "--json"])
            await MainActor.run { self.apply(out) }
        }
    }

    /// deep = true — ещё и сборки неактивных воркtree и симуляторы мёртвых задач.
    public func clean(deep: Bool = false, only: [String] = [], cachePaths: [String] = []) {
        guard !engineMissing, !isCleaning else { return }
        guard let plan, plan.isFresh else { lastMessage = L("Обновите план перед очисткой"); return }
        isCleaning = true
        lastMessage = nil
        var args = [script, "clean", "--trigger", "app", "--json"]
        if deep { args.append("--deep") }
        if !only.isEmpty { args += ["--only", only.joined(separator: ",")] }
        for path in cachePaths { args += ["--cache-path", path] }
        args += ["--plan-id", plan.id]
        Task.detached(priority: .userInitiated) {
            let out: Data
            do { out = try Self.runPython(args) }
            catch {
                await MainActor.run { self.isCleaning = false; self.lastMessage = error.localizedDescription }
                return
            }
            await MainActor.run {
                self.isCleaning = false
                if let busy = try? JSONDecoder().decode(BusyReply.self, from: out) {
                    self.lastMessage = busy.error ?? L("Уже идёт автоуборка — дождись её")
                    self.loadFromDisk()
                    return
                }
                guard let reply = try? JSONDecoder().decode(DiskCareStatus.self, from: out), let c = reply.last_clean else {
                    self.lastMessage = L("Не удалось запустить уборку")
                    return
                }
                self.status = reply
                self.lastMessage = Self.summary(c)
                self.resetPlan()
                DiskScanner.shared.invalidateFolderMeasurements()
            }
        }
    }

    public func preparePlan(deep: Bool = false, only: [String] = [], cachePaths: [String] = []) {
        let generation = UUID()
        planGeneration = generation
        plan = nil; planError = nil; isPlanning = true
        var args = [script, "plan", "--trigger", "app", "--json", "--budget", "40"]
        if deep { args.append("--deep") }
        if !only.isEmpty { args += ["--only", only.joined(separator: ",")] }
        for path in cachePaths { args += ["--cache-path", path] }
        Task.detached(priority: .utility) {
            do {
                let data = try Self.runPython(args, timeout: 75)
                let plan = try JSONDecoder().decode(CleanupPlan.self, from: data)
                await MainActor.run {
                    guard self.planGeneration == generation else { return }
                    self.plan = plan; self.isPlanning = false
                }
            } catch {
                await MainActor.run {
                    guard self.planGeneration == generation else { return }
                    self.planError = error.localizedDescription; self.isPlanning = false
                }
            }
        }
    }

    public func resetPlan() {
        planGeneration = UUID(); plan = nil; planError = nil; isPlanning = false
    }

    public func setAutoDeep(_ on: Bool) {
        let args = [script, "configure", "--auto-deep", on ? "on" : "off", "--json"]
        Task.detached(priority: .utility) {
            do {
                let data = try Self.runPython(args)
                await MainActor.run { self.apply(data) }
            } catch { await MainActor.run { self.lastMessage = error.localizedDescription } }
        }
    }

    public func terminate(_ orphan: DiskCareStatus.Orphan) {
        guard let identity = orphan.identity else { lastMessage = L("Обновите список процессов"); refresh(); return }
        let args = [script, "terminate", "--pid", String(orphan.pid), "--identity", identity, "--json"]
        Task.detached(priority: .utility) {
            do {
                _ = try Self.runPython(args)
                await MainActor.run { self.lastMessage = L("Сигнал завершения отправлен; процесс может ещё работать"); self.refresh() }
            } catch { await MainActor.run { self.lastMessage = error.localizedDescription } }
        }
    }

    public func openPlan() {
        guard let plan else { return }
        var lines = [L("План DiskPulse · оценка объёма, не гарантия освобождения"),
                     L("Срок подтверждения: 2 минуты"), ""]
        lines += plan.items.map { "≈" + Self.bytes($0.bytes) + " · " + $0.description + "\n  " + $0.rebuild }
        lines += ["", L("Пропущено / ошибки:")] + plan.skipped + plan.failed
        let url = URL(fileURLWithPath: EngineConfig.stateDir).appendingPathComponent("plan-preview.txt")
        do {
            try lines.joined(separator: "\n").write(to: url, atomically: true, encoding: .utf8)
            NSWorkspace.shared.open(url)
        } catch { lastMessage = L("Не удалось открыть список: ") + error.localizedDescription }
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
        lastMessage = L("Отчёт скопирован — можно вставить агенту")
    }

    nonisolated public static func summary(_ c: DiskCareStatus.Clean) -> String {
        var parts: [String] = []
        if let failures = c.failed, !failures.isEmpty { parts.append(L("Ошибок: \(failures.count)")) }
        if let skips = c.skipped, !skips.isEmpty { parts.append(L("Пропущено: \(skips.count)")) }
        if (c.completed_items ?? (c.by_sweep?.count ?? 0)) == 0 {
            parts.append((c.failed?.isEmpty == false) ? L("Нет завершённых пунктов; часть файлов могла быть удалена") : L("Подходящих объектов не удалено"))
        } else {
            parts.append(L("Удалено по оценке ≈") + bytes(c.freed_estimate ?? 0))
        }
        if let delta = c.freed_df {
            parts.append(L("Изменение свободного места: ") + (delta >= 0 ? "+" : "−") + bytes(abs(delta)))
        }
        return parts.joined(separator: "; ")
    }

    nonisolated public static func bytes(_ b: Int64) -> String {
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
            do {
                _ = try Self.run("/bin/bash", [path] + args)
                let out = try Self.runPython([script, "status", "--json"])
                await MainActor.run { self.apply(out) }
            } catch { await MainActor.run { self.lastMessage = error.localizedDescription } }
        }
    }

    nonisolated private static func runPython(_ args: [String], timeout: TimeInterval = 950) throws -> Data {
        try run("/usr/bin/python3", args, timeout: timeout)
    }

    nonisolated private static func run(_ exe: String, _ args: [String], timeout: TimeInterval = 950) throws -> Data {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe); p.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        let pipe = Pipe()
        p.standardOutput = pipe
        // stderr can fill its pipe; a local temporary file avoids deadlocks.
        let errorURL = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        FileManager.default.createFile(atPath: errorURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
        let errorFile = try FileHandle(forWritingTo: errorURL)
        defer { try? errorFile.close(); try? FileManager.default.removeItem(at: errorURL) }
        p.standardError = errorFile
        try p.run()
        let timeoutWork = DispatchWorkItem { if p.isRunning { p.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: timeoutWork)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit(); timeoutWork.cancel()
        guard p.terminationStatus == 0 else {
            let detail = (try? String(contentsOf: errorURL, encoding: .utf8)) ?? ""
            throw NSError(domain: "DiskPulse", code: Int(p.terminationStatus),
                          userInfo: [NSLocalizedDescriptionKey: detail.isEmpty ? L("Команда не завершилась успешно") : String(detail.suffix(500))])
        }
        return data
    }
}
