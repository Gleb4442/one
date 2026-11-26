import SwiftUI
import AppKit

// «Сессии» — раздел панели меню-бара рядом с вкладками, приложениями и сборками:
// завершённые сессии агентов, которые движок нашёл заранее
// (watch раз в несколько часов, `diskcare.py sessions`). Строка на сессию: имя,
// агент, проект, сколько молчит; по клику раскрываются проверки, что именно
// удалится, и кнопки. Сама шторка ничего не удаляет: кнопка отправляет согласие движку
// (`session --approve` с отпечатком показанной сессии), тот всё перепроверяет,
// делает бэкап и удаляет только то, что было показано.

/// Деление сессий по агентам (Claude Code, Codex, Antigravity…): группы для
/// переключателя над списком и сам фильтр — без SwiftUI, чтобы проверять тестами.
enum SessionAgents {
    struct Group: Equatable, Identifiable {
        let id: String
        let name: String
        let count: Int
    }
    /// Выбор «все агенты» (ключ агента не бывает таким).
    static let all = "*"
    static let order = ["claude", "codex", "antigravity", "gemini", "cursor", "opencode", "hermes", "qwen", "aider", "copilot"]
    static let names = ["claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "gemini": "Gemini CLI",
                        "cursor": "Cursor", "opencode": "OpenCode", "hermes": "Hermes", "qwen": "Qwen Code",
                        "aider": "Aider", "copilot": "Copilot"]

    static func name(_ key: String, language: InterfaceLanguage = .current) -> String {
        key.isEmpty ? L("Без агента", language: language) : names[key] ?? key.capitalized
    }

    /// Агенты, у которых есть показанные сессии: известные — в постоянном порядке,
    /// незнакомые — по имени, ничьи — последними.
    static func groups(_ sessions: [AgentSession], language: InterfaceLanguage = .current) -> [Group] {
        var counts: [String: Int] = [:]
        for s in sessions { counts[s.agentKey, default: 0] += 1 }
        func rank(_ k: String) -> (Int, String) {
            if k.isEmpty { return (Int.max, "") }
            return (order.firstIndex(of: k) ?? order.count, k)
        }
        return counts.keys.sorted { rank($0) < rank($1) }
            .map { Group(id: $0, name: name($0, language: language), count: counts[$0] ?? 0) }
    }

    /// Выбранный агент, если у него ещё есть сессии; иначе — все.
    static func effective(_ selected: String, in groups: [Group]) -> String {
        groups.contains { $0.id == selected } ? selected : all
    }

    static func filter(_ sessions: [AgentSession], by key: String) -> [AgentSession] {
        key == all ? sessions : sessions.filter { $0.agentKey == key }
    }

    /// Только временные файлы агента (Antigravity), без кэшей сборки.
    static func onlyTemp(_ sessions: [AgentSession]) -> Bool {
        let parts = sessions.filter(\.canCache).flatMap { $0.parts.filter { $0.cat == "cache" } }
        return !parts.isEmpty && parts.allSatisfy { $0.copy == "temp" }
    }

    /// Кнопка «почистить у всех» в выбранном блоке: «у всех» или имя агента.
    static func cleanLabel(agent key: String, sessions: [AgentSession], short: Bool = false,
                           language: InterfaceLanguage = .current) -> String {
        let temp = onlyTemp(sessions)
        if short {
            return key == all ? L("Почистить всё", language: language)
                              : L("Почистить: \(name(key, language: language))", language: language)
        }
        if key == all {
            return temp ? L("Почистить временные файлы у всех", language: language) : L("Почистить кэш у всех", language: language)
        }
        let who = name(key, language: language)
        return temp ? L("Почистить временные файлы: \(who)", language: language) : L("Почистить кэш: \(who)", language: language)
    }

    /// Сессии агента, которые можно удалить целиком одной кнопкой (у «Все» — нет:
    /// движок удаляет целиком только сессии одного агента).
    static func wholeTargets(agent key: String, sessions: [AgentSession]) -> [AgentSession] {
        key == all ? [] : sessions.filter { $0.canWhole && !$0.isViewOnly && $0.agentKey == key }
    }

    static func wholeLabel(agent key: String, short: Bool = false, language: InterfaceLanguage = .current) -> String {
        short ? L("Удалить все: \(name(key, language: language))", language: language)
              : L("Удалить сессии целиком: \(name(key, language: language))", language: language)
    }

    static func wholeConfirm(count: Int, language: InterfaceLanguage = .current) -> String {
        L("Точно удалить сессии: \(count)?", language: language)
    }

