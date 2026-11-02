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
                Label(L("Движок автоуборки не найден — переустанови DiskPulse через ./install.sh"),
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 10))
                    .foregroundColor(.dpSignal)
            } else {
                header
                crisisBlock
                memoryLine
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
        HStack(alignment: .center, spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.dpRaised)
                    .frame(width: 28, height: 28)
                Image(systemName: levelIcon)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.primary)
            }
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(L("Автоуборка"))
                        .font(.system(size: 12.5, weight: .semibold))
                    StatusChip(text: levelTitle, attention: needsAttention)
                }
                Text(statusSubtitle)
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
            }
            Spacer(minLength: 4)
            Toggle("", isOn: Binding(
                get: { care.status?.auto.installed ?? false },
                set: { care.setAuto($0) }
            ))
            .toggleStyle(PulseSwitchStyle(compact: true))
            .labelsHidden()
            .help(L("Фоновая уборка раз в 5 минут через launchd — работает и при закрытом DiskPulse, без токенов"))
        }
    }

    /// Место кончается: сводка движка (сколько, как быстро, кто пишет, своп, что уже сделано)
    /// и что стоит на паузе. Кнопки паузы приходят панелью решений; здесь только объяснение.
    /// Текст движка — по-русски.
    @ViewBuilder
    private var crisisBlock: some View {
        let crisis = care.status?.crisis_explain
        let paused = (care.status?.throttle?.paused ?? []).compactMap(\.text)
        if crisis != nil || !paused.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text(L("МЕСТО КОНЧАЕТСЯ"))
                    .font(.system(size: 8.5, weight: .semibold))
                    .tracking(0.6)
                    .foregroundColor(.dpSignal)
                if let crisis {
                    ForEach(Array(crisis.lines.enumerated()), id: \.offset) { index, line in
                        Text(line)
                            .font(.system(size: index == 0 ? 11 : 10.5, weight: index == 0 ? .semibold : .regular))
                            .foregroundColor(index == 0 ? .primary : .secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    ForEach(Array(paused.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                Button(L("Что удалить…")) { care.spaceChecklistOpen = true }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                    .padding(.top, 2)
                    .disabled(care.isApplyingSpace)
            }
            .textSelection(.enabled)
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.dpRaised.opacity(0.6))
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
    }

    /// «Память: …» — уровень, своп и кто ест больше всех. Вопросы о закрытии
    /// программ приходят панелью решений; здесь только состояние.
    @ViewBuilder
    private var memoryLine: some View {
        if let m = care.status?.memory {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: m.needsAttention ? "memorychip.fill" : "memorychip")
                    .font(.system(size: 9.5))
                    .foregroundColor(m.needsAttention ? .dpSignal : .secondary)
                Text(EnginePresentation.memoryHeadline(m))
                    .font(.system(size: 10.5))
                    .foregroundColor(m.needsAttention ? .primary : .secondary)
                    .lineLimit(2)
            }
            .help(InterfaceLanguage.current == .russian ? (m.advice ?? []).joined(separator: "\n") : "")
        }
    }

    @ViewBuilder
    private var adviceList: some View {
        if let tips = care.status?.advice, let firstTip = tips.first, !firstTip.isEmpty {
            HStack(spacing: 6) {
                Image(systemName: "lightbulb.fill")
                    .font(.system(size: 9.5))
                    .foregroundColor(Color.dpSignal)
                Text(EnginePresentation.advice(care.status!, original: firstTip))
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(Color.dpRaised.opacity(0.6))
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
    }

    @ViewBuilder
    private var orphanList: some View {
        if let orphans = care.status?.activity.orphans, !orphans.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text(L("ФОНОВЫЕ ПРОЦЕССЫ"))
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
                        Spacer()
                        Button(L("Завершить")) { onAction(.killOrphan(o)) }
                            .buttonStyle(.plain)
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundColor(.dpInk)
                    }
                }
            }
        }
    }

    private var buttons: some View {
        HStack(spacing: 8) {
            Button {
                onAction(.cleanAll)
            } label: {
                HStack(spacing: 5) {
                    if care.isBusy {
                        ProgressView().controlSize(.mini)
                        Text(L("Чищу…"))
                    } else {
                        PulseSparkles(size: 12)
                        Text(L("Почистить безопасно"))
                    }
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
            .disabled(care.isBusy)

            Button(L("Глубже…")) { onAction(.cleanDeep) }
                .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                .disabled(care.isBusy)
                .help(L("Ещё сборки неактивных воркtree и симуляторы завершённых задач"))

            Button {
                care.copyReportForAgent()
            } label: {
                Image(systemName: "doc.on.clipboard")
            }
            .buttonStyle(PulseIconButtonStyle(size: 30))
            .help(L("Скопировать короткий отчёт для агента (report.md)"))

            Button {
                withAnimation(.easeInOut(duration: 0.18)) { showDetails.toggle() }
            } label: {
                Image(systemName: showDetails ? "chevron.up" : "clock.arrow.circlepath")
            }
            .buttonStyle(PulseIconButtonStyle(size: 30))
            .help(L("История чисток и уведомления"))
        }
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 6) {
            Divider().opacity(0.35).padding(.vertical, 2)

            Text(L("ПОСЛЕДНИЕ ЧИСТКИ"))
                .font(.system(size: 9, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            let rows = Array((care.status?.history ?? []).suffix(5).reversed())
            if rows.isEmpty {
                Text(L("Пока не было"))
                    .font(.system(size: 10))
                    .foregroundColor(.secondary)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, c in
                HStack(spacing: 6) {
                    Text(Self.time(c.ts))
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                    Text(Self.trigger(c.trigger))
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    Spacer()
                    Text("\(Self.gb(c.free_before)) → \(Self.gb(c.free_after))")
                        .font(.system(size: 10, design: .rounded))
                        .foregroundColor(.secondary)
                    Text("≈" + DiskCareBridge.bytes(c.freed_estimate ?? 0))
                        .font(.system(size: 10, weight: .semibold, design: .rounded))
                        .foregroundColor(.primary)
                        .frame(width: 60, alignment: .trailing)
                }
            }
            if let last = care.status?.last_clean {
                Text(DiskCareBridge.summary(last))
                    .font(.system(size: 10))
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(alignment: .leading, spacing: 6) {
                Toggle(isOn: Binding(
                    get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }
                )) {
                    Text(L("Разрешать глубокую автоочистку при запасе <20 ГБ (потребует пересборки)")).font(.system(size: 10))
                }.toggleStyle(PulseSwitchStyle(compact: true)).disabled(care.isBusy)
                Toggle(isOn: Binding(
                    get: { care.status?.auto.notify ?? true },
                    set: { care.setNotify($0) }
                )) {
                    Text(L("Уведомлять, когда места мало или чистка не помогает"))
                        .font(.system(size: 10))
                }
                .toggleStyle(PulseSwitchStyle(compact: true))
            }
            .padding(.top, 4)
        }
    }

    // MARK: - Подписи

    private var level: String { care.status?.level ?? "unknown" }

    private var levelTitle: String {
        switch level {
        case "ok": return L("Всё хорошо")
        case "tight": return L("Запас мал")
        case "low": return L("Мало места")
        case "refilling": return L("Не успевает")
        case "critical": return L("Авария")
        default: return L("Нет данных")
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

    private var statusSubtitle: String {
        guard let s = care.status else {
            return L("Статуса ещё нет — нажми «Почистить» или подожди тика")
        }
        var parts: [String] = []
        if let c = s.last_clean {
            parts.append(L("Последняя очистка: \(Self.time(c.ts)) (≈\(DiskCareBridge.bytes(c.freed_estimate ?? 0)))"))
        }
        if let r = s.rate_bytes_per_hour, abs(r) > 200_000_000 {
            parts.append(r < 0 ? L("Тает \(DiskCareBridge.bytes(-r))/ч") : L("Растёт \(DiskCareBridge.bytes(r))/ч"))
        }
        if parts.isEmpty {
            return levelTitle
        }
        return parts.joined(separator: " · ")
    }

    // Чистая функция: зовётся и из неизолированного DestructiveAction (Swift 6 / Xcode 16).
    nonisolated static func age(_ s: Int) -> String {
        if s < 3600 { return L("\(s / 60) мин") }
        if s < 2 * 86400 { return L("\(s / 3600) ч") }
        return L("\(s / 86400) дн.")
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
        case "app": return L("кнопка")
        case "watch": return L("авто")
        case "watch:emergency": return L("авария")
        case "routine": return L("плановая")
        case "hook": return L("сессия")
        default: return t
        }
    }

    static func gb(_ b: Int64?) -> String {
        guard let b else { return "?" }
        return String(format: "%.1f", Double(b) / 1_073_741_824)
    }

    /// Показывает только имя бинарника (напр. «python3»), скрывая личные аргументы и пути к скриптам
    static func shortCmd(_ cmd: String) -> String {
        let first = cmd.split(separator: " ").first.map(String.init) ?? cmd
        return (first as NSString).lastPathComponent
    }
}
