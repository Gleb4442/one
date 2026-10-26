import SwiftUI
import AppKit

// «Неактивные сессии» — окно со всеми завершёнными сессиями агентов, которые
// движок нашёл заранее (watch раз в несколько часов, `diskcare.py sessions`).
// Карточка на сессию: имя, агент, проект, сколько молчит, проверки и что именно
// удалится. Само окно ничего не удаляет: кнопка отправляет согласие движку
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

struct SessionCard: View {
    let session: AgentSession
    var state: SessionCardState = .idle
    var onCache: () -> Void = {}
    var onWhole: () -> Void = {}
    var onConfirmWhole: () -> Void = {}
    var onCancel: () -> Void = {}
    var onKeep: () -> Void = {}
    var onPin: () -> Void = {}

    private var model: SessionCardModel { SessionCardModel(session) }

    var body: some View {
        let m = model
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color.dpRaised).frame(width: 30, height: 30)
                    Image(systemName: Self.icon(session.kind))
                        .font(.system(size: 13, weight: .semibold))
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(m.title)
                        .font(.system(size: 14, weight: .semibold))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .help(session.title ?? "")
                    Text(m.subtitle)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 6)
                Text(DecisionCard.size(session.size))
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
            }

            HStack(spacing: 10) {
                ForEach(Array(m.checks.enumerated()), id: \.offset) { _, c in
                    HStack(spacing: 3) {
                        Image(systemName: c.state == .ok ? "checkmark.circle.fill"
                              : c.state == .bad ? "xmark.circle.fill" : "questionmark.circle")
                            .font(.system(size: 10))
                            .foregroundColor(c.state == .bad ? .dpSignal : c.state == .ok ? .primary : .secondary)
                        Text(c.label).font(.system(size: 10.5))
                            .foregroundColor(c.state == .bad ? .dpSignal : .secondary)
                    }
                }
            }
            if let why = m.wholeReason {
                Text(L("Целиком нельзя: \(why)"))
                    .font(.system(size: 10.5))
                    .foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(spacing: 4) {
                ForEach(Array(m.lines.enumerated()), id: \.offset) { _, line in
                    HStack(spacing: 6) {
                        Text(line.label).font(.system(size: 10.5))
                            .foregroundColor(.primary.opacity(line.isCache || m.canWhole ? 0.88 : 0.5))
                        Spacer(minLength: 4)
                        Text(DecisionCard.size(line.bytes))
                            .font(.system(size: 10.5, weight: .medium, design: .rounded))
                            .foregroundColor(.secondary)
                    }
                    .help(line.path)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(Color.dpRaised.opacity(0.55))
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))

            footer(m)
        }
        .padding(14)
        .pulseSurface(radius: 14)
    }

    @ViewBuilder private func footer(_ m: SessionCardModel) -> some View {
        switch state {
        case .idle:
            HStack(spacing: 6) {
                if m.canCache {
                    Button(L("Почистить кэш") + " · " + DecisionCard.size(m.cacheBytes), action: onCache)
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 28, expand: false))
                }
                if m.canWhole {
                    Button(L("Удалить сессию целиком"), action: onWhole)
                        .buttonStyle(PulseButtonStyle(prominent: !m.canCache, height: 28, expand: false))
                }
                Button(L("Оставить"), action: onKeep)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                Spacer(minLength: 0)
                Button(action: onPin) { Image(systemName: "pin") }
                    .buttonStyle(PulseIconButtonStyle(size: 28))
                    .help(L("Не спрашивать про эту"))
            }
        case .confirmWhole:
            VStack(alignment: .leading, spacing: 6) {
                Text(L("Удалить «\(m.title)» целиком (\(DecisionCard.size(m.wholeBytes)))? Сначала будет бэкап; ветка и коммиты останутся в репозитории."))
                    .font(.system(size: 10.5))
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 6) {
                    Button(L("Отмена"), action: onCancel)
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                    Button(L("Удалить целиком"), action: onConfirmWhole)
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 28, expand: false))
                }
            }
        case .working:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(L("Проверяю ещё раз и удаляю…")).font(.system(size: 11)).foregroundColor(.secondary)
            }
            .frame(height: 28)
        case .done(let text):
            Label(text, systemImage: "checkmark.circle.fill")
                .font(.system(size: 11, weight: .medium))
                .frame(height: 28)
        case .failed(let text):
            HStack(alignment: .top, spacing: 6) {
                Text(text).font(.system(size: 10.5)).foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button(L("Закрыть"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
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

/// Содержимое окна «Неактивные сессии».
struct SessionsWindowView: View {
    @ObservedObject var care: DiskCareBridge
    var onClose: () -> Void = {}
    @State private var states: [String: SessionCardState] = [:]
    @State private var confirmAll = false
    @State private var allWorking = false
    @State private var message: String?

    private var report: SessionsReport? { care.sessions }
    private var shown: [AgentSession] { report?.offered ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if let message {
                Text(message).font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ScrollView(.vertical, showsIndicators: true) {
                VStack(spacing: 10) {
                    if shown.isEmpty {
                        Text(care.isScanningSessions ? L("Проверяю сессии…") : L("Неактивных сессий нет"))
                            .font(.system(size: 12)).foregroundColor(.secondary)
                            .frame(maxWidth: .infinity, minHeight: 120)
                    }
                    ForEach(shown) { s in
                        SessionCard(session: s, state: states[s.id] ?? .idle,
                                    onCache: { run(s, "cache") },
                                    onWhole: { states[s.id] = .confirmWhole },
                                    onConfirmWhole: { run(s, "whole") },
                                    onCancel: { states[s.id] = .idle },
                                    onKeep: { run(s, "keep") },
                                    onPin: { run(s, "pin") })
                    }
                }
                .padding(.bottom, 4)
            }
        }
        .padding(18)
        .frame(width: 520, height: 640)
        .background(Color.dpWindow)
        .onAppear { if report == nil || (Date().timeIntervalSince1970 - (report?.updated_epoch ?? 0)) > 600 { care.scanSessions() } }
    }

    private var header: some View {
        let offered = report?.offered ?? []
        let freeable = offered.filter { $0.canCache || $0.canWhole }.reduce(Int64(0)) { $0 + ($1.freeable ?? 0) }
        let cacheAll = offered.filter(\.canCache).reduce(Int64(0)) { $0 + ($1.cache_bytes ?? 0) }
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text(L("Неактивные сессии · освободится \(DecisionCard.size(freeable))"))
                    .font(.system(size: 15, weight: .semibold))
                Spacer()
                Button { care.scanSessions() } label: {
                    if care.isScanningSessions { ProgressView().controlSize(.mini) } else { Image(systemName: "arrow.clockwise") }
                }
                .buttonStyle(PulseIconButtonStyle(size: 26))
                .disabled(care.isScanningSessions)
                .help(L("Проверить заново"))
                Button(action: onClose) { Image(systemName: "xmark") }
                    .buttonStyle(PulseIconButtonStyle(size: 26))
            }
            if let b = report?.backups {
                Text(L("Без активности \(Int(report?.idle_hours ?? 24)) ч и никем не заняты. Бэкапы: \(DecisionCard.size(b.bytes)), хранятся \(Int(b.days)) дн."))
                    .font(.system(size: 10.5)).foregroundColor(.secondary)
            }
            if cacheAll > 0 {
                if confirmAll {
                    HStack(spacing: 6) {
                        Text(L("Удалить кэши сборки у всех (\(DecisionCard.size(cacheAll)))? Они пересоберутся."))
                            .font(.system(size: 10.5))
                        Spacer(minLength: 0)
                        Button(L("Отмена")) { confirmAll = false }
                            .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                        Button(L("Почистить")) { runAll() }
                            .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                    }
                } else {
                    Button {
                        confirmAll = true
                    } label: {
                        HStack(spacing: 6) {
                            if allWorking { ProgressView().controlSize(.mini) }
                            Text(L("Почистить кэш у всех") + " · " + DecisionCard.size(cacheAll))
                        }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                    .disabled(allWorking || report?.scan_id == nil)
                }
            }
        }
    }

    private func run(_ s: AgentSession, _ action: String) {
        guard let token = s.fingerprint else { return }
        states[s.id] = .working
        care.sessionAction(s.id, action: action, token: token) { reply in
            if reply.ok {
                let text: String
                switch action {
                case "keep": text = L("Оставлено — не спрошу, пока не изменится")
                case "pin": text = L("Закреплено — больше не спрошу")
                default: text = L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                }
                states[s.id] = .done(text)
                message = "«\(s.name)»: " + text   // карточка исчезнет после обновления списка
            } else {
                let why = reply.reason.map(localizedDiagnostic) ?? L("движок отказал")
                states[s.id] = .failed(L("Не удалено: \(why). Ничего не тронуто."))
            }
        }
    }

    private func runAll() {
        guard let scan = report?.scan_id else { return }
        confirmAll = false
        allWorking = true
        care.sessionAction("all", action: "cache", token: scan) { reply in
            allWorking = false
            message = reply.ok ? L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? 0))")
                               : L("Не удалено: \(reply.reason.map(localizedDiagnostic) ?? L("движок отказал")). Ничего не тронуто.")
        }
    }
}

/// Окно сессий: обычное окно поверх остальных, по центру экрана.
@MainActor
final class SessionsPresenter {
    private let care: DiskCareBridge
    private var window: NSWindow?

    init(care: DiskCareBridge) { self.care = care }

    func show() {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 640),
                             styleMask: [.titled, .closable, .fullSizeContentView],
                             backing: .buffered, defer: false)
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
            w.title = L("Неактивные сессии")
            w.isReleasedWhenClosed = false
            w.level = .floating
            w.standardWindowButton(.miniaturizeButton)?.isHidden = true
            w.standardWindowButton(.zoomButton)?.isHidden = true
            w.contentViewController = NSHostingController(rootView: LocalizedRoot { [care] in
                SessionsWindowView(care: care, onClose: { [weak w] in w?.orderOut(nil) })
            })
            w.center()
            window = w
        }
        care.loadSessions()
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
