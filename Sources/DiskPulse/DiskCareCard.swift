import SwiftUI
import AppKit

/// Карточка автоуборки: что с диском, что ест место, что почищено, кнопки.
struct DiskCareCard: View {
    @ObservedObject var care: DiskCareBridge
    var onAction: (DestructiveAction) -> Void
    @State private var showDetails = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if care.engineMissing {
                Label("Движок автоуборки не найден — переустанови DiskPulse через ./install.sh",
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 10))
                    .foregroundColor(.dpSignal)
            } else {
                header
                if let facts = factsLine {
                    Text(facts)
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                        .lineLimit(2)
                }
                adviceList
                orphanList
                buttons
                if showDetails { details }
            }
        }
        .padding(12)
        .pulseSurface()
    }

    // MARK: - Части

    private var header: some View {
        HStack(alignment: .top, spacing: 10) {
            PulseBadge(systemName: levelIcon, size: 28)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text("Автоуборка")
                        .font(.system(size: 12.5, weight: .semibold))
                    StatusChip(text: levelTitle, attention: needsAttention)
                }
                Text(care.status?.headline ?? "Статуса ещё нет — нажми «Почистить» или подожди тика")
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 4)
            Toggle("", isOn: Binding(
                get: { care.status?.auto.installed ?? false },
                set: { care.setAuto($0) }
            ))
            .toggleStyle(PulseSwitchStyle(compact: true))
            .labelsHidden()
            .padding(.top, 2)
            .help("Фоновая уборка раз в 5 минут через launchd — работает и при закрытом DiskPulse, без токенов")
        }
    }

    @ViewBuilder
    private var adviceList: some View {
        if let tips = care.status?.advice, !tips.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Array(tips.prefix(3).enumerated()), id: \.offset) { _, tip in
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Circle()
                            .fill(Color.secondary.opacity(0.7))
                            .frame(width: 4, height: 4)
                            .alignmentGuide(.firstTextBaseline) { $0[.bottom] + 3 }
                        Text(LocalizedStringKey(tip))
                            .font(.system(size: 10.5))
                            .foregroundColor(.primary.opacity(0.8))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var orphanList: some View {
        if let orphans = care.status?.activity.orphans, !orphans.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text("ОСИРОТЕВШИЕ ПРОЦЕССЫ")
                    .font(.system(size: 8.5, weight: .semibold))
                    .tracking(0.6)
                    .foregroundColor(.secondary)
                ForEach(orphans.prefix(2)) { o in
                    HStack(spacing: 6) {
                        Text(String(o.pid) + " · " + Self.age(o.age_s))
                            .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        Text(Self.shortCmd(o.cmd))
                            .font(.system(size: 9.5))
                            .foregroundColor(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer()
                        Button("Завершить") { onAction(.killOrphan(o)) }
                            .buttonStyle(.plain)
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundColor(.dpInk)
                    }
                }
            }
        }
    }

    private var buttons: some View {
        HStack(spacing: 6) {
            Button {
                onAction(.cleanAll)
            } label: {
                HStack(spacing: 5) {
                    if care.isBusy {
                        ProgressView().controlSize(.mini).tint(.white)
                        Text("Чищу…")
                    } else {
                        Image(systemName: "sparkles")
                        Text("Почистить безопасно")
                    }
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 28))
            .disabled(care.isBusy)

            Button("Глубже…") { onAction(.cleanDeep) }
                .buttonStyle(PulseButtonStyle(prominent: false, height: 28))
                .frame(width: 92)
                .disabled(care.isBusy)
                .help("Ещё сборки неактивных воркtree и симуляторы завершённых задач")

            Button {
                care.copyReportForAgent()
            } label: {
                Image(systemName: "doc.on.clipboard")
            }
            .buttonStyle(PulseIconButtonStyle(size: 28))
            .help("Скопировать короткий отчёт для агента (report.md)")

            Button {
                withAnimation(.easeInOut(duration: 0.15)) { showDetails.toggle() }
            } label: {
                Image(systemName: showDetails ? "chevron.up" : "clock.arrow.circlepath")
            }
            .buttonStyle(PulseIconButtonStyle(size: 28))
            .help("История чисток и уведомления")
        }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("ПОСЛЕДНИЕ ЧИСТКИ")
                .font(.system(size: 8.5, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            let rows = Array((care.status?.history ?? []).suffix(5).reversed())
            if rows.isEmpty {
                Text("Пока не было")
                    .font(.system(size: 9.5))
                    .foregroundColor(.secondary)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, c in
                HStack(spacing: 6) {
                    Text(Self.time(c.ts))
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                    Text(Self.trigger(c.trigger))
                        .font(.system(size: 9.5))
                        .foregroundColor(.secondary)
                    Spacer()
                    Text("\(Self.gb(c.free_before)) → \(Self.gb(c.free_after))")
                        .font(.system(size: 9.5, design: .rounded))
                    Text("≈" + DiskCareBridge.bytes(c.freed_estimate ?? 0))
                        .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                        .foregroundColor(.primary)
                        .frame(width: 58, alignment: .trailing)
                }
            }
            if let last = care.status?.last_clean {
                Text(DiskCareBridge.summary(last))
                    .font(.system(size: 9.5))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Toggle(isOn: Binding(
                get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }
            )) {
                Text("Разрешать глубокую автоочистку при запасе <20 ГБ (потребует пересборки)").font(.system(size: 9.5))
            }.toggleStyle(PulseSwitchStyle(compact: true)).disabled(care.isBusy)
            Toggle(isOn: Binding(
                get: { care.status?.auto.notify ?? true },
                set: { care.setNotify($0) }
            )) {
                Text("Уведомлять, когда места мало или чистка не помогает")
                    .font(.system(size: 9.5))
            }
            .toggleStyle(PulseSwitchStyle(compact: true))
            .padding(.top, 2)
        }
        .padding(.top, 2)
    }

    // MARK: - Подписи

    private var level: String { care.status?.level ?? "unknown" }

    private var levelTitle: String {
        switch level {
        case "ok": return "Всё хорошо"
        case "tight": return "Запас мал"
        case "low": return "Мало места"
        case "refilling": return "Не успевает"
        case "critical": return "Авария"
        default: return "Нет данных"
        }
    }

    /// Единственный цветной сигнал карточки — тёплая точка у статуса.
    private var needsAttention: Bool {
        ["low", "refilling", "critical"].contains(level)
    }

    private var levelIcon: String {
        if care.isBusy { return "sparkles" }
        switch level {
        case "ok": return "checkmark.seal.fill"
        case "tight": return "gauge.with.dots.needle.67percent"
        case "low": return "exclamationmark.triangle.fill"
        case "refilling": return "arrow.down.right.circle.fill"
        case "critical": return "exclamationmark.octagon.fill"
        default: return "questionmark.circle"
        }
    }

    private var factsLine: String? {
        guard let s = care.status else { return nil }
        var parts: [String] = []
        parts.append(s.auto.installed ? "каждые 5 мин" : "выключена — включи тумблером")
        if let c = s.last_clean {
            parts.append("последняя \(Self.time(c.ts)) удалено ≈\(DiskCareBridge.bytes(c.freed_estimate ?? 0))")
        }
        if let r = s.rate_bytes_per_hour, abs(r) > 200_000_000 {
            parts.append(r < 0 ? "тает \(DiskCareBridge.bytes(-r))/ч" : "растёт \(DiskCareBridge.bytes(r))/ч")
        }
        let a = s.activity
        var busy: [String] = []
        if a.builds > 0 { busy.append("сборок \(a.builds)") }
        if a.booted_sims > 0 { busy.append("симуляторов \(a.booted_sims)") }
        let sessions = max(a.live_jobs, a.claude_sessions ?? 0)
        if sessions > 0 { busy.append("сессий Claude \(sessions)") }
        // При «не успевает» заголовок уже называет, кто ест место.
        if !busy.isEmpty && s.level != "refilling" { parts.append(busy.joined(separator: ", ")) }
        return parts.joined(separator: " · ")
    }

    // Чистая функция: зовётся и из неизолированного DestructiveAction (Swift 6 / Xcode 16).
    nonisolated static func age(_ s: Int) -> String {
        if s < 3600 { return "\(s / 60) мин" }
        if s < 2 * 86400 { return "\(s / 3600) ч" }
        return "\(s / 86400) дн."
    }

    static func time(_ iso: String) -> String {
        // "2026-10-12T17:41:49" → "17:41" сегодня, иначе "12.10 17:41"
        let parts = iso.split(separator: "T")
        guard parts.count == 2 else { return iso }
        let hm = String(parts[1].prefix(5))
        let today = ISO8601DateFormatter.string(from: Date(), timeZone: .current, formatOptions: [.withFullDate])
        if parts[0] == today { return hm }
        let d = parts[0].split(separator: "-")
        return d.count == 3 ? "\(d[2]).\(d[1]) \(hm)" : hm
    }

    static func trigger(_ t: String) -> String {
        switch t {
        case "app": return "кнопка"
        case "watch": return "авто"
        case "watch:emergency": return "авария"
        case "routine": return "плановая"
        case "hook": return "сессия"
        default: return t
        }
    }

    static func gb(_ b: Int64?) -> String {
        guard let b else { return "?" }
        return String(format: "%.1f", Double(b) / 1_073_741_824)
    }

    /// «/Applications/Xcode.app/…/MacOS/Python ~/x.py» (полный путь) → «Python ~/x.py»
    static func shortCmd(_ cmd: String) -> String {
        let home = NSHomeDirectory()
        var parts = cmd.split(separator: " ", maxSplits: 1).map(String.init)
        if let exe = parts.first { parts[0] = (exe as NSString).lastPathComponent }
        return parts.joined(separator: " ").replacingOccurrences(of: home, with: "~")
    }
}
