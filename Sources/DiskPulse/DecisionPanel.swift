import SwiftUI
import AppKit
import Combine

// «Удалить или оставить?» — панель у значка в строке меню.
//
// Движок сам находит то, что удалять без человека нельзя (незнакомые временные
// папки, кэши приложений, простаивающие сборки Xcode) и кладёт вопрос в decisions.json. DecisionPresenter
// замечает новый вопрос и опускает из значка небольшую панель: что это, сколько
// весит, почему удаление безопасно — и две кнопки. Панель не забирает фокус у
// текущего окна. Сам DiskPulse ничего не удаляет: «Удалить» отправляет ответ
// движку, тот всё перепроверяет и удаляет только тот же объект, что был показан.
//
// Вопросы о памяти (sweep mem_*) идут той же панелью: «Закрыть» программу как ⌘Q,
// «Выключить» симулятор, «Остановить» Docker. Движок перепроверяет, что это тот же
// процесс (время старта) или то же устройство, и только тогда действует.
//
// Вопросы о сборках (sweep build_*) — когда место кончается: «Поставить на паузу» /
// «Продолжить». Движок шлёт SIGSTOP/SIGCONT дереву процессов той же сборки (pid +
// время старта + команда); ничего не удаляется и не завершается.

enum DecisionState: Equatable {
    case ask
    case working
    case done(String)
    case failed(String)
}

