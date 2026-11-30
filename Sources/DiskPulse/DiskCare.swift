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
    /// Which working directories grew the most between two engine measurements (read-only).
    public struct Attribution: Decodable, Sendable {
        public struct Grower: Decodable, Sendable {
            public let label: String
            public let category: String
            public let delta_bytes: Int64
            public let size_bytes: Int64
        }
        public let since_s: Int
        public let top: [Grower]
    }
    public struct Pins: Decodable, Sendable {
        public let paths: [String]
        public let jobs: [String]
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
        public var notify_build_ready: Bool? = nil
        public var deep: Bool? = nil
        public var configured: Bool? = nil
        public var idle_build_cache: Bool? = nil
        public var pressure_loaded: Bool? = nil
        public var pressure_fresh: Bool? = nil
        public var pressure_active_policy: Bool? = nil
    }

    public let level: String
    public let headline: String
    public let free_bytes: Int64?
    public var total_bytes: Int64? = nil
    public let rate_bytes_per_hour: Int64?
    public let eta_hours_to_critical: Double?
    public let activity: Activity
    public var attribution: Attribution? = nil
    public var pins: Pins? = nil
    public let advice: [String]
    public let note: String?
    public let running: Running?
    public let last_clean: Clean?
    public let history: [Clean]?
    public let auto: Auto
    public let updated_epoch: Double
    /// Оперативная память (`diskcare.py memory`); в status.json старых версий её нет.
    public var memory: MemoryStatus? = nil
    /// Сводка кризиса места (heuristics.crisis_explain): есть, только пока места мало и оно тает.
    public var crisis_explain: CrisisExplain? = nil
    /// Очередь сборок: что стоит на паузе, почему и когда продолжится.
    public var throttle: ThrottleStatus? = nil
    /// «Куда ушло место»: пять слоёв диска (движок пересчитывает в фоне раз в несколько часов).
    /// Обёртка не роняет весь статус, если формат этого ключа неожиданный.
    public var layers: Lenient<DiskLayers>? = nil
    /// Сколько ещё сборок Xcode поместится над запасом ARM (считается каждый тик, без du).
    public var build_capacity: Lenient<BuildCapacity>? = nil
}

/// Ключ, который не должен ронять разбор всего status.json: неразборчивое значение — просто nil.
public struct Lenient<T: Decodable & Sendable>: Decodable, Sendable {
    public let value: T?
    public init(from decoder: Decoder) throws { value = try? T(from: decoder) }
    public init(_ value: T?) { self.value = value }
}

/// `layers` в status.json: место по слоям, упорядоченным по цене удаления.
public struct DiskLayers: Decodable, Sendable, Equatable {
    public struct Place: Decodable, Sendable, Identifiable, Equatable {
        public var id: String { path ?? label }
        public let label: String
        public var path: String? = nil
        public let bytes: Int64
        /// building / queued / idle / live
        public var state: String? = nil
        public var idle_s: Double? = nil
        public var unpushed: Int? = nil
    }
    public struct Layer: Decodable, Sendable, Identifiable, Equatable {
        public let id: String
        public let bytes: Int64
        public var places: [Place]? = nil
        public var count: Int? = nil
    }
    public var updated_epoch: Double? = nil
    public var complete: Bool? = nil
    public var total_bytes: Int64? = nil
    public var used_bytes: Int64? = nil
    public var free_bytes: Int64? = nil
    public let layers: [Layer]
}

/// `build_capacity` в status.json: запас ARM, сколько нужно одной сборке и сколько их поместится.
public struct BuildCapacity: Decodable, Sendable, Equatable {
    public let free_bytes: Int64
    public let floor_bytes: Int64
    public let need_bytes: Int64
    public let fits: Int
    public var queued: Int? = nil
}

/// Секция `crisis_explain` в status.json: текст движка по-русски, по строке на факт.
public struct CrisisExplain: Decodable, Sendable {
    public let headline: String
    public let lines: [String]
    /// С какого времени длится эпизод: по нему окно «Что удалить» открывается само один раз.
    public var since: Double? = nil
    /// heuristics.space_checklist = on: при кризисе показать окно «Что удалить» само.
    public var space_checklist: Bool? = nil
}

/// `diskcare.py space-options --json`: одно окно всех способов освободить место прямо сейчас.
/// Тексты строк пишет движок по-русски; удаляет только `space-apply` по отмеченным id.
public struct SpaceOptions: Decodable, Sendable, Equatable {
    public struct Item: Decodable, Sendable, Identifiable, Equatable {
        public let id: String
        public let kind: String
        public let title: String
        public let bytes: Int64
        public let explain: String
        public let lost: String
        /// rebuild / redownload / pause / ask / gone.
        public let safety: String
    }
    public let header: String
    public let plan_id: String
    public let free_bytes: Int64?
    public var need_bytes: Int64? = nil
    public let items: [Item]
    public var footer: String? = nil
    public var manual: [String]? = nil
    public let updated_epoch: Double
}

