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
                if isPlanning { ProgressView("Проверяем кандидатов…") }
                if let planError { Text(planError).font(.system(size: 11)).foregroundColor(.red) }
                if let plan {
                    Text("Оценка ≈" + DiskCareBridge.bytes(plan.safe_bytes + plan.deep_bytes))
                        .font(.system(size: 13, weight: .semibold))
                    VStack(alignment: .leading, spacing: 8) {
                            ForEach(Array(plan.items.prefix(3))) { item in
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.description + " · ≈" + DiskCareBridge.bytes(item.bytes))
                                    Text(item.rebuild).foregroundColor(.secondary)
                                }
                            }
                            ForEach(Array((plan.skipped + plan.failed).prefix(2).enumerated()), id: \.offset) { _, reason in
                                Text(reason).foregroundColor(.secondary)
                            }
                    }.font(.system(size: 10.5))
                    Button("Показать весь список (\(plan.items.count) пунктов)", action: onShowPlan)
                        .font(.system(size: 10.5)).buttonStyle(.plain).foregroundColor(.secondary)
                    Text("Перед выполнением план проверяется снова. Занятые и изменившиеся объекты будут пропущены. Оценка не гарантирует столько же свободного места.")
                        .font(.system(size: 10)).foregroundColor(.secondary)
                    if !plan.isFresh { Text("План устарел. Закройте окно и повторите проверку.").font(.system(size: 10)).foregroundColor(.red) }
                }
            } else if action.removes.isEmpty {
                Text(action.message)
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                section("Уйдёт", icon: "minus", tint: .primary, rows: action.removes)
                section("Не тронется", icon: "lock.fill", tint: .secondary, rows: action.keeps)
                if let live = liveLine {
                    HStack(alignment: .top, spacing: 7) {
                        Circle()
                            .fill(Color.dpInk)
                            .frame(width: 6, height: 6)
                            .padding(.top, 4)
                        Text(live)
                            .font(.system(size: 10.5))
                            .foregroundColor(.primary.opacity(0.8))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.dpRaised)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                }
                if let note = action.note {
                    Text(note)
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            HStack(spacing: 8) {
                Button("Отмена", action: onCancel)
                    .buttonStyle(PulseButtonStyle(prominent: false))
                    .keyboardShortcut(.cancelAction)
                Button(action.confirmButtonText, action: onConfirm)
                    .buttonStyle(PulseButtonStyle(prominent: true))
                    .keyboardShortcut(.defaultAction)
                    .disabled(action.requiresPlan && (isPlanning || plan?.isFresh != true || plan?.items.isEmpty != false || planError != nil))
            }
            .padding(.top, 2)
        }
        .padding(18)
        .frame(width: 360)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color.dpSurface)
        )
        .shadow(color: .black.opacity(scheme == .dark ? 0.45 : 0.16), radius: 28, y: 12)
    }

    private var header: some View {
        HStack(spacing: 12) {
            PulseBadge(systemName: action.iconName)
            VStack(alignment: .leading, spacing: 2) {
                Text(action.title)
                    .font(.system(size: 14, weight: .semibold))
                if let sub = action.subtitle {
                    Text(sub)
                        .font(.system(size: 10.5))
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
                .font(.system(size: 9, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            VStack(alignment: .leading, spacing: 5) {
                ForEach(rows, id: \.self) { row in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: icon)
                            .font(.system(size: 8, weight: .bold))
                            .foregroundColor(tint)
                            .frame(width: 10)
                        Text(row)
                            .font(.system(size: 11))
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
        if sessions > 0 { parts.append("сессий Claude \(sessions)") }
        if a.builds > 0 { parts.append("сборок \(a.builds)") }
        if a.booted_sims > 0 { parts.append("симуляторов \(a.booted_sims)") }
        guard !parts.isEmpty else { return nil }
        return "Сейчас работают: " + parts.joined(separator: ", ") + " — их файлы заняты, уборка их обойдёт."
    }
}