struct DecisionCard: View {
    let decision: DiskDecision
    var state: DecisionState = .ask
    var more: Int = 0
    var onKeep: () -> Void = {}
    var onDelete: () -> Void = {}
    var onLater: () -> Void = {}
    var onReveal: () -> Void = {}
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            switch state {
            case .ask:
                askBody
                    .frame(width: 340)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            case .working:
                workingBody
                    .frame(width: 316)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            case .done(let message):
                doneBody(message)
                    .frame(width: 316)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            case .failed(let message):
                failedBody(message)
                    .frame(width: 328)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            }
        }
        .pulseSurface(radius: 16)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: state)
    }

    private var askBody: some View {
        VStack(alignment: .leading, spacing: 10) {
            header

            if let title = Self.sessionTitle(decision) {
                Text(title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }

            Text(Self.explain(decision))
                .font(.system(size: 11.5))
                .foregroundColor(.primary.opacity(0.88))
                .lineSpacing(1.5)
                .fixedSize(horizontal: false, vertical: true)

            HStack(alignment: .center, spacing: 8) {
                Text(decision.short)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundColor(.primary.opacity(0.8))
                    .lineLimit(2)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Button(action: onReveal) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 11, weight: .semibold))
                }
                .buttonStyle(.plain)
                .foregroundColor(.secondary)
                .help(L("Показать в Finder"))
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 6)
            .background(Color.dpRaised.opacity(0.55))
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))

            HStack(alignment: .top, spacing: 6) {
                Image(systemName: "checkmark.shield")
                    .font(.system(size: 10.5))
                Text(Self.safe(decision))
                    .font(.system(size: 10.5))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .foregroundColor(.secondary)

            HStack(spacing: 8) {
                Button(decision.isBuild ? L("Не трогать") : L("Оставить"), action: onKeep)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 30))
                Button(Self.verb(decision) + (decision.isBuild ? "" : " · " + Self.size(decision.bytes)), action: onDelete)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30))
            }
        }
        .padding(14)
    }

    private var workingBody: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 11) {
                ZStack {
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(Color.primary.opacity(0.055))
                        .frame(width: 34, height: 34)
                    PulseActivityIndicator(size: 19)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(decision.isMemory || decision.isBuild ? L("Проверяю ещё раз…") : L("Проверяю ещё раз и удаляю…"))
                        .font(.system(size: 12.5, weight: .semibold))
                    Text(Self.sessionTitle(decision) ?? decision.short)
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer(minLength: 0)
            }
            PulseSweepBar(height: 2.5)
        }
        .padding(14)
    }

    private func doneBody(_ message: String) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 16))
                .foregroundColor(.primary)
            VStack(alignment: .leading, spacing: 2) {
                Text(message)
                    .font(.system(size: 12.5, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                if let target = Self.sessionTitle(decision) {
                    Text(target)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(14)
    }

    private func failedBody(_ message: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 13))
                    .foregroundColor(.dpSignal)
                Text(Self.sessionTitle(decision) ?? Self.title(decision))
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(1)
                Spacer(minLength: 0)
                Button(action: onLater) {
                    Image(systemName: "xmark")
                }
                .buttonStyle(PulseIconButtonStyle(size: 22))
                .pulseHelp(L("Спросить позже"))
            }
            Text(message)
                .font(.system(size: 11))
                .foregroundColor(.dpSignal)
                .fixedSize(horizontal: false, vertical: true)
            Button(L("Понятно"), action: onLater)
                .buttonStyle(PulseButtonStyle(prominent: false, height: 28))
        }
        .padding(14)
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 9) {
            ZStack {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.dpRaised)
                    .frame(width: 28, height: 28)
                Image(systemName: Self.icon(decision.sweep))
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.primary)
            }
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Circle().fill(Color.dpSignal).frame(width: 5, height: 5)
                    Text(L("нужно ваше решение") + (more > 0 ? " · " + L("ещё \(more)") : ""))
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundColor(.secondary)
                }
                Text(Self.title(decision))
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundColor(.primary)
            }
            Spacer(minLength: 0)
            Button(action: onLater) {
                Image(systemName: "xmark")
            }
            .buttonStyle(PulseIconButtonStyle(size: 22))
            .pulseHelp(L("Спросить позже"))
        }
    }

    static func sessionTitle(_ decision: DiskDecision, language: InterfaceLanguage = .current) -> String? {
        if let title = SessionLabels.readable(decision.session_title) { return title }
        return ["jobs_cache_ask", "jobs_tmp_ask", "worktree_ask"].contains(decision.sweep)
            ? L("Сессия без названия", language: language) : nil
    }

    static func icon(_ sweep: String) -> String {
        switch sweep {
        case "caches_ask": return "shippingbox"
        case "derived_ask": return "hammer"
        case "mem_quit": return "memorychip"
        case "mem_sim": return "iphone"
        case "mem_docker": return "shippingbox.circle"
        case "build_pause": return "pause.circle"
        case "build_resume": return "play.circle"
        default: return "folder.badge.questionmark"
        }
    }

    // Текст вопроса пишет движок по-русски, с точными подробностями. На других
    // языках — короткий перевод из полей вопроса: что, сколько, сколько не трогали.
    static func title(_ d: DiskDecision, language: InterfaceLanguage = .current) -> String {
        if language == .russian { return d.title }
        switch d.sweep {
        case "mem_quit": return L("Закрыть «\(d.short)»?", language: language)
        case "mem_sim": return L("Выключить симулятор «\(d.short)»?", language: language)
        case "mem_docker": return L("Остановить Docker?", language: language)
        case "build_pause": return L("Поставить сборку на паузу?", language: language)
        case "build_resume": return L("Продолжить сборку?", language: language)
        case "tmp_ask": return L("Удалить временную папку?", language: language)
        case "caches_ask": return L("Удалить кэш приложения?", language: language)
        case "derived_ask": return L("Удалить сборку Xcode?", language: language)
        case "sims_ask": return L("Стереть симулятор?", language: language)
        case "worktree_ask": return L("Удалить воркtree?", language: language)
        case "jobs_cache_ask", "tmp_builds_ask": return L("Удалить кэш сборки?", language: language)
        case "jobs_tmp_ask": return L("Удалить файлы задачи?", language: language)
        default: return L("Удалить «\(d.short)»?", language: language)
        }
    }

    static func explain(_ d: DiskDecision, language: InterfaceLanguage = .current) -> String {
        if language == .russian {
            if ["jobs_cache_ask", "jobs_tmp_ask"].contains(d.sweep) {
                return d.explain.replacingOccurrences(of: "Фоновая задача [A-Za-z0-9_-]+", with: "Задача", options: .regularExpression)
            }
            return d.explain
        }
        if d.isMemory { return L("Занимает ≈\(size(d.bytes, language: language)) памяти.", language: language) }
        if d.isBuild { return L("На диске почти не осталось места, а сборка продолжает писать.", language: language) }
        let days = max(1, d.idle_s / 86_400)
        return d.idle_s >= 86_400
            ? L("Занимает \(size(d.bytes, language: language)), не использовалось \(days) дн.", language: language)
            : L("Занимает \(size(d.bytes, language: language)), давно не использовалось.", language: language)
    }

    static func safe(_ d: DiskDecision, language: InterfaceLanguage = .current) -> String {
        if language == .russian { return d.safe }
        if d.isBuild {
            return L("Процессы сборки замрут: ничего не удаляется и не завершается. DiskPulse продолжит её сам, когда место освободится.", language: language)
        }
        return d.isMemory
            ? L("Перед действием DiskPulse проверит, что это та же программа; иначе ничего не тронет.", language: language)
            : L("Перед удалением DiskPulse всё перепроверит; если объект изменился, ничего не тронет. Удаляется навсегда.", language: language)
    }

    static func verb(_ d: DiskDecision) -> String {
        L(PulseString(key: d.verb ?? "Удалить"))
    }

    /// По-русски — как в тексте движка: двоичные гигабайты, «2,1 ГБ».
    static func size(_ bytes: Int64, language: InterfaceLanguage = .current) -> String {
        if language != .russian { return DiskCareBridge.bytes(bytes) }
        let gb = Double(bytes) / 1_073_741_824
        let text = gb >= 1 ? String(format: "%.1f ГБ", gb) : String(format: "%.0f МБ", gb * 1024)
        return text.replacingOccurrences(of: ".", with: ",")
    }
}