    static func wholeHelp(agent key: String, count: Int, language: InterfaceLanguage = .current) -> String {
        key == "antigravity"
            ? L("Удалить насовсем неактивные разговоры (\(count)). Копии не будет — в Antigravity их больше не будет.", language: language)
            : L("Удалить целиком неактивные сессии, где всё закоммичено и выгружено (\(count)). Сначала бэкап; ветки и коммиты останутся в репозитории.", language: language)
    }

    static func cleanHelp(agent key: String, sessions: [AgentSession], language: InterfaceLanguage = .current) -> String {
        let n = sessions.filter(\.canCache).count
        return onlyTemp(sessions)
            ? L("Сразу удалить временные файлы неактивных сессий (\(n)). Сами разговоры останутся.", language: language)
            : L("Сразу удалить кэши сборки неактивных сессий (\(n)) — они пересоберутся. Код и коммиты не трогаются.", language: language)
    }
}

/// Что показать в карточке — без SwiftUI, чтобы проверять тестами.
struct SessionCardModel: Equatable {
    enum CheckState: Equatable { case ok, bad, unknown }
    struct Check: Equatable {
        let label: String
        let state: CheckState
    }
    struct Line: Equatable {
        let label: String
        let bytes: Int64
        let path: String
        /// Удаляется даже при «Почистить кэш».
        let isCache: Bool
    }

    let title: String
    let subtitle: String
    /// С чего началась сессия (первый запрос или задача), последний запрос/статус, коммиты ветки.
    let task: String?
    let last: String?
    let commits: [String]
    /// Строки «что это была за работа» в раскрытой строке: подпись + текст.
    struct Fact: Equatable {
        let label: String
        let text: String
        var lines: Int = 2
        var primary: Bool = false
    }
    let facts: [Fact]
    let checks: [Check]
    let lines: [Line]
    /// Почему сессию нельзя удалить целиком (красная строка); nil — можно.
    let wholeReason: String?
    let canCache: Bool
    let canWhole: Bool
    let cacheBytes: Int64
    let wholeBytes: Int64
    /// Только просмотр: вместо кнопок удаления — пояснение.
    let viewOnly: Bool
    /// «Кэш» сессии — временные файлы агента (Antigravity), а не кэш сборки.
    let cacheIsTemp: Bool

    init(_ s: AgentSession, language: InterfaceLanguage = .current) {
        // Имя воркtree или номер задачи не говорят, что там делали: заголовок —
        // из контекста сессии, а техническое имя уходит в подпись.
        func nonEmpty(_ v: String?) -> String? { (v ?? "").trimmingCharacters(in: .whitespaces).isEmpty ? nil : v }
        let human = s.kind == "claude_job"
            ? SessionLabels.readable(s.title) ?? SessionLabels.readable(s.context?.title)
            : SessionLabels.readable(s.context?.title) ?? SessionLabels.readable(s.title)
        title = human ?? SessionLabels.readable(s.name) ?? L("Сессия без названия", language: language)
        let key = s.agentKey
        let agent = key.isEmpty ? (s.agent.isEmpty ? L("ничья", language: language) : s.agent)
                                : SessionAgents.names[key] ?? (s.agent.isEmpty ? key : s.agent)
        var sub = [agent]
        if let p = s.project, !p.isEmpty, p != "—" { sub.append(p) }
        if let human, human != s.name, s.kind != "codex_artifacts", !s.isViewOnly { sub.append(s.name) }
        sub.append(Self.idle(s.idle_s, language: language))
        subtitle = sub.joined(separator: " · ")
        task = nonEmpty(s.context?.task)
        last = nonEmpty(s.context?.last)
        commits = (s.context?.commits ?? []).filter { !$0.isEmpty }
        var facts: [Fact] = []
        if let task { facts.append(Fact(label: L("Задача", language: language), text: task, lines: 4, primary: true)) }
        if let parent = nonEmpty(s.context?.parent) {
            facts.append(Fact(label: L("Из сессии", language: language), text: "«\(parent)»", lines: 1))
        }
        if let last { facts.append(Fact(label: L("Последнее", language: language), text: last)) }
        if !commits.isEmpty {
            facts.append(Fact(label: L("Коммиты", language: language), text: commits.joined(separator: " · ")))
        } else if s.context?.own_commits == 0 {
            facts.append(Fact(label: L("Коммиты", language: language),
                              text: L("своих нет — всё уже в main", language: language), lines: 1))
        }
        if let changed = s.context?.changed, !changed.isEmpty {
            facts.append(Fact(label: L("Изменения", language: language), text: changed.joined(separator: ", "), lines: 1))
        }
        if let started = s.context?.started, started > 0 {
            let f = DateFormatter()
            f.locale = Locale(identifier: language.rawValue)
            f.setLocalizedDateFormatFromTemplate("d MMM")
            facts.append(Fact(label: L("Начата", language: language),
                              text: f.string(from: Date(timeIntervalSince1970: started)), lines: 1))
        }
        self.facts = facts

        var checks: [Check] = []
        func state(_ v: String) -> CheckState { v == "ok" ? .ok : v == "bad" ? .bad : .unknown }
        checks.append(Check(label: s.checks.procs == "bad" ? L("занята процессом", language: language)
                                                           : L("процессов нет", language: language),
                            state: state(s.checks.procs)))
        if s.checks.clean != "na" {
            checks.append(Check(label: L("чисто", language: language), state: state(s.checks.clean)))
        }
        if s.checks.pushed != "na" {
            let gh = s.git?.github ?? true
            checks.append(Check(label: gh ? L("на GitHub", language: language) : L("на remote", language: language),
                                state: state(s.checks.pushed)))
        }
        self.checks = checks

        lines = s.parts.filter { $0.bytes > 0 || $0.cat == "worktree" }.map { p in
            Line(label: s.isViewOnly || (Self.foreignKinds.contains(s.kind) && p.cat != "cache")
                    ? L("Файлы сессии", language: language) : Self.partLabel(p, language: language),
                 bytes: p.bytes, path: p.path, isCache: p.cat == "cache")
        }
        viewOnly = s.isViewOnly
        cacheIsTemp = s.parts.contains { $0.cat == "cache" } && s.parts.filter { $0.cat == "cache" }.allSatisfy { $0.copy == "temp" }
        canCache = s.canCache && !s.isViewOnly
        canWhole = s.canWhole && !s.isViewOnly
        cacheBytes = s.cache_bytes ?? s.parts.filter { $0.cat == "cache" }.reduce(0) { $0 + $1.bytes }
        wholeBytes = s.whole_bytes ?? s.size
        let reasons = s.blockers.filter { !["busy", "unchecked"].contains($0.code) }
        wholeReason = s.canWhole || reasons.isEmpty || s.isViewOnly ? nil
            : reasons.map { Self.reason($0, language: language) }.joined(separator: "; ")
    }