/// `diskcare.py space-apply --ids … --json`: по каждой отмеченной строке — сделано или почему нет.
public struct SpaceApplyReport: Decodable, Sendable, Equatable {
    public struct Row: Decodable, Sendable, Identifiable, Equatable {
        public let id: String
        public let title: String
        public let ok: Bool
        public let freed: Int64
        public let reason: String?
    }
    public let ok: Bool
    public let results: [Row]
    public let free_before: Int64?
    public let free_after: Int64?
    public let freed: Int64
}

/// Секция `throttle` в status.json (только то, что показывает DiskPulse).
public struct ThrottleStatus: Decodable, Sendable {
    public struct Paused: Decodable, Sendable, Identifiable {
        public var id: Int { pid }
        public let pid: Int
        public var name: String? = nil
        public var text: String? = nil
    }
    public var paused: [Paused]? = nil
}

/// Секция `memory` в status.json: уровень, своп, прогноз, кто ест память.
public struct MemoryStatus: Decodable, Sendable {
    public struct Consumer: Decodable, Sendable, Identifiable {
        public var id: String { name + kind }
        public let name: String
        public let kind: String
        public let bytes: Int64
        public let count: Int
        public let can_close: Bool
        public let how: String?
        public let hint: String?
    }
    public struct Action: Decodable, Sendable {
        public let ts: Double
        public let what: String
        public let bytes: Int64?
        public let auto: Bool?
    }
    /// ok / tight / pressure / critical.
    public let level: String
    public let headline: String
    public let updated_epoch: Double
    public var pressure: Int? = nil
    public var free_percent: Int? = nil
    public var swap_used_bytes: Int64? = nil
    public var swap_total_bytes: Int64? = nil
    public var total_bytes: Int64? = nil
    public var disk_free_bytes: Int64? = nil
    public var eta_minutes: Double? = nil
    public var eta_reason: String? = nil
    public var top: [Consumer]? = nil
    public var actions: [Action]? = nil
    public var advice: [String]? = nil

    public var needsAttention: Bool { level == "pressure" || level == "critical" }
}

private struct BusyReply: Decodable { let busy: Bool; let error: String? }

/// Вопрос движка человеку: «удалить или оставить?» (decisions.json).
public struct DiskDecision: Decodable, Sendable, Identifiable, Equatable {
    public let id: String
    public let sweep: String
    public let path: String
    public let short: String
    public let bytes: Int64
    public let idle_s: Int
    public let title: String
    public let explain: String
    public let safe: String
    public let expires: Double
    public var session_title: String? = nil
    /// Глагол кнопки согласия: «Закрыть», «Выключить», «Остановить»; нет — «Удалить».
    public var verb: String? = nil

    /// Вопрос о памяти: согласие закрывает программу или выключает устройство, а не удаляет файлы.
    public var isMemory: Bool { sweep.hasPrefix("mem_") }

    /// Пауза или продолжение сборки: согласие шлёт SIGSTOP/SIGCONT через очередь движка, файлы не трогаются.
    public var isBuild: Bool { sweep.hasPrefix("build_") }

    public var isFresh: Bool { expires > Date().timeIntervalSince1970 }
}

private struct DecisionsFile: Decodable { let pending: [DiskDecision]? }

