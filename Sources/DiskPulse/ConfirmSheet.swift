import SwiftUI
import AppKit

/// Окно подтверждения внутри панели: без рамок, разделы вместо абзаца.
struct ConfirmSheet: View {
    let action: DestructiveAction
    let activity: DiskCareStatus.Activity?
    var plan: CleanupPlan? = nil
    var isPlanning = false
    var planError: String? = nil
    var onShowPlan: () -> Void = {}
    var onCancel: () -> Void
    var onConfirm: () -> Void
    /// false — без листа: текст лежит прямо на размытом затемнении (ConfirmBackdrop).
    var framed = true

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header

            if action.requiresPlan {
                if let planError {
                    Text(planError)
                        .font(.system(size: 11))
                        .foregroundColor(.red)
                }
                if let plan, planIsEmpty {
                    nothingToClean(plan)
                } else if let plan {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text("≈" + DiskCareBridge.bytes(plan.safe_bytes + plan.deep_bytes))
                            .font(.system(size: 22, weight: .semibold, design: .rounded))
                            .foregroundColor(.primary)
                        Text(L("оценка освобождения"))
                            .font(.system(size: 11.5))
                            .foregroundColor(.secondary)
                        Spacer()
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(Array(plan.items.prefix(3))) { item in
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.description)
                                        .font(.system(size: 11.5, weight: .medium))
                                        .foregroundColor(.primary.opacity(0.9))
                                        .lineLimit(1)
                                    Text(localizedDiagnostic(item.rebuild))
                                        .font(.system(size: 10))
                                        .foregroundColor(.secondary)
                                        .lineLimit(2)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                                Spacer(minLength: 4)
                                Text("≈" + DiskCareBridge.bytes(item.bytes))
                                    .font(.system(size: 11, weight: .medium, design: .rounded))
                                    .foregroundColor(.secondary)
                            }
                        }
                        ForEach(Array((plan.skipped + plan.failed).prefix(2).enumerated()), id: \.offset) { _, reason in
                            HStack(spacing: 5) {
                                Image(systemName: "info.circle")
                                    .font(.system(size: 10))
                                Text(L("Пропущено: \(reason)"))
                                    .font(.system(size: 10.5))
                                    .lineLimit(2)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .foregroundColor(.secondary)
                        }
                    }
                    .padding(10)
                    .background(Color.primary.opacity(0.035))
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))

                    if plan.items.count > 3 {
                        Button(L("Показать весь список (\(itemsCountString(plan.items.count)))"), action: onShowPlan)
                            .font(.system(size: 11, weight: .medium))
                            .buttonStyle(.plain)
                            .foregroundColor(.secondary)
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

            if planIsEmpty {
                // Удалять нечего — одна кнопка закрыть, без неактивной «Почистить».
                Button(L("Понятно"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 32, expand: true))
                    .keyboardShortcut(.defaultAction)
                    .padding(.top, 2)
            } else {
            HStack(spacing: 10) {
                Button(L("Отмена"), action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 32, expand: true))
                    .keyboardShortcut(.cancelAction)
                // Пока план составляется, работу показывает сама кнопка — других значков нет.
                Button(isPlanning ? planningTitle : confirmTitle, action: onConfirm)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 32, expand: true, busy: isPlanning))
                    .keyboardShortcut(.defaultAction)
                    .disabled(action.requiresPlan && (isPlanning || plan?.isFresh != true || plan?.items.isEmpty != false || planError != nil))
            }
            .padding(.top, 2)
            }
        }
        .padding(framed ? 20 : 0)
        .frame(width: framed ? 360 : 340)
        .background(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(framed ? Color.dpSheet : Color.clear)
        )
        .shadow(color: Color.black.opacity(framed ? (scheme == .dark ? 0.35 : 0.12) : 0), radius: 14, y: 4)

    }

    /// План готов и пуст: всё, что можно удалить без вопросов, уже удалено.
    private var planIsEmpty: Bool {
        action.requiresPlan && !isPlanning && planError == nil && plan?.items.isEmpty == true
    }

    private var planningTitle: String {
        plan == nil ? L("Проверяем кандидатов…") : L("Перепроверяем план…")
    }

    /// «Почистить · ≈2,1 ГБ» — сумма прямо на кнопке, как в вопросе «Удалить · 2,1 ГБ».
    private var confirmTitle: String {
        guard action.requiresPlan, let plan, plan.isFresh, !plan.items.isEmpty else { return action.confirmButtonText }
        return action.confirmButtonText + " · ≈" + DiskCareBridge.bytes(plan.safe_bytes + plan.deep_bytes)
    }

    private func nothingToClean(_ plan: CleanupPlan) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(L("Сейчас убирать нечего: всё, что можно удалить без вопросов, уже удалено. Место занимает то, чем сейчас пользуются."))
                .font(.system(size: 12, weight: .medium))
                .foregroundColor(.primary.opacity(0.9))
                .fixedSize(horizontal: false, vertical: true)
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

    private func itemsCountString(_ count: Int) -> String {
        let mod10 = count % 10
        let mod100 = count % 100
        if mod100 >= 11 && mod100 <= 19 {
            return L("\(count) пунктов")
        }
        if mod10 == 1 {
            return L("\(count) пункт")
        }
        if mod10 >= 2 && mod10 <= 4 {
            return L("\(count) пункта")
        }
        return L("\(count) пунктов")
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