    static func idle(_ seconds: Int?, language: InterfaceLanguage = .current) -> String {
        guard let s = seconds else { return L("активность неизвестна", language: language) }
        if s >= 2 * 86_400 { return L("нет активности \(s / 86_400) дн.", language: language) }
        return L("нет активности \(max(1, s / 3600)) ч", language: language)
    }

    /// Сессии других агентов: сам разговор не удаляется, только временные файлы.
    static let foreignKinds: Set<String> = ["antigravity"]

    static func partLabel(_ p: AgentSession.Part, language: InterfaceLanguage = .current) -> String {
        switch p.cat {
        case "cache" where p.copy == "temp": return L("Временные файлы — без копии", language: language)
        case "cache": return L("Кэш сборки — пересоберётся", language: language)
        case "worktree": return L("Воркtree целиком", language: language)
        default:
            switch p.copy {
            case "full": return L("Данные — копия в бэкап", language: language)
            case "partial": return L("Данные — текст в бэкап, медиа без копии", language: language)
            default: return L("Данные — без копии", language: language)
            }
        }
    }

    /// Причина отказа: по-русски — текст движка, на других языках — по коду.
    static func reason(_ b: AgentSession.Blocker, language: InterfaceLanguage = .current) -> String {
        if language == .russian { return b.text }
        switch b.code {
        case "dirty": return L("незакоммиченных файлов: \(b.n ?? 0)", language: language)
        case "unpushed": return (b.github ?? true) ? L("коммит не на GitHub", language: language)
                                                     : L("коммит не выгружен на remote", language: language)
        case "job_open": return L("задача не завершена", language: language)
        case "git_unknown": return L("git не ответил", language: language)
        case "git_in_tmp": return L("внутри несохранённая работа в git", language: language)
        case "ignored_big": return L("слишком много игнорируемых файлов для бэкапа", language: language)
        case "view_only": return L("Только просмотр: удалять сессии этого агента DiskPulse пока не умеет", language: language)
        case "cache_only": return L("сам разговор DiskPulse не удаляет — только временные файлы", language: language)
        case "ag_open": return L("разговор открыт в Antigravity", language: language)
        default: return b.text
        }
    }
}

enum SessionCardState: Equatable {
    case idle
    case confirmWhole
    case working
    case done(String)
    case failed(String)
}