/// Сессия агента из `diskcare.py sessions --json` (sessions.json): задача Claude,
/// воркtree Claude/Codex, артефакты треда Codex или ничья папка в /private/tmp.
public struct AgentSession: Decodable, Sendable, Identifiable, Equatable {
    public struct Part: Decodable, Sendable, Equatable {
        public let path: String
        /// cache — пересобираемый кэш, data — данные, worktree — воркtree целиком.
        public let cat: String
        public let bytes: Int64
        /// rebuild / full / partial / none / git — что останется в бэкапе.
        public let copy: String
    }
    public struct Checks: Decodable, Sendable, Equatable {
        /// ok / bad / unknown / na
        public let procs: String
        public let clean: String
        public let pushed: String
    }
    public struct Blocker: Decodable, Sendable, Equatable {
        public let code: String
        public let text: String
        public var n: Int? = nil
        public var state: String? = nil
        public var github: Bool? = nil
    }
    public struct Git: Decodable, Sendable, Equatable {
        public var github: Bool? = nil
        public var branch: String? = nil
    }
    /// Что это была за работа: заголовок сессии, первый запрос (задача), последний
    /// запрос или статус, коммиты ветки сверх main. Пустые поля — движок не нашёл.
    public struct Context: Decodable, Sendable, Equatable {
        public var title: String? = nil
        public var task: String? = nil
        public var last: String? = nil
        public var commits: [String]? = nil
        /// Коммитов ветки сверх main: 0 — своих нет, nil — не проверено.
        public var own_commits: Int? = nil
        /// Незакоммиченные файлы (имена, до трёх).
        public var changed: [String]? = nil
        /// Своей сессии нет — воркtree вела общая сессия с этим заголовком.
        public var parent: String? = nil
        /// Когда создан воркtree (epoch).
        public var started: Double? = nil
    }
    public let id: String
    public let kind: String
    public let agent: String
    /// claude / codex / antigravity / … ; "" — чья, неизвестно. Старые файлы — без поля.
    public var agent_id: String? = nil
    public let name: String
    public var title: String? = nil
    public var project: String? = nil
    public let root: String
    public let size: Int64
    public var idle_s: Int? = nil
    public let parts: [Part]
    public let checks: Checks
    public let blockers: [Blocker]
    public var git: Git? = nil
    public var context: Context? = nil
    public var cache_bytes: Int64? = nil
    public var whole_bytes: Int64? = nil
    public var can_cache: Bool? = nil
    public var can_whole: Bool? = nil
    public var offered: Bool? = nil
    public var inactive: Bool? = nil
    public var pinned: Bool? = nil
    public var freeable: Int64? = nil
    public var fingerprint: String? = nil
    public var whole_reason: String? = nil
    /// Видна в окне (у предложенных совпадает с offered).
    public var listed: Bool? = nil
    /// Только просмотр: сессию другого агента движок показывает, но не удаляет.
    public var view_only: Bool? = nil

    public var isOffered: Bool { offered ?? false }
    public var isListed: Bool { isOffered || (listed ?? false) }
    public var isViewOnly: Bool { view_only ?? false }
    /// Ключ агента для деления сессий: agent_id движка, для старых файлов — по подписи.
    public var agentKey: String { agent_id ?? ["Claude": "claude", "Codex": "codex"][agent] ?? "" }
    public var canCache: Bool { can_cache ?? false }
    public var canWhole: Bool { can_whole ?? false }
}

public struct SessionsReport: Decodable, Sendable, Equatable {
    public struct Backups: Decodable, Sendable, Equatable {
        public let bytes: Int64
        public let count: Int
        public let days: Double
        public let manual_bytes: Int64?
    }
    public var scan_id: String? = nil
    public let updated_epoch: Double
    public let idle_hours: Double
    public var sessions: [AgentSession]
    public let offered_bytes: Int64
    public var backups: Backups? = nil

    /// Что можно почистить: предложенные сессии, крупные первыми (счётчик раздела).
    public var offered: [AgentSession] { sessions.filter(\.isOffered) }
    /// Что показать в разделе: предложенные + «только просмотр» других агентов.
    public var shown: [AgentSession] { sessions.filter(\.isListed) }
}

/// Ответ `diskcare.py session …`.
public struct SessionReply: Decodable, Sendable {
    public let ok: Bool
    public var freed: Int64? = nil
    public var reason: String? = nil
    public var backups: [String]? = nil
    public var kept: String? = nil
    public var pinned: String? = nil
    /// id "all" + whole: сколько сессий удалено целиком.
    public var removed: Int? = nil
}

public struct DecisionReply: Decodable, Sendable {
    public let ok: Bool
    public let freed: Int64?
    public let reason: String?
    public let kept: String?
}

public struct CleanupPlan: Decodable, Sendable {
    public struct Selection {
        let planID: String
        let indices: Set<Int>
    }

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
    /// Решения, которых движок ждёт от человека; новые показывает DecisionPresenter.
    @Published public private(set) var decisions: [DiskDecision] = []
    /// Сессии агентов (sessions.json): что из завершённого можно убрать.
    @Published public private(set) var sessions: SessionsReport?
    @Published public private(set) var isScanningSessions = false
    /// Просьба открыть панель на разделе «Сессии» (меню приложения); панель сбрасывает флаг.
    @Published public var sessionsOpen = false
    /// Подключены ли агенты (Claude Code, Codex) к менеджеру ресурсов ARM (`arm.py agents`).
    @Published public private(set) var agents: AgentsStatus?
    /// «Сейчас пишут на диск»: последний хороший снимок `arm.py active --json`.
    /// nil — снимка ещё не было (или движок старый, без `active`): раздела нет.
    @Published public private(set) var activeTasks: ActiveSnapshot?
    /// Задачи, над которыми сейчас выполняется действие человека (пауза, продолжение, вперёд).
    @Published public private(set) var activeTaskBusy: Set<String> = []
    /// Окно «Что удалить»: список способов освободить место, идёт ли поиск или исполнение, итог.
    @Published public var spaceChecklistOpen = false
    @Published public private(set) var spaceOptions: SpaceOptions?
    @Published public private(set) var spaceReport: SpaceApplyReport?
    @Published public private(set) var isLoadingSpace = false
    @Published public private(set) var isApplyingSpace = false
    @Published public private(set) var spaceError: String?
    /// Эпизод кризиса, для которого окно уже открывалось само: второй раз не навязываем.
    private var planGeneration = UUID()
    private var planCancellation: ReadOnlyProcessCancellation?
    private struct PlanRequest { let deep: Bool; let only: [String]; let cachePaths: [String] }
    private var planRequest: PlanRequest?