/// Панель без фокуса: клик по кнопке не уводит из текущего окна.
final class DecisionWindow: NSPanel {
    init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 340, height: 260),
                   styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isFloatingPanel = true
        level = .statusBar
        backgroundColor = .clear
        isOpaque = false
        hasShadow = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
    }

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

@MainActor
private final class DecisionViewModel: ObservableObject {
    @Published var decision: DiskDecision?
    @Published var state: DecisionState = .ask
    @Published var more: Int = 0
}

private struct DecisionHostView: View {
    @ObservedObject var model: DecisionViewModel
    var onKeep: () -> Void
    var onDelete: () -> Void
    var onLater: () -> Void
    var onReveal: () -> Void
    var onSize: (CGSize) -> Void

    var body: some View {
        Group {
            if let decision = model.decision {
                DecisionCard(
                    decision: decision,
                    state: model.state,
                    more: model.more,
                    onKeep: onKeep,
                    onDelete: onDelete,
                    onLater: onLater,
                    onReveal: onReveal
                )
            }
        }
        .fixedSize()
        .onGeometryChange(for: CGSize.self, of: { $0.size }) { size in
            onSize(size)
        }
    }
}

@MainActor
final class DecisionPresenter {
    private let care: DiskCareBridge
    private let anchor: () -> NSStatusBarButton?
    private let window = DecisionWindow()
    private let viewModel = DecisionViewModel()
    private var hostingController: NSHostingController<DecisionHostView>?
    private var current: DiskDecision?
    private var state: DecisionState = .ask
    private var subscription: AnyCancellable?
    private var retry: Task<Void, Never>?
    private var hideGeneration = 0