/// Строка сессии: свёрнута — имя, подпись, размер; по клику раскрывается.
struct SessionRow: View {
    let session: AgentSession
    var state: SessionCardState = .idle
    var expanded: Bool = false
    var onToggle: () -> Void = {}
    var onCache: () -> Void = {}
    var onWhole: () -> Void = {}
    var onConfirmWhole: () -> Void = {}
    var onCancel: () -> Void = {}
    var onKeep: () -> Void = {}
    var onPin: () -> Void = {}

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var model: SessionCardModel { SessionCardModel(session) }

    var body: some View {
        let m = model
        VStack(alignment: .leading, spacing: 8) {
            Button(action: onToggle) {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(m.title)
                            .font(.system(size: 12.5, weight: .medium))
                            .lineLimit(2)
                            .truncationMode(.tail)
                        Group {
                            if case .done(let text) = state {
                                Label(text, systemImage: "checkmark").labelStyle(.titleAndIcon)
                            } else {
                                Text(m.subtitle)
                            }
                        }
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    // Сколько освободится; нечего (вид, открытый разговор) — сколько занимает.
                    Text(DecisionCard.size(!session.isViewOnly && (session.freeable ?? 0) > 0 ? (session.freeable ?? 0) : session.size))
                        .font(.system(size: 12, weight: .medium, design: .rounded))
                        .foregroundColor(.primary.opacity(0.85))
                        .monospacedDigit()
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8.5, weight: .semibold))
                        .foregroundColor(.secondary.opacity(0.7))
                        .rotationEffect(.degrees(expanded ? 180 : 0))
                }
                .contentShape(Rectangle())
                .help(session.context?.task ?? session.title ?? "")
            }
            .buttonStyle(.plain)
            .disabled(isDone)

            if expanded && !isDone {
                details(m)
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .pulseRow(selected: expanded && !isDone)
        .opacity(isDone ? 0.55 : 1)
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: state)
    }

    private var isDone: Bool { if case .done = state { return true } else { return false } }

    @ViewBuilder private func details(_ m: SessionCardModel) -> some View {
        switch state {
        case .confirmWhole, .working, .failed:
            footer(m)
                .padding(.top, 2)
                .transition(.opacity)
        case .idle, .done:
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .top, spacing: 10) {
                    RoundedRectangle(cornerRadius: 1, style: .continuous)
                        .fill(Color.primary.opacity(0.14))
                        .frame(width: 2)

                    VStack(alignment: .leading, spacing: 7) {
                        if !m.facts.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(Array(m.facts.enumerated()), id: \.offset) { _, f in
                                    contextLine(f.label, f.text, lines: f.lines, primary: f.primary)
                                }
                            }
                            .textSelection(.enabled)
                        }
                        HStack(spacing: 10) {
                            ForEach(Array(m.checks.enumerated()), id: \.offset) { _, c in
                                HStack(spacing: 3) {
                                    Image(systemName: c.state == .ok ? "checkmark" : c.state == .bad ? "xmark" : "questionmark")
                                        .font(.system(size: 8.5, weight: .bold))
                                    Text(c.label).font(.system(size: 10.5))
                                }
                                .foregroundColor(c.state == .bad ? Color.dpSignal.opacity(0.85) : .secondary)
                            }
                        }
                        if let why = m.wholeReason {
                            Text(L("Целиком нельзя: \(why)"))
                                .font(.system(size: 10.5))
                                .foregroundColor(Color.dpSignal.opacity(0.85))
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        VStack(spacing: 3) {
                            ForEach(Array(m.lines.enumerated()), id: \.offset) { _, line in
                                HStack(spacing: 6) {
                                    Text(line.label)
                                    Spacer(minLength: 4)
                                    Text(DecisionCard.size(line.bytes)).monospacedDigit()
                                }
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary.opacity(line.isCache || m.canWhole ? 1 : 0.6))
                                .help(line.path)
                            }
                        }
                        if m.viewOnly {
                            Text(L("Только просмотр: удалять сессии этого агента DiskPulse пока не умеет"))
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, 2)
                footer(m)
            }
            .transition(.opacity)
        }
    }

    private func actions(_ m: SessionCardModel, short: Bool) -> some View {
        HStack(spacing: 6) {
            if m.canCache {
                Button((short ? L("Почистить") : m.cacheIsTemp ? L("Почистить временные файлы") : L("Почистить кэш"))
                       + " · " + DecisionCard.size(m.cacheBytes), action: onCache)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 24, expand: false))
                    .fixedSize()
            }
            if m.canWhole {
                Button(short ? L("Удалить целиком") : L("Удалить сессию целиком"), action: onWhole)
                    .buttonStyle(PulseButtonStyle(prominent: !m.canCache, height: 24, expand: false))
                    .fixedSize()
            }
            Button(L("Оставить"), action: onKeep)
                .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                .fixedSize()
            Spacer(minLength: 0)
            if !m.viewOnly {
                Button(action: onPin) { Image(systemName: "pin") }
                    .buttonStyle(PulseIconButtonStyle(size: 22))
                    .help(L("Не спрашивать про эту"))
            }
        }
    }

    private func contextLine(_ label: String, _ text: String, lines: Int, primary: Bool = false) -> some View {
        (Text(label + "  ").foregroundColor(.secondary.opacity(0.75)).font(.system(size: 10, weight: .medium))
         + Text(text).foregroundColor(primary ? .primary.opacity(0.85) : .secondary).font(.system(size: 10.5)))
            .lineLimit(lines)
            .fixedSize(horizontal: false, vertical: true)
            .help(text)
    }

    @ViewBuilder private func footer(_ m: SessionCardModel) -> some View {
        switch state {
        case .idle, .done:
            // Три кнопки (кэш + целиком + оставить) не влезают с полными подписями —
            // тогда короткие, а не обрезанные «Почистить време…».
            ViewThatFits(in: .horizontal) {
                actions(m, short: false)
                actions(m, short: true)
            }
        case .confirmWhole:
            VStack(alignment: .leading, spacing: 6) {
                Text(session.kind == "antigravity"
                     ? L("Удалить разговор «\(m.title)» насовсем (\(DecisionCard.size(m.wholeBytes)))? Копии не будет — в Antigravity его больше не будет.")
                     : L("Удалить «\(m.title)» целиком (\(DecisionCard.size(m.wholeBytes)))? Сначала будет бэкап; ветка и коммиты останутся в репозитории."))
                    .font(.system(size: 10.5))
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 6) {
                    Button(L("Отмена"), action: onCancel)
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                    Button(L("Удалить целиком"), action: onConfirmWhole)
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 24, expand: false))
                }
            }
        case .working:
            Text(L("Проверяю ещё раз и удаляю…"))
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
                .pulseShimmer(true)
                .frame(height: 24)
        case .failed(let text):
            HStack(alignment: .top, spacing: 6) {
                Text(text).font(.system(size: 10.5)).foregroundColor(Color.dpSignal.opacity(0.85))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button(L("Закрыть"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 22, expand: false))
            }
        }
    }

    static func icon(_ kind: String, agent: String = "") -> String {
        switch kind {
        case "claude_job": return "bolt.horizontal"
        case "claude_worktree", "codex_worktree": return "arrow.triangle.branch"
        case "codex_artifacts": return "waveform"
        case "antigravity": return "sparkles"
        default: return "folder"
        }
    }
}

