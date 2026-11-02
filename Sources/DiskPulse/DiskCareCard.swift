import SwiftUI
import AppKit

/// Карточка автоуборки: что с диском, что ест место, что почищено, кнопки.
struct DiskCareCard: View {
    @ObservedObject var care: DiskCareBridge
    var onAction: (DestructiveAction) -> Void
    var showsActivity = true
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
                if care.status?.memory?.needsAttention == true { memoryLine }
                adviceList
                buttons
                backgroundToggle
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
                if care.isBusy && showsActivity {
                    PulseActivityIndicator(size: 22)
                        .transition(.opacity)
                } else {
                    PulseSparkles(size: 17)
                        .foregroundColor(.primary)
                }
            }
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(L("Очистка"))
                        .font(.system(size: 12.5, weight: .semibold))
                }
                Text(statusSubtitle)
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
                    .lineLimit(2)
            }
            Spacer(minLength: 4)
        }
    }

    private var backgroundToggle: some View {
        Toggle(isOn: Binding(
                get: { care.status?.auto.installed ?? false },
                set: { care.setAuto($0) }
        )) {
            Text(L("Убирать в фоне"))
                .font(.system(size: 11))
                .foregroundColor(.secondary)
        }
        .toggleStyle(PulseSwitchStyle())
        .help(L("Фоновая уборка раз в 5 минут через launchd — работает и при закрытом DiskPulse, без токенов"))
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
                    .font(.system(size: 12))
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
                        Text(L("Чищу…"))
                    } else {
                        Text(L("Почистить безопасно"))
                    }
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 34, expand: true))
            .disabled(care.isBusy)

            Button {
                showDetails.toggle()
            } label: {
                HStack(spacing: 5) {
                    Text(L("Подробнее"))
                    Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold))
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: false, height: 34, expand: false))
            .popover(isPresented: $showDetails, arrowEdge: .bottom) {
                details
                    .frame(width: 420, height: 480)
            }
        }
    }

    private var details: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(L("Очистка"))
                        .font(.system(size: 18, weight: .semibold))
                    Text(statusSubtitle)
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
                Button { showDetails = false } label: { Image(systemName: "xmark") }
                    .buttonStyle(PulseIconButtonStyle(size: 26))
                    .accessibilityLabel(L("Закрыть подробности"))
            }
            .padding(20)

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if care.status?.memory != nil || !(care.status?.activity.orphans.isEmpty ?? true) {
                        VStack(alignment: .leading, spacing: 12) {
                            memoryLine
                            orphanList
                        }
                        .padding(14)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .pulseSurface()
                    }

                    VStack(alignment: .leading, spacing: 12) {
                        Text(L("Последние чистки"))
                            .font(.system(size: 13, weight: .semibold))
                        let rows = Array((care.status?.history ?? []).suffix(5).reversed())
                        if rows.isEmpty {
                            Text(L("Пока не было"))
                                .font(.system(size: 12)).foregroundStyle(.secondary)
                        }
                        ForEach(Array(rows.enumerated()), id: \.offset) { index, clean in
                            if index > 0 { Divider().opacity(0.4) }
                            HStack(alignment: .top, spacing: 16) {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(Self.time(clean.ts))
                                        .font(.system(size: 12, weight: .medium)).monospacedDigit()
                                    Text(Self.trigger(clean.trigger))
                                        .font(.system(size: 11)).foregroundStyle(.secondary)
                                }
                                Spacer(minLength: 4)
                                VStack(alignment: .trailing, spacing: 4) {
                                    Text(clean.freed_estimate.map { "≈" + DiskCareBridge.bytes($0) } ?? "—")
                                        .font(.system(size: 13, weight: .semibold)).monospacedDigit()
                                    if let free = clean.free_after {
                                        Text(L("Свободно") + ": " + DiskCareBridge.bytes(free))
                                            .font(.system(size: 11)).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .pulseSurface()
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 16)
            }

            Divider().opacity(0.4)
            VStack(alignment: .leading, spacing: 12) {
                Text(L("«Глубже…» найдёт скрытые кэши программ, старые логи и установщики."))
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 10) {
                    Button(L("Глубже…")) {
                        showDetails = false
                        onAction(.cleanDeep)
                    }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 36))
                    .disabled(care.isBusy)
                    Button(L("Скопировать отчёт")) { care.copyReportForAgent() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 36))
                }
            }
            .padding(20)
        }
        .background(Color.dpWindow)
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
        case "app", "manual": return L("вручную")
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