    init(care: DiskCareBridge, anchor: @escaping () -> NSStatusBarButton?) {
        self.care = care
        self.anchor = anchor
        let host = NSHostingController(rootView: DecisionHostView(
            model: viewModel,
            onKeep: { [weak self] in self?.respond(delete: false) },
            onDelete: { [weak self] in self?.respond(delete: true) },
            onLater: { [weak self] in self?.later() },
            onReveal: { [weak self] in
                guard let path = self?.current?.path else { return }
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            },
            onSize: { [weak self] size in
                self?.fit(to: size)
            }
        ))
        host.sizingOptions = []
        self.hostingController = host
        window.contentViewController = host

        subscription = care.$decisions
            .receive(on: RunLoop.main)
            .sink { [weak self] list in self?.update(list) }
        // Keep the compatibility marker fresh and hide any expired decision.
        Self.heartbeat()
        retry = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 300_000_000_000)
                guard let self else { break }
                Self.heartbeat()
                self.update(self.care.decisions)
            }
        }
    }

    private static func heartbeat() {
        let path = EngineConfig.stateDir + "/decisions-ui"
        try? FileManager.default.createDirectory(atPath: EngineConfig.stateDir, withIntermediateDirectories: true)
        // «2» — панель понимает вопросы о памяти (кнопка «Закрыть», а не «Удалить»).
        FileManager.default.createFile(atPath: path, contents: Data("2".utf8))
    }

    private func update(_ list: [DiskDecision]) {
        if let current {
            switch state {
            case .working, .done, .failed:
                return   // идёт ответ — не перебивать
            case .ask:
                if let fresh = list.first(where: { $0.id == current.id }), fresh.isFresh {
                    if fresh != current {
                        self.current = fresh
                        render(more: max(0, list.count - 1))
                    }
                    return
                }
                hide()   // вопрос снят (истёк, ответили из терминала)
            }
        }
    }

    func openNextDecision() {
        guard let next = care.decisions.first(where: \.isFresh) else { return }
        _ = openDecision(next.id)
    }

    func openDecision(_ id: String) -> Bool {
        guard let decision = care.decisions.first(where: { $0.id == id && $0.isFresh }) else { return false }
        switch state {
        case .working: return false
        default: break
        }
        show(decision, waiting: care.decisions.count - 1)
        return true
    }

    private func show(_ decision: DiskDecision, waiting: Int) {
        hideGeneration += 1
        current = decision
        state = .ask
        render(more: max(0, waiting))
        if let size = hostingController?.view.fittingSize, size.width > 0, size.height > 0 {
            window.setFrame(targetRect(for: size), display: false)
        }
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            window.alphaValue = 1
            window.orderFrontRegardless()
        } else {
            window.alphaValue = 0
            window.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.18
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                window.animator().alphaValue = 1
            }
        }
    }

    private func render(more: Int = 0) {
        viewModel.decision = current
        viewModel.state = state
        viewModel.more = more
    }

    private func fit(to size: CGSize) {
        guard current != nil, size.width > 0, size.height > 0 else { return }
        let target = targetRect(for: NSSize(width: ceil(size.width), height: ceil(size.height)))
        let old = window.frame
        guard abs(old.width - target.width) > 0.5 || abs(old.height - target.height) > 0.5
                || abs(old.origin.x - target.origin.x) > 0.5 || abs(old.origin.y - target.origin.y) > 0.5 else { return }
        if window.isVisible && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.18
                ctx.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
                window.animator().setFrame(target, display: true)
            }
        } else {
            window.setFrame(target, display: window.isVisible)
        }
    }

    /// Под значком, правым краем не за экран.
    private func targetRect(for size: NSSize) -> NSRect {
        guard let button = anchor(), let bar = button.window else {
            if let screen = NSScreen.main?.visibleFrame {
                let origin = NSPoint(x: screen.maxX - size.width - 12, y: screen.maxY - size.height - 8)
                return NSRect(origin: origin, size: size)
            }
            return NSRect(origin: window.frame.origin, size: size)
        }
        let rect = bar.convertToScreen(button.convert(button.bounds, to: nil))
        var origin = NSPoint(x: rect.midX - size.width / 2, y: rect.minY - size.height - 6)
        if let screen = (bar.screen ?? NSScreen.main)?.visibleFrame {
            origin.x = min(max(origin.x, screen.minX + 8), screen.maxX - size.width - 8)
        }
        return NSRect(origin: origin, size: size)
    }

    private func respond(delete: Bool) {
        guard let decision = current else { return }
        if !delete {
            care.answer(decision, delete: false) { _ in }
            hide()
            update(care.decisions.filter { $0.id != decision.id })
            return
        }
        state = .working
        render()
        care.answer(decision, delete: true) { [weak self] reply in
            guard let self, self.current?.id == decision.id else { return }
            if reply.ok, decision.isBuild {
                self.state = .done(InterfaceLanguage.current == .russian ? (reply.reason ?? L("Готово")) : L("Готово"))
                self.render()
                Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 4_000_000_000)
                    guard let self, self.current?.id == decision.id else { return }
                    self.hide()
                    self.update(self.care.decisions)
                }
            } else if reply.ok, decision.isMemory {
                self.state = .done(reply.reason.map(localizedDiagnostic)
                                   ?? L("Готово — вернётся ≈\(DecisionCard.size(reply.freed ?? decision.bytes)) памяти"))
                self.render()
                Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                    guard let self, self.current?.id == decision.id else { return }
                    self.hide()
                    self.update(self.care.decisions)
                }
            } else if reply.ok {
                self.state = .done(L("Удалено — освобождено ≈\(DecisionCard.size(reply.freed ?? decision.bytes))"))
                self.render()
                Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                    guard let self, self.current?.id == decision.id else { return }
                    self.hide()
                    self.update(self.care.decisions)
                }
            } else {
                let why = reply.reason.map(localizedDiagnostic) ?? L("движок отказал")
                self.state = .failed(decision.isMemory || decision.isBuild ? L("Не сделано: \(why). Ничего не тронуто.")
                                                       : L("Не удалено: \(why). Ничего не тронуто."))
                self.render()
            }
        }
    }

    private func later() {
        hide()
        update(care.decisions)
    }

    private func hide() {
        current = nil
        state = .ask
        guard window.isVisible else {
            viewModel.decision = nil
            return
        }
        hideGeneration += 1
        let gen = hideGeneration
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            window.orderOut(nil)
            viewModel.decision = nil
            return
        }
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.14
            ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
            window.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.hideGeneration == gen, self.current == nil else { return }
                self.window.orderOut(nil)
                self.viewModel.decision = nil
            }
        })
    }
}
