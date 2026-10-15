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

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header

            if action.requiresPlan {
                if isPlanning {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text(plan == nil ? "Проверяем кандидатов…" : "Перепроверяем план…")
                            .font(.system(size: 11.5))
                            .foregroundColor(.secondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 6)
                }
                if let planError {
                    Text(planError)
                        .font(.system(size: 11))
                        .foregroundColor(.red)
                }
                if let plan {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text("≈" + DiskCareBridge.bytes(plan.safe_bytes + plan.deep_bytes))
                            .font(.system(size: 22, weight: .semibold, design: .rounded))
                            .foregroundColor(.primary)
                        Text("оценка освобождения")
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
                                    Text(item.rebuild)
                                        .font(.system(size: 10))
                                        .foregroundColor(.secondary)
                                        .lineLimit(1)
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
                                Text("Пропущено: " + reason)
                                    .font(.system(size: 10.5))
                                    .lineLimit(1)
                            }
                            .foregroundColor(.secondary)
                        }
                    }
                    .padding(10)
                    .background(Color.dpRaised.opacity(0.55))
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))

                    if plan.items.count > 3 {
                        Button("Показать весь список (\(itemsCountString(plan.items.count)))", action: onShowPlan)
                            .font(.system(size: 11, weight: .medium))
                            .buttonStyle(.plain)
                            .foregroundColor(.secondary)
                    }

                    HStack(spacing: 6) {
                        Image(systemName: "checkmark.shield")
                            .font(.system(size: 11))
                            .foregroundColor(.secondary)
                        Text("Занятые файлы и активные сборки будут пропущены")
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                    }

                    if plan.items.isEmpty && !isPlanning {
                        Text("Сейчас убирать нечего: всё, что можно удалить без вопросов, уже удалено. Место занимает то, чем сейчас пользуются.")
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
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
                    section("Уйдёт", icon: "minus.circle.fill", tint: .primary.opacity(0.7), rows: action.removes)
                    Divider().opacity(0.35)
                    section("Не тронется", icon: "lock.fill", tint: .secondary, rows: action.keeps)
                }
                .padding(10)
                .background(Color.dpRaised.opacity(0.55))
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
                    .background(Color.dpRaised.opacity(0.4))
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                if let note = action.note {
                    Text(note)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            HStack(spacing: 8) {
                Button("Отмена", action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 34))
                    .keyboardShortcut(.cancelAction)
                Button(action.confirmButtonText, action: onConfirm)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 34))
                    .keyboardShortcut(.defaultAction)
                    .disabled(action.requiresPlan && (isPlanning || plan?.isFresh != true || plan?.items.isEmpty != false || planError != nil))
            }
            .padding(.top, 2)
        }
        .padding(18)
        .frame(width: 360)
        .background(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(Color.dpSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .stroke(Color.white.opacity(scheme == .dark ? 0.08 : 0.35), lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(scheme == .dark ? 0.4 : 0.12), radius: 24, y: 10)
        .shadow(color: .black.opacity(scheme == .dark ? 0.2 : 0.06), radius: 6, y: 2)
    }

    private var header: some View {
        HStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(Color.dpRaised)
                    .frame(width: 34, height: 34)
                if action.iconName == "sparkles" {
                    PulseSparkles(size: 16)
                        .foregroundColor(.primary)
                } else {
                    Image(systemName: action.iconName)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundColor(.primary)
                }
            }
            VStack(alignment: .leading, spacing: 2) {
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

    private func section(_ title: String, icon: String, tint: Color, rows: [String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title.uppercased())
                .font(.system(size: 9.5, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            VStack(alignment: .leading, spacing: 5) {
                ForEach(rows, id: \.self) { row in
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Image(systemName: icon)
                            .font(.system(size: 9, weight: .bold))
                            .foregroundColor(tint)
                            .frame(width: 12)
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
            return "\(count) пунктов"
        }
        if mod10 == 1 {
            return "\(count) пункт"
        }
        if mod10 >= 2 && mod10 <= 4 {
            return "\(count) пункта"
        }
        return "\(count) пунктов"
    }

    /// «Сейчас работают: …» — по живому статусу движка.
    private var liveLine: String? {
        guard action.showsLiveWork, let a = activity else { return nil }
        var parts: [String] = []
        let sessions = max(a.live_jobs, a.claude_sessions ?? 0)
        if sessions > 0 { parts.append("сессий Claude \(sessions)") }
        if a.builds > 0 { parts.append("сборок \(a.builds)") }
        if a.booted_sims > 0 { parts.append("симуляторов \(a.booted_sims)") }
        guard !parts.isEmpty else { return nil }
        return "Сейчас работают: " + parts.joined(separator: ", ") + " — их файлы заняты, уборка их обойдёт."
    }
}