    private var scriptsDir: String { EngineConfig.engineDir }
    private var script: String { "\(scriptsDir)/diskcare.py" }
    private var armScript: String { "\(scriptsDir)/arm.py" }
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
        "sign_clones": L("копии приложений (подпись)"),
        "tmp_builds": L("сборки в /private/tmp"),
        "tmp_ask": L("временные папки (с согласия)"),
        "caches_ask": L("кэши приложений (с согласия)"),
        "jobs_tmp_ask": L("файлы задач, к которым можно вернуться (с согласия)"),
        "app_support_caches": L("кэши закрытых программ"),
        "updater_leftovers": L("остатки автообновлений"),
        "old_logs": L("старые логи"),
        "sim_logs": L("журналы симуляторов"),
        "firmware": L("прошивки и символы устройств"),
        "downloads_ask": L("установщики в Загрузках (с согласия)"),
        "iphone_backups_ask": L("бэкапы iPhone (с согласия)"),
        "ai_models_ask": L("модели ИИ (с согласия)"),
    ] }

    private var pollTask: Task<Void, Never>?
    private var memoryCheckRunning = false
    private var diskSnapshot = EngineStateSnapshot()
    private(set) var diskReadGeneration = UUID()
    private var diskReadRunning = false

    public init() {
        engineMissing = !FileManager.default.fileExists(atPath: script)
        loadFromDisk()
        refreshAgents()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                // Файл пишет launchd-тик раз в 5 минут; во время чистки — чаще.
                let fast = self?.isBusy ?? false
                try? await Task.sleep(nanoseconds: fast ? 2_000_000_000 : 15_000_000_000)
                guard !Task.isCancelled else { break }
                await self?.pollFromDisk()
            }
        }
    }

    deinit { pollTask?.cancel(); planCancellation?.cancel() }

    /// Чистит прямо сейчас кто угодно: кнопка, launchd или хук сессии.
    public var isBusy: Bool {
        if isCleaning { return true }
        guard let r = status?.running, let since = r.since_epoch else { return false }
        return Date().timeIntervalSince1970 - since < 20 * 60
    }

    public func loadFromDisk() {
        diskReadGeneration = UUID()
        var snapshot = diskSnapshot
        snapshot.read(directory: EngineConfig.stateDir)
        applySnapshot(snapshot)
        PulseNotificationManager.shared.drainQueue()
    }

    /// Найти всё, что можно освободить (только читает: du, lsof, ps, docker system df). До пары минут.
    public func loadSpaceOptions() {
        guard !engineMissing, !isLoadingSpace, !isApplyingSpace else { return }
        isLoadingSpace = true
        spaceOptions = nil
        spaceError = nil
        spaceReport = nil
        let args = [script, "space-options", "--json"]
        Task.detached(priority: .userInitiated) {
            do {
                let data = try Self.runPython(args, timeout: 300)
                let options = try JSONDecoder().decode(SpaceOptions.self, from: data)
                await MainActor.run { self.spaceOptions = options; self.isLoadingSpace = false }
            } catch {
                await MainActor.run { self.spaceError = error.localizedDescription; self.isLoadingSpace = false }
            }
        }
    }

    /// Исполнить отмеченное: движок перепроверяет каждую строку прямо перед действием.
    public func applySpace(ids: [String]) {
        guard !engineMissing, !isApplyingSpace, !isLoadingSpace, !ids.isEmpty,
              let spaceOptions else { return }
        isApplyingSpace = true
        spaceError = nil
        let args = [script, "space-apply", "--ids", ids.joined(separator: ","),
                    "--plan-id", spaceOptions.plan_id, "--json"]
        Task.detached(priority: .userInitiated) {
            do {
                let data = try Self.runPython(args, timeout: 1200)
                let report = try JSONDecoder().decode(SpaceApplyReport.self, from: data)
                await MainActor.run {
                    self.spaceReport = report
                    self.isApplyingSpace = false
                    if report.ok { DiskScanner.shared.invalidateFolderMeasurements() }
                    self.loadFromDisk()
                }
            } catch {
                await MainActor.run { self.spaceError = error.localizedDescription; self.isApplyingSpace = false }
            }
        }
    }

    public func closeSpaceChecklist() {
        spaceChecklistOpen = false
        spaceReport = nil
        spaceError = nil
    }

    /// Regular polling does all file reads, decoding and label discovery off the main actor.
    private func pollFromDisk() async {
        guard !diskReadRunning else { return }
        diskReadRunning = true
        defer { diskReadRunning = false }
        let generation = diskReadGeneration
        let previous = diskSnapshot
        let directory = EngineConfig.stateDir
        let snapshot = await Task.detached(priority: .utility) {
            var next = previous
            next.read(directory: directory, titleRefreshInterval: 60)
            return next
        }.value
        guard !Task.isCancelled else { return }
        applyPolledSnapshot(snapshot, generation: generation)
    }

    func applyPolledSnapshot(_ snapshot: EngineStateSnapshot, generation: UUID) {
        guard generation == diskReadGeneration else { return }
        applySnapshot(snapshot)
    }

    private func applySnapshot(_ snapshot: EngineStateSnapshot) {
        if snapshot.statusData != diskSnapshot.statusData { status = snapshot.status }
        if snapshot.sessions != sessions { sessions = snapshot.sessions }
        if snapshot.decisions != decisions { decisions = snapshot.decisions }
        diskSnapshot = snapshot
    }

    public func loadSessions() { loadFromDisk() }

    /// Пройти сессии заново (только читает: du, git, lsof). До пары минут на холодном диске.
    public func scanSessions() {
        guard !engineMissing, !isScanningSessions else { return }
        isScanningSessions = true
        let args = [script, "sessions", "--scan", "--json"]
        Task.detached(priority: .userInitiated) {
            let data = try? Self.runPython(args, timeout: 400)
            let report = data.flatMap { try? JSONDecoder().decode(SessionsReport.self, from: $0) }
            await MainActor.run {
                self.isScanningSessions = false
                if let report { self.diskReadGeneration = UUID(); self.sessions = report } else { self.loadSessions() }
            }
        }
    }

    /// cache / whole / keep / pin для сессии (или id "all" — кэш у всех, целиком — у агента). Движок
    /// проверяет всё заново, делает бэкап и удаляет только показанное (отпечаток token).
    public func sessionAction(_ id: String, action: String, token: String, agent: String? = nil,
                              done: @escaping @MainActor (SessionReply) -> Void) {
        guard !engineMissing else { done(SessionReply(ok: false, reason: "Движок не найден")); return }
        var args = [script, "session", "--id", id, "--action", action, "--token", token, "--approve", "--json"]
        if let agent { args += ["--agent", agent] }   // id "all": только сессии этого агента
        Task.detached(priority: .userInitiated) {
            let reply: SessionReply
            do {
                let out = try Self.runPython(args, timeout: 900)
                reply = (try? JSONDecoder().decode(SessionReply.self, from: out))
                    ?? SessionReply(ok: false, reason: "Движок ответил непонятно")
            } catch {
                reply = SessionReply(ok: false, reason: error.localizedDescription)
            }
            await MainActor.run {
                self.loadSessions()
                if reply.ok, action == "cache" || action == "whole" { DiskScanner.shared.invalidateFolderMeasurements() }
                done(reply)
            }
        }
    }

    /// Ответ на вопрос движка. Удаление движок перепроверяет целиком (кто держит,
    /// свежие записи, тот же объект) и пишет в журнал «подтверждено человеком».
    public func answer(_ decision: DiskDecision, delete: Bool,
                       done: @escaping @MainActor (DecisionReply) -> Void) {
        guard !engineMissing else {
            done(DecisionReply(ok: false, freed: nil, reason: "Движок не найден", kept: nil)); return
        }
        let args = [script, "decide", "--id", decision.id, delete ? "--approve" : "--decline"]
        Task.detached(priority: .userInitiated) {
            let reply: DecisionReply
            do {
                let out = try Self.runPython(args, timeout: 420)
                reply = (try? JSONDecoder().decode(DecisionReply.self, from: out))
                    ?? DecisionReply(ok: false, freed: nil, reason: "Движок ответил непонятно", kept: nil)
            } catch {
                reply = DecisionReply(ok: false, freed: nil, reason: error.localizedDescription, kept: nil)
            }
            await MainActor.run {
                self.loadFromDisk()
                if delete, reply.ok { DiskScanner.shared.invalidateFolderMeasurements() }
                done(reply)
            }
        }
    }

    /// Свежий статус (ps + statfs, ~0,3 с) — при открытии панели.
    public func refresh() {
        refreshAgents()
        guard !engineMissing, !isCleaning else { return }
        let script = self.script
        Task.detached(priority: .utility) {
            let out = try? Self.runPython([script, "status", "--json"])
            await MainActor.run { self.apply(out) }
        }
    }

    /// Состояние подключения агентов: читает только их файлы настроек, ~40 мс.
    public func refreshAgents() {
        let arm = armScript
        guard FileManager.default.fileExists(atPath: arm) else { return }
        Task.detached(priority: .utility) {
            let data = try? Self.runPython([arm, "agents", "--json"], timeout: 20)
            let decoded = data.flatMap { try? JSONDecoder().decode(AgentsStatus.self, from: $0) }
            await MainActor.run { if let decoded, decoded != self.agents { self.agents = decoded } }
        }
    }

    /// Снимки вида (DISKPULSE_SNAPSHOT): то же, но сразу, без фоновой задачи.
    public func refreshAgentsNow() {
        guard FileManager.default.fileExists(atPath: armScript),
              let data = try? Self.runPython([armScript, "agents", "--json"], timeout: 20) else { return }
        agents = try? JSONDecoder().decode(AgentsStatus.self, from: data)
    }

    // MARK: - Сейчас пишут на диск (arm.py active / task)

    private lazy var activePoller: ActiveTasksPoller = {
        let arm = self.armScript
        let fixture = ActiveTasksFixture.path()
        return ActiveTasksPoller(
            fetch: { await Task.detached(priority: .utility) { Self.readActive(arm: arm, fixture: fixture) }.value },
            apply: { [weak self] snapshot in self?.applyActive(snapshot) })
    }()

    /// Опрос раз в 2 с, только пока панель открыта (DiskMonitor.dashboardVisible).
    public func setActiveTasksVisible(_ visible: Bool) {
        activePoller.setVisible(visible)
    }

    public var isPollingActiveTasks: Bool { activePoller.isRunning }

    func applyActive(_ snapshot: ActiveSnapshot) {
        if snapshot != activeTasks { activeTasks = snapshot }
    }

    /// Снимки вида (DISKPULSE_SNAPSHOT): снимок сразу, без фоновой задачи.
    public func loadActiveTasksNow() {
        if let snapshot = Self.readActive(arm: armScript, fixture: ActiveTasksFixture.path()) {
            activeTasks = snapshot
        }
    }

    /// Образец из файла (режим снимков, отладка) или `arm.py active --json` (~0,3 с, кэш движка 2 с).
    nonisolated static func readActive(arm: String, fixture: String?) -> ActiveSnapshot? {
        if let fixture {
            return FileManager.default.contents(atPath: fixture).flatMap(ActiveSnapshot.decode)
        }
        guard FileManager.default.fileExists(atPath: arm),
              let data = try? runPython([arm, "active", "--json"], timeout: 5) else { return nil }
        return ActiveSnapshot.decode(data)
    }

    /// Пауза, продолжение или «пропустить вперёд» от человека. Движок перепроверяет задачу
    /// (тот же pid, время старта, команда) и отвечает одной фразой — она уходит в строку уведомления.
    public func taskAction(_ action: ActiveTaskAction, id: String) {
        guard !activeTaskBusy.contains(id) else { return }
        activeTaskBusy.insert(id)
        let arm = armScript
        let fixture = ActiveTasksFixture.path()
        Task { @MainActor in
            let result = await Task.detached(priority: .userInitiated) {
                Self.runTaskAction(action, id: id, arm: arm, fixture: fixture)
            }.value
            self.activeTaskBusy.remove(id)
            self.lastMessage = result.message
            await self.activePoller.refreshNow()
        }
    }

    nonisolated static func runTaskAction(_ action: ActiveTaskAction, id: String, arm: String,
                                          fixture: String?) -> ActiveTaskActionResult {
        if fixture != nil {
            return ActiveTaskActionResult(ok: false, id: id, action: action.rawValue,
                                          text: L("Образец: команда не отправлена"))
        }
        guard FileManager.default.fileExists(atPath: arm) else {
            return ActiveTaskActionResult(ok: false, id: id, action: action.rawValue, text: L("Движок не найден"))
        }
        do {
            // Отказ движок печатает JSON-ом; код выхода при этом может быть ненулевым — ответ всё равно читаем.
            let data = try runPython([arm, "task", action.rawValue, id, "--by", "human", "--json"],
                                     timeout: 30, keepOutputOnFailure: true)
            return ActiveTaskActionResult.parse(data)
        } catch {
            return ActiveTaskActionResult(ok: false, id: id, action: action.rawValue,
                                          text: L("Не удалось выполнить действие"))
        }
    }

    /// Подключить / отключить агента. Меняет только хуки ARM в его настройках
    /// (с резервной копией); разрешения агента не трогаются.
    public func setAgent(_ name: String, connected: Bool) {
        let arm = armScript
        guard AgentsStatus.names.contains(name), FileManager.default.fileExists(atPath: arm) else { return }
        Task.detached(priority: .utility) {
            var message: String
            do {
                let data = try Self.runPython([arm, "integrate", name, connected ? "--apply" : "--disconnect", "--json"],
                                              timeout: 30)
                let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                if obj?["ok"] as? Bool == false {
                    message = L("Не удалось изменить настройки агента: \(obj?["reason"] as? String ?? "?")")
                } else if connected {
                    message = name == "codex" ? L("Codex: осталось одобрить хуки DiskPulse")
                                              : L("Подключено: работает в новых сессиях агента")
                } else {
                    message = L("Отключено")
                }
            } catch {
                message = L("Не удалось изменить настройки агента: \(error.localizedDescription)")
            }
            await MainActor.run { self.lastMessage = message; self.refreshAgents() }
        }
    }

    /// Проверка памяти: `memory --act --json`. Движок сам решает, действовать ли:
    /// завершает только строгих сирот и только при давлении или прогнозе < 15 мин,
    /// остальное кладёт вопросом в decisions.json. Не ждёт уборку диска.
    public func checkMemory() {
        guard !engineMissing, !memoryCheckRunning else { return }
        memoryCheckRunning = true
        let args = [script, "memory", "--act", "--json", "--trigger", "app"]
        Task.detached(priority: .userInitiated) {
            _ = try? Self.runPython(args, timeout: 90)
            await MainActor.run {
                self.memoryCheckRunning = false
                self.loadFromDisk()   // движок дописал секцию memory в status.json
            }
        }
    }

    /// deep = true — ещё и сборки неактивных воркtree и симуляторы мёртвых задач.
    public func clean(deep: Bool = false, only: [String] = [], cachePaths: [String] = [],
                      selection: CleanupPlan.Selection) {
        guard !engineMissing, !isCleaning else { return }
        guard let plan, plan.isFresh, plan.id == selection.planID, !selection.indices.isEmpty,
              selection.indices.allSatisfy(plan.items.indices.contains) else {
            lastMessage = L("Обновите план перед очисткой")
            return
        }
        isCleaning = true
        lastMessage = nil
        var args = [script, "clean", "--trigger", "app", "--json"]
        if deep { args.append("--deep") }
        if !only.isEmpty { args += ["--only", only.joined(separator: ",")] }
        for path in cachePaths { args += ["--cache-path", path] }
        args += ["--plan-id", plan.id, "--plan-selection",
                 selection.indices.sorted().map { String($0) }.joined(separator: ",")]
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
                self.diskReadGeneration = UUID()
                self.status = reply
                self.lastMessage = Self.summary(c)
                self.resetPlan()
                DiskScanner.shared.invalidateFolderMeasurements()
            }
        }
    }

    public func preparePlan(deep: Bool = false, only: [String] = [], cachePaths: [String] = [],
                            keepShown: Bool = false) {
        planCancellation?.cancel()
        let cancellation = ReadOnlyProcessCancellation()
        planCancellation = cancellation
        let generation = UUID()
        planGeneration = generation
        planRequest = PlanRequest(deep: deep, only: only, cachePaths: cachePaths)
        if !keepShown { plan = nil }
        planError = nil; isPlanning = true
        var args = [script, "plan", "--trigger", "app", "--json", "--budget", "40"]
        if deep { args.append("--deep") }
        if !only.isEmpty { args += ["--only", only.joined(separator: ",")] }
        for path in cachePaths { args += ["--cache-path", path] }
        Task.detached(priority: .utility) {
            do {
                let data = try Self.runPython(args, timeout: 75, cancellation: cancellation)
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
        planCancellation?.cancel(); planCancellation = nil
        planGeneration = UUID(); plan = nil; planError = nil; isPlanning = false; planRequest = nil
    }

    /// Движок принимает план не старше 2 минут. Пока окно подтверждения открыто,
    /// устаревающий план перепроверяется сам — старый виден, кнопка ждёт новый.
    public func refreshPlanIfStale() {
        guard let request = planRequest, let plan, !isPlanning, !isCleaning, planError == nil,
              Date().timeIntervalSince1970 - plan.updated_epoch > 100 else { return }
        preparePlan(deep: request.deep, only: request.only, cachePaths: request.cachePaths, keepShown: true)
    }

    public func setAutoDeep(_ on: Bool) {
        configureCleanup("--auto-deep", on)
    }

    public func setIdleBuildCleanup(_ on: Bool) {
        configureCleanup("--auto-idle-build-cache", on)
    }

    public func setPressureMonitor(_ on: Bool) {
        if on && AppLocation.isTemporary(Bundle.main.bundleURL) {
            lastMessage = L("Сначала переместите DiskPulse в «Программы»")
            return
        }
        runSchedule(["pressure", on ? "install" : "uninstall"])
    }

    private func configureCleanup(_ option: String, _ on: Bool) {
        let args = [script, "configure", option, on ? "on" : "off", "--json"]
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
        // The background agent points at this app's path: from a disk image or Downloads it would break.
        if on && AppLocation.isTemporary(Bundle.main.bundleURL) {
            lastMessage = L("Сначала переместите DiskPulse в «Программы»")
            return
        }
        runSchedule([on ? "install" : "uninstall"])
    }

    public func setBuildReadyNotifications(_ on: Bool) {
        if on { PulseNotificationManager.shared.requestPermission() }
        configureCleanup("--notify-build-ready", on)
    }

    public func setNotify(_ on: Bool) {
        if on { PulseNotificationManager.shared.requestPermission() }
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
        // Без «Zero KB»: английское слово посреди русского интерфейса.
        let f = ByteCountFormatter()
        f.countStyle = .file
        f.allowsNonnumericFormatting = false
        return f.string(fromByteCount: b)
    }

    // MARK: - Процессы

    func apply(_ out: Data?) {
        guard let d = out, let s = try? JSONDecoder().decode(DiskCareStatus.self, from: d) else {
            loadFromDisk()
            return
        }
        diskReadGeneration = UUID()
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

    nonisolated private static func runPython(_ args: [String], timeout: TimeInterval = 950,
                                                cancellation: ReadOnlyProcessCancellation? = nil,
                                                keepOutputOnFailure: Bool = false) throws -> Data {
        try run("/usr/bin/python3", args, timeout: timeout, cancellation: cancellation,
                keepOutputOnFailure: keepOutputOnFailure)
    }

    /// keepOutputOnFailure: при ненулевом коде выхода вернуть непустой stdout (ответ-отказ в JSON), а не ошибку.
    nonisolated static func run(_ exe: String, _ args: [String], timeout: TimeInterval = 950,
                                cancellation: ReadOnlyProcessCancellation? = nil,
                                keepOutputOnFailure: Bool = false) throws -> Data {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: cancellation == nil ? exe : "/usr/bin/python3")
        p.arguments = cancellation == nil ? args : ["-c",
            "import os,sys; os.setpgrp(); os.execv(sys.argv[1], sys.argv[1:])", exe] + args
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
        if let cancellation { try cancellation.start(p) } else { try p.run() }
        defer { cancellation?.finish() }
        let timeoutWork = DispatchWorkItem {
            if let cancellation { cancellation.stopCurrent(p) }
            else if p.isRunning { p.terminate() }
        }
        let deadline = DispatchTime.now() + timeout
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: deadline, execute: timeoutWork)
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit(); timeoutWork.cancel()
        if cancellation != nil, DispatchTime.now() >= deadline {
            throw NSError(domain: NSPOSIXErrorDomain, code: Int(ETIMEDOUT))
        }
        guard p.terminationStatus == 0 || (keepOutputOnFailure && !data.isEmpty && p.terminationReason == .exit) else {
            let detail = (try? String(contentsOf: errorURL, encoding: .utf8)) ?? ""
            throw NSError(domain: "DiskPulse", code: Int(p.terminationStatus),
                          userInfo: [NSLocalizedDescriptionKey: detail.isEmpty ? L("Команда не завершилась успешно") : String(detail.suffix(500))])
        }
        return data
    }
}


