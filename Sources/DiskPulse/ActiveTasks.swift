import Foundation

// «Сейчас пишут на диск»: снимок `arm.py active --json` (v1, docs/ACTIVE_TASKS.md, фаза 1)
// и ответ `arm.py task pause|resume|prioritize <id> --by human --json` (фаза 2).
// Движок решает и считает; здесь только разбор, порядок показа и опрос.
// Разбор терпим: неизвестные поля пропускаются, пустые — по умолчанию,
// одна битая задача не роняет весь снимок.

/// Одна задача из снимка. Тексты (`title`, `subtitle`, `pause_reason`, `resumes`) пишет движок
/// по-русски — показываются как есть.
public struct ActiveTask: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    /// build / test / render / install / sim / session / download / other; незнакомое — как other.
    public var kind: String
    public var title: String
    public var subtitle: String
    public var agent: String?
    public var session_id: String?
    public var session_title: String?
    public var pid: Int?
    public var start: Double?
    public var cwd: String?
    public var started: Double?
    /// running / paused / queued.
    public var state: String
    public var bytes: Int64?
    public var bytes_known: Bool
    public var write_bps: Double?
    /// 0…1, когда задача сообщает ход (кадры рендера); nil — ход неизвестен.
    public var progress: Double?
    /// nil / human / queue / agent:<session id>.
    public var paused_by: String?
    public var pause_reason: String?
    public var resumes: String?
    public var priority_for: String?
    /// pause / resume / prioritize — что можно сделать прямо сейчас.
    public var actions: [String]

    private enum Keys: String, CodingKey {
        case id, kind, title, subtitle, agent, session_id, session_title, pid, start, cwd, started
        case state, bytes, bytes_known, write_bps, progress, paused_by, pause_reason, resumes
        case priority_for, actions
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        let id = try c.decode(String.self, forKey: .id)
        guard !id.isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: .id, in: c, debugDescription: "empty id")
        }
        self.id = id
        kind = c.text(.kind) ?? "other"
        title = c.text(.title) ?? ""
        subtitle = c.text(.subtitle) ?? ""
        agent = c.text(.agent)
        session_id = c.text(.session_id)
        session_title = c.text(.session_title)
        pid = c.integer(.pid).map { Int($0) }
        start = c.number(.start)
        cwd = c.text(.cwd)
        started = c.number(.started)
        state = c.text(.state) ?? "running"
        bytes = c.integer(.bytes).map { max(0, $0) }
        bytes_known = c.flag(.bytes_known) ?? (bytes != nil)
        write_bps = c.number(.write_bps)
        progress = c.number(.progress).map { min(1, max(0, $0)) }
        paused_by = c.text(.paused_by)
        pause_reason = c.text(.pause_reason)
        resumes = c.text(.resumes)
        priority_for = c.text(.priority_for)
        actions = ((try? c.decodeIfPresent([Lossy<String>].self, forKey: .actions)) ?? nil)?
            .compactMap(\.value) ?? []
    }

    public var isPaused: Bool { state == "paused" }
    public var isQueued: Bool { state == "queued" }
    public var isRunning: Bool { !isPaused && !isQueued }
    /// Размер показываем, только когда движок его уже измерил и он не ноль
    /// (у ждущей в очереди задачи `bytes: 0` — это шум, не размер).
    public var shownBytes: Int64? {
        guard bytes_known, let bytes, bytes > 0 else { return nil }
        return bytes
    }

    public func allows(_ action: ActiveTaskAction) -> Bool { actions.contains(action.rawValue) }
}

/// Весь снимок `arm.py active --json`.
public struct ActiveSnapshot: Decodable, Sendable, Equatable {
    public var v: Int
    public var ts: Double
    public var free_bytes: Int64?
    public var disk_write_bps: Double?
    public var tasks: [ActiveTask]
    /// Задачи сверх тех, что движок вернул в списке (обычно 0).
    public var hidden: Int
    public var errors: [String]

    private enum Keys: String, CodingKey { case v, ts, free_bytes, disk_write_bps, tasks, hidden, errors }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        v = c.integer(.v).map { Int($0) } ?? 1
        ts = c.number(.ts) ?? 0
        free_bytes = c.integer(.free_bytes)
        disk_write_bps = c.number(.disk_write_bps)
        tasks = ((try? c.decodeIfPresent([Lossy<ActiveTask>].self, forKey: .tasks)) ?? nil)?
            .compactMap(\.value) ?? []
        hidden = max(0, c.integer(.hidden).map { Int($0) } ?? 0)
        errors = ((try? c.decodeIfPresent([Lossy<String>].self, forKey: .errors)) ?? nil)?
            .compactMap(\.value) ?? []
    }

    public static func decode(_ data: Data) -> ActiveSnapshot? {
        try? JSONDecoder().decode(ActiveSnapshot.self, from: data)
    }
}

