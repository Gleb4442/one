import SwiftUI
import AppKit

/// Окно подтверждения внутри панели: без рамок, разделы вместо абзаца.
struct ConfirmSheet: View {
    let action: DestructiveAction
    let activity: DiskCareStatus.Activity?
    var plan: CleanupPlan? = nil
    var isPlanning = false
    var planError: String? = nil
    var onCancel: () -> Void
    var onConfirm: (CleanupPlan.Selection?) -> Void
    /// false — без листа: текст лежит прямо на размытом затемнении (ConfirmBackdrop).
    var framed = true

    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var editedSelection: CleanupPlan.Selection?

    private var phaseKey: String {
        if isInitialPlanning { return "planning" }
        if planFailed, planError != nil { return "error" }
        if planIsEmpty { return "empty" }
        return "standard"
    }

    var body: some View {
        Group {
            if isInitialPlanning {
                planningView
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else if planFailed, let planError {
                errorView(planError)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else if let plan, planIsEmpty {
                emptyPlanView(plan)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else {
                standardView
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            }
        }
        .padding(framed ? 16 : 0)
        .frame(width: sheetWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(framed ? Color.dpSheet : Color.clear)
        )
        .shadow(color: Color.black.opacity(framed ? (scheme == .dark ? 0.35 : 0.12) : 0), radius: 14, y: 4)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: phaseKey)
    }

    private var sheetWidth: CGFloat {
        framed ? 376 : 352
    }

    private var isInitialPlanning: Bool {
        action.requiresPlan && plan == nil && isPlanning && planError == nil
    }

    private var planFailed: Bool {
        action.requiresPlan && plan == nil && !isPlanning && planError != nil
    }

    private var planningScope: String? {
        switch action {
        case .cleanAll: return L("Безопасная очистка")
        case .cleanDeep: return L("Почистить глубже")
        case .cleanApp(let app): return app.name
        case .cleanDev(let dev): return dev.name
        default: return nil
        }
    }

    private var planningView: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(L("Проверяем кандидатов…"))
                        .font(.system(size: 13.5, weight: .semibold))
                    if let scope = planningScope {
                        Text(scope)
                            .font(.system(size: 11.5))
                            .foregroundColor(.secondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 8)
                Button(L("Отмена"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                    .keyboardShortcut(.cancelAction)
            }
            PulseWaveBar()
        }
    }

    private func errorView(_ error: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 14))
                    .foregroundColor(.dpSignal)
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11.5))
                    .foregroundColor(.primary.opacity(0.9))
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(L("Понятно"), action: onCancel)
                .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                .keyboardShortcut(.defaultAction)
        }
    }

    private func emptyPlanView(_ plan: CleanupPlan) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            nothingToClean(plan)
            Button(L("Понятно"), action: onCancel)
                .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                .keyboardShortcut(.defaultAction)
        }
    }

    private var standardView: some View {
        VStack(alignment: .leading, spacing: 11) {
            header

            if action.requiresPlan {
                if let planError {
                    Text(localizedDiagnostic(planError))
                        .font(.system(size: 11))
                        .foregroundColor(.dpSignal)
                }
                if let plan {
                    planItems(plan)
                    ForEach(Array((plan.skipped + plan.failed).prefix(2).enumerated()), id: \.offset) { _, reason in
                        Label(L("Пропущено: \(reason)"), systemImage: "info.circle")
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                            .lineLimit(2)
                    }

                    HStack(spacing: 6) {
                        Image(systemName: "checkmark.shield")
                            .font(.system(size: 11))
                            .foregroundColor(.secondary)
                        Text(L("Занятые файлы и активные сборки будут пропущены"))
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                    }
                }
            } else if action.removes.isEmpty {
                Text(action.message)
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                    .lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    section(L("Уйдёт"), icon: "minus.circle.fill", rows: action.removes)
                    Divider().opacity(0.35)
                    section(L("Не тронется"), icon: "lock.fill", rows: action.keeps)
                }
                .padding(10)
                .background(Color.primary.opacity(0.035))
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))

                if let live = liveLine {
                    HStack(alignment: .top, spacing: 7) {
                        Circle()
                            .fill(Color.dpSignal)
                            .frame(width: 5, height: 5)
                            .padding(.top, 4)
                        Text(live)
                            .font(.system(size: 10.5))
                            .foregroundColor(.primary.opacity(0.85))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 7)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.03))
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                if let note = action.note {
                    Text(note)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            HStack(spacing: 10) {
                Button(L("Отмена"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                    .keyboardShortcut(.cancelAction)
                // Пока план составляется, работу показывает сама кнопка — других значков нет.
                Button {
                    onConfirm(plan.map { CleanupPlan.Selection(planID: $0.id, indices: selectedIndices(in: $0)) })
                } label: {
                    Text(isPlanning ? planningTitle : confirmTitle)
                        .contentTransition(.numericText())
                }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true, busy: isPlanning))
                    .keyboardShortcut(.defaultAction)
                    .disabled(action.requiresPlan && (isPlanning || plan?.isFresh != true || selectionIsEmpty || planError != nil))
                    .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: confirmTitle)
            }
            .padding(.top, 2)
        }
    }

    /// План готов и пуст: всё, что можно удалить без вопросов, уже удалено.
    private var planIsEmpty: Bool {
        action.requiresPlan && !isPlanning && planError == nil && plan?.items.isEmpty == true
    }

    private var planningTitle: String {
        plan == nil ? L("Проверяем кандидатов…") : L("Перепроверяем план…")
    }

    private var selectionIsEmpty: Bool {
        plan.map { selectedIndices(in: $0).isEmpty } ?? true
    }

    private var confirmTitle: String {
        guard action.requiresPlan, let plan else { return action.confirmButtonText }
        let indices = selectedIndices(in: plan)
        guard !indices.isEmpty else { return L("Удалить выбранное") }
        let bytes = indices.reduce(Int64(0)) { $0 + plan.items[$1].bytes }
        return L("Удалить выбранное") + " · ≈" + DiskCareBridge.bytes(bytes)
    }

    private func selectedIndices(in plan: CleanupPlan) -> Set<Int> {
        if let editedSelection {
            return editedSelection.planID == plan.id ? editedSelection.indices : []
        }
        return Set(plan.items.indices.filter { plan.items[$0].tier == "safe" })
    }

    private func planItems(_ plan: CleanupPlan) -> some View {
        PulseCappedScroll(height: 176) {
            VStack(alignment: .leading, spacing: 10) {
                planSection(L("Восстанавливаемые кэши"), icon: "arrow.clockwise", plan: plan) { $0.tier == "safe" }
                planSection(L("Потребуется пересборка или установка"), icon: "hammer", plan: plan) { $0.tier == "deep" }
                planSection(L("Требуется ваше разрешение"), icon: "exclamationmark.shield", plan: plan) {
                    $0.tier != "safe" && $0.tier != "deep"
                }
            }
            .padding(8)
        }
        .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 10))
        .disabled(isPlanning)
    }

    @ViewBuilder
    private func planSection(_ title: String, icon: String, plan: CleanupPlan,
                             includes: (CleanupPlan.Item) -> Bool) -> some View {
        let indices = plan.items.indices.filter { includes(plan.items[$0]) }
        if !indices.isEmpty {
            Label(title, systemImage: icon)
                .font(.system(size: 11, weight: .semibold))
                .accessibilityAddTraits(.isHeader)
            ForEach(indices, id: \.self) { index in
                let item = plan.items[index]
                Toggle(isOn: Binding(
                    get: { selectedIndices(in: plan).contains(index) },
                    set: { selected in
                        var indices = selectedIndices(in: plan)
                        if selected { indices.insert(index) } else { indices.remove(index) }
                        editedSelection = CleanupPlan.Selection(planID: plan.id, indices: indices)
                    }
                )) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.description)
                                .font(.system(size: 11.5, weight: .medium))
                            Text(localizedDiagnostic(item.rebuild))
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                        }
                        .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 2)
                        Text((item.approximate ? "≈" : "") + DiskCareBridge.bytes(item.bytes))
                            .font(.system(size: 11))
                            .monospacedDigit()
                            .fixedSize()
                    }
                }
                .toggleStyle(PulseCheckboxStyle())
            }
        }
    }

    private func nothingToClean(_ plan: CleanupPlan) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 14))
                    .foregroundColor(.primary)
                    .padding(.top, 1)
                Text(L("Сейчас убирать нечего: всё, что можно удалить без вопросов, уже удалено. Место занимает то, чем сейчас пользуются."))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundColor(.primary.opacity(0.9))
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(Array((plan.skipped + plan.failed).prefix(3).enumerated()), id: \.offset) { _, reason in
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Image(systemName: "info.circle").font(.system(size: 10))
                    Text(L("Пропущено: \(reason)"))
                        .font(.system(size: 10.5))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .foregroundColor(.secondary)
            }
            Text(L("Что именно занимает место — в разделах «Сессии» и «Сборки» панели."))
                .font(.system(size: 11.5))
                .foregroundColor(.primary.opacity(0.85))
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.primary.opacity(0.035))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(action.title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundColor(.primary)
                if let sub = action.subtitle {
                    Text(sub)
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 0)
        }
    }

    private func section(_ title: String, icon: String, rows: [String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title.uppercased(), systemImage: icon)
                .font(.system(size: 9.5, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            VStack(alignment: .leading, spacing: 5) {
                ForEach(rows, id: \.self) { row in
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Text(row)
                            .font(.system(size: 11.5))
                            .foregroundColor(.primary.opacity(0.85))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    /// «Сейчас работают: …» — по живому статусу движка.
    private var liveLine: String? {
        guard action.showsLiveWork, let a = activity else { return nil }
        var parts: [String] = []
        let sessions = max(a.live_jobs, a.claude_sessions ?? 0)
        if sessions > 0 { parts.append(L("сессий Claude \(sessions)")) }
        if a.builds > 0 { parts.append(L("сборок \(a.builds)")) }
        if a.booted_sims > 0 { parts.append(L("симуляторов \(a.booted_sims)")) }
        guard !parts.isEmpty else { return nil }
        return L("Сейчас работают: ") + parts.joined(separator: ", ") + L(" — их файлы заняты, уборка их обойдёт.")
    }
}


/// Подложка под окном подтверждения: без листа и рамки — всё за ним размыто и затемнено.
/// Клик мимо закрывает окно.
struct ConfirmBackdrop<Content: View>: View {
    var onDismiss: () -> Void
    @ViewBuilder var content: Content
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        ZStack {
            // Само содержимое за окном размывает тот, кто его показывает (.blur) —
            // системная подложка внутри окна SwiftUI-вид не размывает.
            ZStack {
                Color.dpSheet.opacity(scheme == .dark ? 0.42 : 0.5)
                Color.black.opacity(scheme == .dark ? 0.22 : 0.03)
            }
            .ignoresSafeArea()
            .contentShape(Rectangle())
            .onTapGesture(perform: onDismiss)
            .transition(.opacity)

            content
                .transition(.opacity.combined(with: .scale(scale: 0.98)))
        }
    }
}

/// Окно подтверждения из встроенного вида поднимается наверх, чтобы размыть всё окно приложения,
/// а не только прокручиваемую страницу.
struct ConfirmOverlayItem: Equatable {
    let id: String
    let content: AnyView
    let dismiss: () -> Void
    static func == (a: Self, b: Self) -> Bool { a.id == b.id }
}

struct ConfirmOverlayKey: PreferenceKey {
    static var defaultValue: ConfirmOverlayItem? { nil }
    static func reduce(value: inout ConfirmOverlayItem?, nextValue: () -> ConfirmOverlayItem?) {
        value = value ?? nextValue()
    }
}

/// Открыто ли окно подтверждения во встроенном виде — окно приложения размывает всё под ним.
struct ConfirmShownKey: PreferenceKey {
    static let defaultValue = false
    static func reduce(value: inout Bool, nextValue: () -> Bool) { value = value || nextValue() }
}
