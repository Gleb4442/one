import SwiftUI
import AppKit

/// Карточка очистки: чем кончилась прошлая, одно замечание по делу, две кнопки
/// (безопасно и глубже — обе через окно подтверждения), история, фоновая уборка.
struct DiskCareCard: View {
    @ObservedObject var care: DiskCareBridge
    var onAction: (DestructiveAction) -> Void
    /// Очистку запустила «Глубже…» — блик бежит по ней, иначе по «Почистить».
    var deepRunning = false
    /// Открыть разделы панели, где видно, что занимает диск (сессии, сборки).
    var onShowDiskSections: (() -> Void)? = nil
    @State private var showDetails = false
    @State private var crisisExpanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            if care.engineMissing {
                Label(L("Движок автоуборки не найден — переустанови DiskPulse через ./install.sh"),
                      systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 11))
                    .foregroundColor(.dpSignal)
            } else {
                crisisBlock
                    .transition(.opacity.combined(with: .move(edge: .top)))
                if care.decisions.contains(where: \.isFresh) {
                    Button(L("Открыть решения")) {
                        NotificationCenter.default.post(name: Notification.Name("DiskPulse.openDecisions"), object: nil)
                    }
                    .buttonStyle(PulseLinkStyle())
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }
                buttons
                if care.isBusy {
                    cleaningProgress
                        .transition(.opacity.combined(with: .move(edge: .top)))
                } else {
                    caption
                        .transition(.opacity)
                }
                notice
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: care.status?.crisis_explain != nil)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: care.decisions.contains(where: \.isFresh))
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: currentNoticeKey)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: care.isBusy)
    }

    private var currentNoticeKey: String {
        switch currentNotice {
        case .memory: return "memory"
        case .nothingFound(let n): return "nothing-\(n)"
        case .orphans(let n): return "orphans-\(n)"
        case .advice(let s): return "advice-\(s)"
        case nil: return ""
        }
    }

    // MARK: - Части

    /// Под кнопками — одна тихая строка: чем кончилась прошлая чистка; если фон выключен — как включить.
    private var caption: some View {
        HStack(spacing: 5) {
            Text(lastCleanLine)
                .lineLimit(1)
                .truncationMode(.tail)
                .help(lastCleanLine)
            if care.status != nil, care.status?.auto.installed == false, !care.isBusy {
                Text("·")
                Button(L("Убирать в фоне")) { care.setAuto(true) }
                    .buttonStyle(PulseLinkStyle())
                    .fixedSize()
                    .help(L("Фоновая уборка раз в 5 минут через launchd — работает и при закрытом DiskPulse, без токенов"))
            }
        }
        .font(.system(size: 11))
        .foregroundColor(.secondary)
        .accessibilityElement(children: .combine)
    }

    /// «Последняя: 12:38, авто — ничего не найдено».
    private var lastCleanLine: String {
        guard let s = care.status else {
            return L("Статуса ещё нет — нажми «Почистить» или подожди тика")
        }
        guard let c = s.last_clean else { return L("Ещё не запускалась") }
        return L("Последняя: \(Self.time(c.ts)), \(Self.trigger(c.trigger))") + " — " + EnginePresentation.cleanResult(c)
    }

    /// Место кончается: одна компактная строка с кнопкой «Что удалить…» справа;
    /// подробности раскрываются по клику, чтобы блок не раздувал окно.
    @ViewBuilder
    private var crisisBlock: some View {
        let crisis = care.status?.crisis_explain
        let paused = (care.status?.throttle?.paused ?? []).compactMap(\.text)
        let lines = crisis?.lines ?? paused
        if !lines.isEmpty || crisis != nil {
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .center, spacing: 7) {
                    Circle()
                        .fill(Color.dpSignal)
                        .frame(width: 5, height: 5)
                    Text(Self.compactNumbers(lines.first ?? L("Место на диске заканчивается")))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.primary.opacity(0.9))
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: 4)
                    if lines.count > 1 {
                        Button {
                            withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) {
                                crisisExpanded.toggle()
                            }
                        } label: {
                            Image(systemName: "chevron.down")
                                .font(.system(size: 8.5, weight: .bold))
                                .rotationEffect(.degrees(crisisExpanded ? 180 : 0))
                        }
                        .buttonStyle(PulseIconButtonStyle(size: 20))
                        .pulseHelp(crisisExpanded ? L("Свернуть") : L("Подробнее"))
                    }
                    Button(L("Что удалить…")) { care.spaceChecklistOpen = true }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 22, expand: false))
                        .fixedSize()
                        .disabled(care.isApplyingSpace)
                }

                if crisisExpanded && lines.count > 1 {
                    PulseCappedScroll(height: 100) {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(Array(lines.enumerated()), id: \.offset) { index, line in
                                Text(Self.compactNumbers(line))
                                    .font(.system(size: index == 0 ? 11 : 10.5, weight: index == 0 ? .medium : .regular))
                                    .foregroundColor(index == 0 ? .primary : .secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .transition(.opacity)
                }
            }
            .textSelection(.enabled)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.dpSignal.opacity(0.06))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .strokeBorder(Color.dpSignal.opacity(0.16), lineWidth: 1)
            )
            .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: crisisExpanded)
        }
    }

    private var cleaningProgress: some View {
        VStack(alignment: .leading, spacing: 5) {
            PulseSweepBar(height: 2.5)
            Text(L("Идёт очистка…"))
                .font(.system(size: 11))
                .foregroundColor(.secondary)
        }
    }

    /// Убирает лишние знаки после запятой в строках вроде «11.9321 ГБ» → «11.9 ГБ».
    private static func compactNumbers(_ text: String) -> String {
        text.replacingOccurrences(of: #"(\d+[.,]\d)\d+"#, with: "$1", options: .regularExpression)
    }

    /// «Память: …» — уровень, своп и кто ест больше всех. Вопросы о закрытии
    /// программ приходят панелью решений; здесь только состояние.
    @ViewBuilder
    private var memoryLine: some View {
        if let m = care.status?.memory {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: m.needsAttention ? "memorychip.fill" : "memorychip")
                    .font(.system(size: 10))
                    .foregroundColor(m.needsAttention ? .dpSignal : .secondary)
                    .accessibilityHidden(true)
                Text(EnginePresentation.memoryHeadline(m))
                    .font(.system(size: 11.5))
                    .foregroundColor(m.needsAttention ? .primary : .secondary)
                    .lineLimit(2)
            }
            .help(InterfaceLanguage.current == .russian ? (m.advice ?? []).joined(separator: "\n") : "")
        }
    }

    /// Одно замечание — самое полезное сейчас, и всегда с действием рядом.
    /// Раньше здесь стояла общая подсказка, которая отсылала к скрытому списку.
    private enum Notice {
        case memory
        case nothingFound(Int)
        case orphans(Int)
        case advice(String)
    }

    private var currentNotice: Notice? {
        guard let s = care.status, !care.isBusy else { return nil }
        if s.memory?.needsAttention == true { return .memory }
        let streak = EnginePresentation.emptyCleanStreak(s)
        if streak >= 2, s.level != "ok", onShowDiskSections != nil { return .nothingFound(streak) }
        if !s.activity.orphans.isEmpty { return .orphans(s.activity.orphans.count) }
        if ["refilling", "critical"].contains(s.level), let first = s.advice.first, !first.isEmpty {
            return .advice(EnginePresentation.advice(s, original: first))
        }
        return nil
    }

    @ViewBuilder
    private var notice: some View {
        if let n = currentNotice {
            HStack(alignment: .center, spacing: 8) {
                switch n {
                case .memory:
                    memoryLine
                    Spacer(minLength: 0)
                case .nothingFound(let count):
                    noticeText(L("Последние чистки (\(count)) ничего не нашли — место занимает работа, а не мусор."))
                    if let show = onShowDiskSections {
                        noticeButton(L("Что занимает"), action: show)
                    }
                case .orphans(let count):
                    noticeText(L("Фоновых процессов без владельца: \(count)"))
                    noticeButton(L("Показать")) { showDetails = true }
                case .advice(let text):
                    noticeText(text)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func noticeText(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 11.5))
            .foregroundColor(.primary.opacity(0.75))
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func noticeButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 3) {
                Text(title)
                Image(systemName: "chevron.right").font(.system(size: 8.5, weight: .bold))
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(PulseLinkStyle())
        .fixedSize()
    }

    @ViewBuilder
    private var orphanList: some View {
        if let orphans = care.status?.activity.orphans, !orphans.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                Text(L("Фоновые процессы без владельца"))
                    .font(.system(size: 13, weight: .semibold))
                Text(L("Родительский процесс завершился, а этот остался. Завершайте, только если это не чужая живая задача."))
                    .font(.system(size: 11)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                ForEach(orphans) { o in
                    HStack(spacing: 8) {
                        Text(Self.shortCmd(o.cmd))
                            .font(.system(size: 12, weight: .medium))
                            .lineLimit(1)
                        Text("PID " + String(o.pid) + " · " + Self.age(o.age_s))
                            .font(.system(size: 11)).monospacedDigit()
                            .foregroundColor(.secondary)
                        Spacer()
                        Button(L("Завершить…")) {
                            showDetails = false
                            onAction(.killOrphan(o))
                        }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                    }
                }
            }
        }
    }

    private var buttons: some View {
        let cleaningSafe = care.isBusy && !deepRunning
        let cleaningDeep = care.isBusy && deepRunning
        return HStack(spacing: 8) {
            Button {
                onAction(.cleanAll)
            } label: {
                HStack(spacing: 6) {
                    if cleaningSafe {
                        PulseActivityIndicator(size: 13, tint: .dpOnInk)
                    }
                    Text(cleaningSafe ? L("Чищу…") : L("Почистить"))
                }
                .frame(minWidth: 84)
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false, busy: cleaningSafe))
            .disabled(care.isBusy)
            .help(L("Только мусор по белому списку — пересоздаётся сам"))

            Button {
                onAction(.cleanDeep)
            } label: {
                HStack(spacing: 6) {
                    if cleaningDeep {
                        PulseActivityIndicator(size: 13, tint: .dpInk)
                    }
                    Text(cleaningDeep ? L("Чищу…") : L("Глубже…"))
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false, busy: cleaningDeep))
            .disabled(care.isBusy)
            .help(L("Ещё сборки неактивных воркtree и симуляторы завершённых задач"))

            Spacer(minLength: 0)

            Button {
                showDetails.toggle()
            } label: {
                Image(systemName: "clock.arrow.circlepath")
            }
            .buttonStyle(PulseIconButtonStyle(size: 30))
            .pulseHelp(L("История чисток и фоновые процессы"))
            .popover(isPresented: $showDetails, arrowEdge: .bottom) {
                details
                    .frame(width: 380)
            }
        }
    }

    private var details: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(L("История чисток"))
                        .font(.system(size: 15, weight: .semibold))
                    Text(lastCleanLine)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
                Button { showDetails = false } label: { Image(systemName: "xmark") }
                    .buttonStyle(PulseIconButtonStyle(size: 24))
                    .accessibilityLabel(L("Закрыть подробности"))
            }
            .padding(.horizontal, 16)
            .padding(.top, 16)
            .padding(.bottom, 12)

            PulseCappedScroll(height: 300) {
                VStack(alignment: .leading, spacing: 12) {
                    if care.status?.memory != nil || !(care.status?.activity.orphans.isEmpty ?? true) {
                        VStack(alignment: .leading, spacing: 10) {
                            memoryLine
                            orphanList
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .pulseSurface()
                    }

                    VStack(alignment: .leading, spacing: 10) {
                        Text(L("Последние чистки"))
                            .font(.system(size: 12.5, weight: .semibold))
                        let rows = Array((care.status?.history ?? []).suffix(5).reversed())
                        if rows.isEmpty {
                            Text(L("Пока не было"))
                                .font(.system(size: 11.5)).foregroundStyle(.secondary)
                        }
                        ForEach(Array(rows.enumerated()), id: \.offset) { index, clean in
                            if index > 0 { Divider().opacity(0.4) }
                            HStack(alignment: .top, spacing: 12) {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(Self.time(clean.ts))
                                        .font(.system(size: 11.5, weight: .medium)).monospacedDigit()
                                    Text(Self.trigger(clean.trigger))
                                        .font(.system(size: 10.5)).foregroundStyle(.secondary)
                                }
                                Spacer(minLength: 4)
                                VStack(alignment: .trailing, spacing: 3) {
                                    Text(EnginePresentation.cleanResult(clean))
                                        .font(.system(size: 12, weight: (clean.freed_estimate ?? 0) > 0 ? .semibold : .regular))
                                        .foregroundStyle((clean.freed_estimate ?? 0) > 0 ? Color.primary : Color.secondary)
                                        .monospacedDigit()
                                    if let free = clean.free_after {
                                        Text(L("Свободно") + ": " + DiskCareBridge.bytes(free))
                                            .font(.system(size: 10.5)).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .pulseSurface()
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 12)
            }

            Divider().opacity(0.4)
            HStack(spacing: 10) {
                Text(L("Короткий отчёт для агента: что занимает диск и что уже сделано."))
                    .font(.system(size: 11)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                Button(L("Скопировать отчёт")) { care.copyReportForAgent() }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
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