/// Действие человека над задачей. Порядок случаев — порядок в контекстном меню.
public enum ActiveTaskAction: String, CaseIterable, Sendable {
    case pause, resume, prioritize

    public var title: String {
        switch self {
        case .pause: L("Приостановить")
        case .resume: L("Продолжить")
        case .prioritize: L("Пропустить вперёд")
        }
    }

    public var symbol: String {
        switch self {
        case .pause: "pause.fill"
        case .resume: "play.fill"
        case .prioritize: "arrow.up.to.line"
        }
    }
}

/// Ответ `arm.py task <action> <id> --json`: `{"ok","id","action","text","affected"}`.
/// Отказ — `ok: false` с причиной в `text`.
public struct ActiveTaskActionResult: Decodable, Sendable, Equatable {
    public var ok: Bool
    public var id: String?
    public var action: String?
    public var text: String
    public var affected: [String]

    private enum Keys: String, CodingKey { case ok, id, action, text, affected }

    public init(ok: Bool, id: String? = nil, action: String? = nil, text: String, affected: [String] = []) {
        self.ok = ok; self.id = id; self.action = action; self.text = text; self.affected = affected
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        ok = c.flag(.ok) ?? false
        id = c.text(.id)
        action = c.text(.action)
        text = c.text(.text) ?? ""
        affected = ((try? c.decodeIfPresent([Lossy<String>].self, forKey: .affected)) ?? nil)?
            .compactMap(\.value) ?? []
    }

    /// Разобрать вывод команды; непонятный ответ — отказ с понятной строкой, не исключение.
    public static func parse(_ data: Data) -> ActiveTaskActionResult {
        (try? JSONDecoder().decode(Self.self, from: data))
            ?? ActiveTaskActionResult(ok: false, text: L("Движок ответил непонятно"))
    }

    /// Строка для уведомления в панели: текст движка как есть; без текста — короткая своя.
    public var message: String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        return ok ? L("Готово") : L("Не удалось выполнить действие")
    }
}

/// Что и как показать: всё чистое, без SwiftUI — проверяется тестами.
public enum ActiveTasksLayout {
    /// Видно сразу не больше трёх строк, остальное — «ещё N».
    public static let visibleLimit = 3

    /// Раздел есть, только когда движок вернул хоть одну задачу.
    public static func shows(_ snapshot: ActiveSnapshot?) -> Bool {
        !(snapshot?.tasks.isEmpty ?? true)
    }

    /// Порядок — движка (по занятому месту, затем по скорости записи); здесь он не меняется,
    /// чтобы строки не прыгали между опросами из-за разного прочтения одних и тех же чисел.
    public static func visible(_ snapshot: ActiveSnapshot, expanded: Bool) -> [ActiveTask] {
        expanded ? snapshot.tasks : Array(snapshot.tasks.prefix(visibleLimit))
    }

    /// Сколько задач не видно: свёрнутые строки списка плюс то, что движок не вернул.
    public static func moreCount(_ snapshot: ActiveSnapshot, expanded: Bool) -> Int {
        let folded = expanded ? 0 : max(0, snapshot.tasks.count - visibleLimit)
        return folded + snapshot.hidden
    }

    /// Можно ли развернуть: есть свёрнутые строки (скрытые движком развернуть нельзя).
    public static func canExpand(_ snapshot: ActiveSnapshot) -> Bool {
        snapshot.tasks.count > visibleLimit
    }

    /// Одна круглая кнопка при наведении: на паузе — «Продолжить», иначе — «Приостановить».
    public static func primaryAction(_ task: ActiveTask) -> ActiveTaskAction? {
        if task.isPaused { return task.allows(.resume) ? .resume : nil }
        return task.allows(.pause) ? .pause : nil
    }

    /// Пункты контекстного меню: только разрешённые движком сейчас.
    public static func menuActions(_ task: ActiveTask) -> [ActiveTaskAction] {
        ActiveTaskAction.allCases.filter(task.allows)
    }

    /// Вторая строка: на паузе — почему и когда продолжится, иначе — что это за задача.
    public static func secondaryLine(_ task: ActiveTask) -> String {
        if task.isPaused {
            let parts = [task.pause_reason, task.resumes]
                .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            if !parts.isEmpty { return parts.joined(separator: " · ") }
        }
        return task.subtitle
    }

    /// Первая строка: заголовок движка, без него — описание.
    public static func titleLine(_ task: ActiveTask) -> String {
        task.title.isEmpty ? task.subtitle : task.title
    }

