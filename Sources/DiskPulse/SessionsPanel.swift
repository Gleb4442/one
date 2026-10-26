import SwiftUI
import AppKit

// «Неактивные сессии» — шторка внутри панели меню-бара: съезжает сверху поверх
// панели и показывает завершённые сессии агентов, которые движок нашёл заранее
// (watch раз в несколько часов, `diskcare.py sessions`). Строка на сессию: имя,
// агент, проект, сколько молчит; по клику раскрываются проверки, что именно
// удалится, и кнопки. Сама шторка ничего не удаляет: кнопка отправляет согласие движку
// (`session --approve` с отпечатком показанной сессии), тот всё перепроверяет,
// делает бэкап и удаляет только то, что было показано.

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
    let checks: [Check]
    let lines: [Line]
    /// Почему сессию нельзя удалить целиком (красная строка); nil — можно.
    let wholeReason: String?
    let canCache: Bool
    let canWhole: Bool
    let cacheBytes: Int64
    let wholeBytes: Int64

    init(_ s: AgentSession, language: InterfaceLanguage = .current) {
        title = s.name
        let agent = s.agent.isEmpty ? L("ничья", language: language) : s.agent
        var sub = [agent]
        if let p = s.project, !p.isEmpty, p != "—" { sub.append(p) }
        sub.append(Self.idle(s.idle_s, language: language))
        subtitle = sub.joined(separator: " · ")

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
            Line(label: Self.partLabel(p, language: language), bytes: p.bytes, path: p.path, isCache: p.cat == "cache")
        }
        canCache = s.canCache
        canWhole = s.canWhole
        cacheBytes = s.cache_bytes ?? s.parts.filter { $0.cat == "cache" }.reduce(0) { $0 + $1.bytes }
        wholeBytes = s.whole_bytes ?? s.size
        let reasons = s.blockers.filter { !["busy", "unchecked"].contains($0.code) }
        wholeReason = s.canWhole || reasons.isEmpty ? nil
            : reasons.map { Self.reason($0, language: language) }.joined(separator: "; ")
    }

    static func idle(_ seconds: Int?, language: InterfaceLanguage = .current) -> String {
        guard let s = seconds else { return L("активность неизвестна", language: language) }
        if s >= 2 * 86_400 { return L("нет активности \(s / 86_400) дн.", language: language) }
        return L("нет активности \(max(1, s / 3600)) ч", language: language)
    }

    static func partLabel(_ p: AgentSession.Part, language: InterfaceLanguage = .current) -> String {
        switch p.cat {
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

    private var model: SessionCardModel { SessionCardModel(session) }

    var body: some View {
        let m = model
        VStack(alignment: .leading, spacing: 9) {
            Button(action: onToggle) {
                HStack(spacing: 10) {
                    Image(systemName: Self.icon(session.kind))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.secondary)
                        .frame(width: 16)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(m.title)
                            .font(.system(size: 12.5, weight: .medium))
                            .lineLimit(1)
                            .truncationMode(.middle)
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
                    Spacer(minLength: 6)
                    Text(DecisionCard.size(session.freeable ?? session.size))
                        .font(.system(size: 11.5, weight: .medium, design: .rounded))
                        .foregroundColor(.secondary)
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8.5, weight: .semibold))
                        .foregroundColor(.secondary.opacity(0.7))
                        .rotationEffect(.degrees(expanded ? 180 : 0))
                }
                .contentShape(Rectangle())
                .help(session.title ?? "")
            }
            .buttonStyle(.plain)
            .disabled(isDone)

            if expanded && !isDone {
                details(m)
                    .padding(.leading, 26)
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .opacity(isDone ? 0.55 : 1)
    }

    private var isDone: Bool { if case .done = state { return true } else { return false } }

    @ViewBuilder private func details(_ m: SessionCardModel) -> some View {
        VStack(alignment: .leading, spacing: 8) {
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
            footer(m)
        }
    }

    @ViewBuilder private func footer(_ m: SessionCardModel) -> some View {
        switch state {
        case .idle, .done:
            HStack(spacing: 6) {
                if m.canCache {
                    Button(L("Почистить кэш") + " · " + DecisionCard.size(m.cacheBytes), action: onCache)
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 24, expand: false))
                }
                if m.canWhole {
                    Button(L("Удалить сессию целиком"), action: onWhole)
                        .buttonStyle(PulseButtonStyle(prominent: !m.canCache, height: 24, expand: false))
                }
                Button(L("Оставить"), action: onKeep)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                Spacer(minLength: 0)
                Button(action: onPin) { Image(systemName: "pin") }
                    .buttonStyle(PulseIconButtonStyle(size: 22))
                    .help(L("Не спрашивать про эту"))
            }
        case .confirmWhole:
            VStack(alignment: .leading, spacing: 6) {
                Text(L("Удалить «\(m.title)» целиком (\(DecisionCard.size(m.wholeBytes)))? Сначала будет бэкап; ветка и коммиты останутся в репозитории."))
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
            HStack(spacing: 7) {
                ProgressView().controlSize(.mini)
                Text(L("Проверяю ещё раз и удаляю…")).font(.system(size: 10.5)).foregroundColor(.secondary)
            }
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

    static func icon(_ kind: String) -> String {
        switch kind {
        case "claude_job": return "bolt.horizontal"
        case "claude_worktree", "codex_worktree": return "arrow.triangle.branch"
        case "codex_artifacts": return "waveform"
        default: return "folder"
        }
    }
}

/// Шторка «Неактивные сессии» внутри панели меню-бара.
struct SessionsSheet: View {
    @ObservedObject var care: DiskCareBridge
    var onBack: () -> Void = {}
    /// Для снимков вида: образец вместо `care.sessions`, без прокрутки, раскрытые строки.
    var sample: SessionsReport? = nil
    var scrolls = true
    @State var expanded: Set<String> = []
    @State private var states: [String: SessionCardState] = [:]
    @State private var confirmAll = false
    @State private var allWorking = false
    @State private var message: String?

    private var report: SessionsReport? { sample ?? care.sessions }
    private var shown: [AgentSession] { report?.offered ?? [] }
    private let spring = Animation.spring(response: 0.32, dampingFraction: 0.86)

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            summary
            if scrolls {
                ScrollView(.vertical, showsIndicators: false) { list }
            } else {
                list
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16)
        .padding(.top, 14)
        .padding(.bottom, 12)
        .onAppear {
            guard sample == nil else { return }
            care.loadSessions()
            if report == nil || (Date().timeIntervalSince1970 - (report?.updated_epoch ?? 0)) > 600 { care.scanSessions() }
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Button(action: onBack) { Image(systemName: "chevron.left") }
                .buttonStyle(PulseIconButtonStyle(size: 22))
                .help(L("Назад"))
            Text(L("Неактивные сессии"))
                .font(.system(size: 13, weight: .semibold))
            Spacer()
            Button { care.scanSessions() } label: {
                if care.isScanningSessions { ProgressView().controlSize(.mini) } else { Image(systemName: "arrow.clockwise") }
            }
            .buttonStyle(PulseIconButtonStyle(size: 22))
            .disabled(care.isScanningSessions)
            .help(L("Проверить заново"))
        }
    }

    private var summary: some View {
        let freeable = shown.filter { $0.canCache || $0.canWhole }.reduce(Int64(0)) { $0 + ($1.freeable ?? 0) }
        let cacheAll = shown.filter(\.canCache).reduce(Int64(0)) { $0 + ($1.cache_bytes ?? 0) }
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(DecisionCard.size(freeable))
                    .font(.system(size: 24, weight: .semibold, design: .rounded))
                Text(L("можно освободить"))
                    .font(.system(size: 11)).foregroundColor(.secondary)
            }
            if let b = report?.backups {
                Text(L("Без активности \(Int(report?.idle_hours ?? 24)) ч и никем не заняты. Бэкапы: \(DecisionCard.size(b.bytes)), хранятся \(Int(b.days)) дн."))
                    .font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let message {
                Text(message).font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if cacheAll > 0 {
                if confirmAll {
                    HStack(spacing: 6) {
                        Text(L("Удалить кэши сборки у всех (\(DecisionCard.size(cacheAll)))? Они пересоберутся."))
                            .font(.system(size: 10.5))
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                        Button(L("Отмена")) { withAnimation(spring) { confirmAll = false } }
                            .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                        Button(L("Почистить")) { runAll() }
                            .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                    }
                } else {
                    Button { withAnimation(spring) { confirmAll = true } } label: {
                        HStack(spacing: 6) {
                            if allWorking { ProgressView().controlSize(.mini) }
                            Text(L("Почистить кэш у всех") + " · " + DecisionCard.size(cacheAll))
                        }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: true))
                    .disabled(allWorking || report?.scan_id == nil)
                }
            }
        }
        .padding(14)
        .pulseSurface(radius: 14)
    }

    private var list: some View {
        VStack(spacing: 0) {
            if shown.isEmpty {
                Text(care.isScanningSessions ? L("Проверяю сессии…") : L("Неактивных сессий нет"))
                    .font(.system(size: 11.5)).foregroundColor(.secondary)
                    .frame(maxWidth: .infinity, minHeight: 90)
            }
            ForEach(Array(shown.enumerated()), id: \.element.id) { i, s in
                if i > 0 { Divider().opacity(0.5).padding(.leading, 38) }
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
        .padding(.vertical, 2)
        .pulseSurface(radius: 14)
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
        withAnimation(spring) { confirmAll = false }
        allWorking = true
        care.sessionAction("all", action: "cache", token: scan) { reply in
            allWorking = false
            withAnimation(spring) {
                message = reply.ok ? L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                                   : L("Не удалено: \(reply.reason.map(localizedDiagnostic) ?? L("движок отказал")). Ничего не тронуто.")
            }
        }
    }
}