/// Раздел «Сессии» в панели меню-бара (рядом с вкладками, приложениями и сборками):
/// строка-итог с «почистить кэш у всех», затем строки сессий в том же стиле, что и другие разделы.
struct SessionsList: View {
    @ObservedObject var care: DiskCareBridge
    /// Для снимков вида: образец вместо `care.sessions` и раскрытые строки.
    var sample: SessionsReport? = nil
    @State var expanded: Set<String> = []
    @State private var states: [String: SessionCardState] = [:]
    @State private var allWorking = false
    /// Кнопка «почистить кэш у всех»: первый клик — вопрос, второй — удаление.
    @State private var cacheConfirm = false
    /// Кнопка «удалить сессии агента целиком»: первый клик — вопрос, второй — удаление.
    @State private var wholeConfirm = false
    @State private var wholeWorking = false
    @State private var message: String?
    /// Чьи сессии показать: ключ агента или SessionAgents.all (запоминается).
    @AppStorage("sessionsAgentFilter") private var agentFilter = SessionAgents.all
    /// Для снимков: выбранный агент вместо сохранённого.
    var initialAgent: String? = nil
    /// Для снимков: кнопка «удалить целиком» уже в состоянии вопроса.
    var previewWholeConfirm = false
    /// Высота в панели: выбор агента и сводка закреплены сверху, прокручиваются только строки.
    /// nil — встроенный вид, список делит прокрутку со страницей.
    var pinnedHeight: CGFloat? = nil
    /// Показывать ли кнопку «Проверить заново» в шапке (в поповере её заменяет общий футер).
    var showRefresh: Bool = true
    @State private var agentDirection: CGFloat = 1
    @Namespace private var agentPill
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var scheme