/// `arm.py agents --json`: подключение агентов к менеджеру ресурсов ARM.
public struct AgentsStatus: Decodable, Equatable, Sendable {
    public struct Agent: Decodable, Equatable, Sendable {
        public let present: Bool
        public let connected: Bool
        public let working: Bool
        public let needs_approval: Bool
        public let path_ok: Bool
        public let last_seen: Double?
        public let complete: Bool?
        public let error: String?
    }
    public static let names = ["claude", "codex"]
    public let claude: Agent
    public let codex: Agent

    public func agent(_ name: String) -> Agent { name == "codex" ? codex : claude }
    public static func displayName(_ name: String) -> String { name == "codex" ? "Codex" : "Claude Code" }
}

/// Что подсказать человеку в панели про агентов (одна подсказка за раз, отклонённые не повторяются).
public enum AgentsAdvice: Equatable, Sendable {
    case connect(String)      // агент установлен, но не подключён
    case reconnect(String)    // хуки указывают на старый путь DiskPulse
    case approveCodex         // Codex подключён, но хуки ещё не одобрены (/hooks)

    public var key: String {
        switch self {
        case .connect(let n): return "connect.\(n)"
        case .reconnect(let n): return "reconnect.\(n)"
        case .approveCodex: return "approve.codex"
        }
    }

    public static func next(_ status: AgentsStatus?, dismissed: Set<String>) -> AgentsAdvice? {
        guard let status else { return nil }
        var candidates: [AgentsAdvice] = []
        for name in AgentsStatus.names {
            let a = status.agent(name)
            guard a.present, a.error == nil else { continue }
            if a.connected && (!a.path_ok || a.complete == false) { candidates.append(.reconnect(name)) }
            else if !a.connected { candidates.append(.connect(name)) }
        }
        if status.codex.needs_approval && status.codex.path_ok { candidates.append(.approveCodex) }
        return candidates.first { !dismissed.contains($0.key) }
    }
}