    /// Значок вида задачи (SF Symbols); session рисуется своими звёздочками PulseSparkles.
    public static func symbol(_ kind: String) -> String {
        switch kind {
        case "build": "hammer"
        case "test": "checkmark.seal"
        case "render": "film"
        case "install": "shippingbox"
        case "sim": "iphone"
        case "session": "sparkles"
        case "download": "arrow.down.circle"
        default: "gearshape"
        }
    }

    public static func stateWord(_ task: ActiveTask) -> String {
        task.isPaused ? L("На паузе") : task.isQueued ? L("В очереди") : L("Идёт")
    }

    /// Строка для VoiceOver: всё, что видно в строке, одной фразой.
    public static func accessibilityLabel(_ task: ActiveTask) -> String {
        var parts = [titleLine(task), secondaryLine(task)]
        if let bytes = task.shownBytes { parts.append(DiskCareBridge.bytes(bytes)) }
        parts.append(stateWord(task))
        if let p = task.progress, task.isRunning { parts.append("\(Int((p * 100).rounded())) %") }
        return parts.filter { !$0.isEmpty }.joined(separator: ", ")
    }
}

/// Образец снимка для снимков вида и тестов: `DISKPULSE_ACTIVE_FIXTURE=<путь к JSON>`.
/// Работает только в режиме снимков (DISKPULSE_SNAPSHOT) и в отладочной сборке,
/// чтобы в выпуске подменить живые задачи было нельзя.
public enum ActiveTasksFixture {
    public static func path(environment: [String: String] = ProcessInfo.processInfo.environment) -> String? {
        guard let path = environment["DISKPULSE_ACTIVE_FIXTURE"], !path.isEmpty else { return nil }
        #if DEBUG
        return path
        #else
        return environment["DISKPULSE_SNAPSHOT"] != nil ? path : nil
        #endif
    }
}

/// Опрос `arm.py active --json`: раз в 2 с, только пока панель открыта; два опроса
/// одновременно не идут; на ошибке остаётся последний хороший снимок.
@MainActor
public final class ActiveTasksPoller {
    public typealias Fetch = @Sendable () async -> ActiveSnapshot?

    public let interval: TimeInterval
    /// После стольких неудач подряд опрос редеет (старый движок без `active` не дёргается раз в 2 с).
    public static let slowAfterFailures = 3
    public static let slowInterval: TimeInterval = 10

    private let fetch: Fetch
    private let apply: @MainActor (ActiveSnapshot) -> Void
    private var loop: Task<Void, Never>?
    public private(set) var inFlight = false
    public private(set) var fetchCount = 0
    public private(set) var failures = 0

    public init(interval: TimeInterval = 2, fetch: @escaping Fetch,
                apply: @escaping @MainActor (ActiveSnapshot) -> Void) {
        self.interval = interval
        self.fetch = fetch
        self.apply = apply
    }

    deinit { loop?.cancel() }

    public var isRunning: Bool { loop != nil }

    public func setVisible(_ visible: Bool) {
        visible ? start() : stop()
    }

    public func start() {
        guard loop == nil else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.tick()
                let wait = self.failures >= Self.slowAfterFailures ? Self.slowInterval : self.interval
                try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
            }
        }
    }

    public func stop() {
        loop?.cancel()
        loop = nil
    }

    /// Внеочередной опрос (после действия); если опрос уже идёт — не дублирует.
    public func refreshNow() async { await tick() }

    private func tick() async {
        guard !inFlight else { return }
        inFlight = true
        defer { inFlight = false }
        fetchCount += 1
        if let snapshot = await fetch() {
            failures = 0
            apply(snapshot)
        } else {
            failures += 1
        }
    }
}

// MARK: - Терпимый разбор

private struct Lossy<T: Decodable>: Decodable {
    let value: T?
    init(from decoder: Decoder) throws { value = try? T(from: decoder) }
}

private extension KeyedDecodingContainer {
    /// Строка или nil (нет поля, null, другой тип); пустая строка — тоже nil.
    func text(_ key: Key) -> String? {
        guard let s = (try? decodeIfPresent(String.self, forKey: key)) ?? nil, !s.isEmpty else { return nil }
        return s
    }

    func flag(_ key: Key) -> Bool? {
        (try? decodeIfPresent(Bool.self, forKey: key)) ?? nil
    }

    /// Число из целого или дробного JSON-значения; иначе nil.
    func number(_ key: Key) -> Double? {
        if let d = (try? decodeIfPresent(Double.self, forKey: key)) ?? nil, d.isFinite { return d }
        if let i = (try? decodeIfPresent(Int64.self, forKey: key)) ?? nil { return Double(i) }
        return nil
    }

    /// Целое из числа JSON; дробное округляется вниз, слишком большое — nil (без падения на переполнении).
    func integer(_ key: Key) -> Int64? {
        guard let d = number(key), abs(d) < 9.0e15 else { return nil }
        return Int64(d.rounded(.towardZero))
    }
}