    private var report: SessionsReport? { sample ?? care.sessions }
    private var listed: [AgentSession] { report?.shown ?? [] }
    private var groups: [SessionAgents.Group] { SessionAgents.groups(listed) }
    private var agent: String { SessionAgents.effective(initialAgent ?? agentFilter, in: groups) }
    private var shown: [AgentSession] { SessionAgents.filter(listed, by: agent) }
    private var spring: Animation? { PulseMotion.spring(reduceMotion: reduceMotion) }

    var body: some View {
        Group {
            if let pinnedHeight, !listed.isEmpty {
                VStack(spacing: 0) {
                    header
                        .padding(.horizontal, 12)
                        .padding(.bottom, 4)
                    ScrollViewReader { proxy in
                        ScrollView {
                            LazyVStack(spacing: 2) { pinnedRows }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 2)
                                .id(agent)
                                .transition(agentListTransition)
                        }
                        .frame(maxHeight: .infinity)
                        .clipped()
                        .pulseSoftTopEdge()
                        .animation(spring, value: agent)
                        .onChange(of: agent) { _, _ in proxy.scrollTo("top", anchor: .top) }
                    }
                }
                .frame(height: pinnedHeight)
            } else {
                VStack(spacing: 2) {
                    if listed.isEmpty {
                        emptyState
                    } else {
                        header
                        rows
                            .id(agent)
                            .transition(agentListTransition)
                    }
                }
                .clipped()
                .animation(spring, value: agent)
            }
        }
        .onAppear {
            guard sample == nil else { return }
            care.loadSessions()
            if report == nil || (Date().timeIntervalSince1970 - (report?.updated_epoch ?? 0)) > 600 { care.scanSessions() }
        }
    }

    private var agentListTransition: AnyTransition {
        if reduceMotion { return .opacity }
        return .asymmetric(
            insertion: .opacity.combined(with: .offset(x: agentDirection * 12)),
            removal: .opacity.combined(with: .offset(x: -agentDirection * 10))
        )
    }

    private var emptyState: some View {
        VStack(alignment: care.isScanningSessions ? .leading : .center, spacing: 10) {
            if care.isScanningSessions {
                Text(L("Проверяю сессии…"))
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundColor(.secondary)
                    .pulseShimmer(true)
                PulsePlanScanner(rows: 3)
            } else {
                Image(systemName: "rectangle.stack")
                    .font(.system(size: 18, weight: .light))
                    .foregroundColor(.secondary.opacity(0.45))
                Text(L("Неактивных сессий нет"))
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: care.isScanningSessions ? .leading : .center)
        .padding(.horizontal, care.isScanningSessions ? 8 : 0)
        .padding(.vertical, 12)
    }

    private var header: some View {
        VStack(spacing: 4) {
            if groups.count > 1 { agentSwitcher }
            summary
        }
    }

    @ViewBuilder private var pinnedRows: some View {
        Color.clear.frame(height: 0).id("top")
        rows
    }

    @ViewBuilder private var rows: some View {
        ForEach(shown) { s in
            SessionRow(session: s, state: states[s.id] ?? .idle, expanded: expanded.contains(s.id),
                       onToggle: { withAnimation(spring) { toggle(s.id) } },
                       onCache: { run(s, "cache") },
                       onWhole: { withAnimation(spring) { states[s.id] = .confirmWhole } },
                       onConfirmWhole: { run(s, "whole") },
                       onCancel: { withAnimation(spring) { states[s.id] = .idle } },
                       onKeep: { run(s, "keep") },
                       onPin: { run(s, "pin") })
        }
    }

    /// Переключатель агентов: лёгкие округлые безрамочные чипы без внешней дорожки-клетки.
    private var agentSwitcher: some View {
        let chips = [SessionAgents.Group(id: SessionAgents.all, name: L("Все"), count: listed.count)] + groups
        let chipOrder = Dictionary(uniqueKeysWithValues: chips.enumerated().map { ($0.element.id, $0.offset) })
        let row = HStack(spacing: 4) {
            ForEach(chips) { g in
                let on = g.id == agent
                Button {
                    let oldIdx = chipOrder[agent] ?? 0
                    let newIdx = chipOrder[g.id] ?? 0
                    agentDirection = newIdx >= oldIdx ? 1 : -1
                    withAnimation(spring) { agentFilter = g.id; expanded = []; message = nil; cacheConfirm = false; wholeConfirm = false }
                } label: {
                    HStack(spacing: 4) {
                        Text(g.name).font(.system(size: 10.5, weight: on ? .semibold : .medium)).lineLimit(1)
                        Text(String(g.count)).font(.system(size: 9.5, weight: .medium, design: .rounded))
                            .foregroundColor(.secondary).fixedSize()
                    }
                    .foregroundColor(on ? .primary : .secondary)
                    .padding(.horizontal, 10)
                    .frame(height: 24)
                    .background {
                        if on {
                            Capsule(style: .continuous)
                                .fill(Color.primary.opacity(scheme == .dark ? 0.11 : 0.065))
                                .matchedGeometryEffect(id: "agent", in: agentPill)
                        }
                    }
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
            }
        }
        return ViewThatFits(in: .horizontal) {
            HStack { row; Spacer(minLength: 0) }
            ScrollView(.horizontal, showsIndicators: false) { row }
        }
        .padding(.horizontal, 4)
        .padding(.bottom, 3)
    }

    private var summary: some View {
        let freeable = shown.filter { $0.canCache || $0.canWhole }.reduce(Int64(0)) { $0 + ($1.freeable ?? 0) }
        let cacheAll = shown.filter(\.canCache).reduce(Int64(0)) { $0 + ($1.cache_bytes ?? 0) }
        let allLabel = SessionAgents.cleanLabel(agent: agent, sessions: shown)
        let allShort = SessionAgents.cleanLabel(agent: agent, sessions: shown, short: true)
        let onlyViewing = !shown.isEmpty && shown.allSatisfy(\.isViewOnly)
        let occupied = shown.reduce(Int64(0)) { $0 + $1.size }
        let whole = SessionAgents.wholeTargets(agent: agent, sessions: shown)
        let wholeBytes = whole.reduce(Int64(0)) { $0 + ($1.whole_bytes ?? $1.size) }
        let backups = report?.backups.map {
            let manual = $0.manual_bytes ?? 0
            let detail = manual > 0 ? " " + L("Вне автоматического срока: \(DecisionCard.size(manual)).") : ""
            return L("Без активности \(Int(report?.idle_hours ?? 24)) ч и никем не заняты. Бэкапы: \(DecisionCard.size($0.bytes)), срок для автоматических копий \(Int($0.days)) дн.") + detail
        } ?? ""
        let summaryText = Text(onlyViewing ? L("\(DecisionCard.size(occupied)) занимают сессии")
                                         : DecisionCard.size(freeable) + " " + L("можно освободить"))
            .font(.system(size: 10.5))
            .foregroundColor(.secondary)
            .lineLimit(1)
            .help(backups)
        let refreshBtn = Group {
            if showRefresh {
                Button { care.scanSessions() } label: {
                    PulseRefreshIcon(spinning: care.isScanningSessions)
                }
                .buttonStyle(PulseIconButtonStyle(size: 22))
                .disabled(care.isScanningSessions || sample != nil)
                .help(L("Проверить заново"))
            }
        }
        let showCacheBtn = (cacheAll > 0 || allWorking) && !(wholeConfirm || wholeWorking || previewWholeConfirm)
        let cacheSize = DecisionCard.size(cacheAll)
        let busyCache = allWorking || report?.scan_id == nil || sample != nil

        return VStack(alignment: .leading, spacing: 5) {
            if showCacheBtn {
                if cacheConfirm {
                    HStack(spacing: 6) {
                        Button { runAll() } label: {
                            Text(L("Точно очистить кэш?") + " · " + cacheSize).lineLimit(1).fixedSize()
                        }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 22, expand: false, busy: allWorking))
                        .disabled(busyCache)
                        if !allWorking {
                            Button(L("Отмена")) { withAnimation(spring) { cacheConfirm = false } }
                                .buttonStyle(PulseButtonStyle(prominent: false, height: 22, expand: false))
                        }
                        Spacer(minLength: 4)
                        refreshBtn
                    }
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
                } else {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 6) {
                            summaryText.fixedSize()
                            Spacer(minLength: 4)
                            cleanAllButton(allLabel + " · " + cacheSize, disabled: busyCache)
                            refreshBtn
                        }
                        HStack(spacing: 6) {
                            summaryText.fixedSize()
                            Spacer(minLength: 4)
                            cleanAllButton(allShort + " · " + cacheSize, disabled: busyCache)
                            refreshBtn
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                summaryText
                                Spacer(minLength: 4)
                                refreshBtn
                            }
                            cleanAllButton(allShort + " · " + cacheSize, disabled: busyCache)
                        }
                    }
                    .transition(.opacity)
                }
            } else if showRefresh || !wholeConfirm {
                HStack(spacing: 6) {
                    summaryText
                    Spacer(minLength: 4)
                    refreshBtn
                }
            }
            if (!whole.isEmpty || wholeWorking) && !allWorking {
                wholeAllRow(count: whole.count, bytes: wholeBytes)
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
            if let message {
                Text(message).font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .transition(.opacity)
            }
        }
        .padding(.horizontal, 8)
        .padding(.bottom, 3)
        .animation(spring, value: cacheConfirm)
        .animation(spring, value: wholeConfirm)
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: message)
    }

    private func cleanAllButton(_ text: String, disabled: Bool) -> some View {
        Button { withAnimation(spring) { message = nil; cacheConfirm = true } } label: {
            Text(text).lineLimit(1).fixedSize()
        }
        .buttonStyle(PulseButtonStyle(prominent: true, height: 22, expand: false, busy: allWorking))
        .disabled(disabled)
        .help(SessionAgents.cleanHelp(agent: agent, sessions: shown))
    }

    /// «Удалить сессии целиком: <агент>» — серая; по клику превращается в
    /// «Точно удалить сессии: N?» + «Отмена», удаляет только второй клик.
    @ViewBuilder private func wholeAllRow(count: Int, bytes: Int64) -> some View {
        let size = DecisionCard.size(bytes)
        let busy = wholeWorking || allWorking || report?.scan_id == nil || sample != nil
        if wholeConfirm || wholeWorking || previewWholeConfirm {
            HStack(spacing: 6) {
                Button { runAllWhole() } label: {
                    Text(SessionAgents.wholeConfirm(count: count) + " · " + size).lineLimit(1).fixedSize()
                }
                .buttonStyle(PulseButtonStyle(prominent: true, height: 22, expand: false, busy: wholeWorking))
                .disabled(busy)
                if !wholeWorking {
                    Button(L("Отмена")) { withAnimation(spring) { wholeConfirm = false } }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 22, expand: false))
                }
            }
            .help(SessionAgents.wholeHelp(agent: agent, count: count))
        } else {
            ViewThatFits(in: .horizontal) {
                wholeAllButton(SessionAgents.wholeLabel(agent: agent) + " · " + size, count: count, disabled: busy)
                wholeAllButton(SessionAgents.wholeLabel(agent: agent, short: true) + " · " + size, count: count, disabled: busy)
            }
        }
    }

    private func wholeAllButton(_ text: String, count: Int, disabled: Bool) -> some View {
        Button { withAnimation(spring) { message = nil; wholeConfirm = true } } label: {
            Text(text).lineLimit(1).fixedSize()
        }
        .buttonStyle(PulseButtonStyle(prominent: false, height: 22, expand: false))
        .disabled(disabled)
        .help(SessionAgents.wholeHelp(agent: agent, count: count))
    }

    private func runAllWhole() {
        guard let scan = report?.scan_id, agent != SessionAgents.all else { return }
        wholeWorking = true
        care.sessionAction("all", action: "whole", token: scan, agent: agent) { reply in
            wholeWorking = false
            withAnimation(spring) {
                wholeConfirm = false
                if reply.ok {
                    var text = L("Удалено сессий: \(reply.removed ?? 0) — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                    if let note = reply.reason { text += " " + L("Пропущено: \(localizedDiagnostic(note))") }
                    message = text
                } else {
                    message = L("Не удалено: \(reply.reason.map(localizedDiagnostic) ?? L("движок отказал")). Ничего не тронуто.")
                }
            }
        }
    }

    private func toggle(_ id: String) {
        if expanded.contains(id) { expanded.remove(id) } else { expanded = [id] }
    }

    private func run(_ s: AgentSession, _ action: String) {
        guard let token = s.fingerprint else { return }
        withAnimation(spring) { states[s.id] = .working }
        care.sessionAction(s.id, action: action, token: token) { reply in
            withAnimation(spring) {
                if reply.ok {
                    let text: String
                    switch action {
                    case "keep": text = L("Оставлено — не спрошу, пока не изменится")
                    case "pin": text = L("Закреплено — больше не спрошу")
                    default: text = L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                    }
                    states[s.id] = .done(text)
                    expanded.remove(s.id)
                } else {
                    let why = reply.reason.map(localizedDiagnostic) ?? L("движок отказал")
                    states[s.id] = .failed(L("Не удалено: \(why). Ничего не тронуто."))
                }
            }
        }
    }

    private func runAll() {
        guard let scan = report?.scan_id else { return }
        withAnimation(spring) { message = nil }
        allWorking = true
        care.sessionAction("all", action: "cache", token: scan, agent: agent == SessionAgents.all ? nil : agent) { reply in
            allWorking = false
            withAnimation(spring) {
                cacheConfirm = false
                message = reply.ok ? L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                                   : L("Не удалено: \(reply.reason.map(localizedDiagnostic) ?? L("движок отказал")). Ничего не тронуто.")
            }
        }
    }
}
