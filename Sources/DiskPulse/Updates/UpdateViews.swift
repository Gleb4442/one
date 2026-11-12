import SwiftUI
import AppKit

// Update UI. Views only call UpdateController actions; installing, verifying and network live there.

extension Notification.Name {
    static let diskPulseOpenUpdate = Notification.Name("DiskPulse.openUpdate")
}

enum UpdateText {
    static func date(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: InterfaceLanguage.current.rawValue)
        formatter.doesRelativeDateFormatting = true
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }

    static func day(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: InterfaceLanguage.current.rawValue)
        formatter.dateStyle = .medium
        formatter.timeStyle = .none
        return formatter.string(from: date)
    }

    @MainActor static func phase(_ updates: UpdateController) -> String {
        switch updates.phase {
        case .checking: return L("Проверяю…")
        case .downloading(let value): return L("Загрузка \(Int((value * 100).rounded()))%")
        case .verifying: return L("Проверяю подпись…")
        case .installing: return L("Устанавливаю…")
        case .failed(let error): return L("Не удалось обновить: \(L(error.message))")
        case .available:
            return updates.manifest.map { L("Доступна версия \($0.version)") } ?? ""
        case .upToDate: return L("Установлена последняя версия")
        case .idle:
            return updates.lastChecked.map { L("Последняя проверка: \(date($0))") } ?? ""
        }
    }

    static func progress(_ phase: UpdateController.Phase) -> Double? {
        switch phase {
        case .downloading(let value): return value
        case .verifying, .installing: return 1
        default: return nil
        }
    }

    /// The first meaningful line of the release notes, for the compact banner.
    static func headline(_ notes: String) -> String {
        notes.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty && !$0.hasPrefix("#") }
            .map { $0.hasPrefix("- ") ? String($0.dropFirst(2)) : $0 } ?? ""
    }
}

/// Release notes from CHANGELOG: `### Heading`, `- item`, paragraphs with inline markdown. No images, no remote content.
struct ReleaseNotesText: View {
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(text.split(separator: "\n", omittingEmptySubsequences: true).enumerated()), id: \.offset) { _, raw in
                let line = raw.trimmingCharacters(in: .whitespaces)
                if line.hasPrefix("#") {
                    Text(line.drop(while: { $0 == "#" }).trimmingCharacters(in: .whitespaces))
                        .font(.system(size: 11.5, weight: .semibold))
                        .padding(.top, 4)
                } else if line.hasPrefix("- ") || line.hasPrefix("* ") {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text("•").foregroundColor(.secondary)
                        inline(String(line.dropFirst(2)))
                    }
                } else {
                    inline(line)
                }
            }
        }
        .font(.system(size: 11.5))
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func inline(_ value: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return Text((try? AttributedString(markdown: value, options: options)) ?? AttributedString(value))
    }
}

/// Compact card for the menu-bar panel and the management window.
struct UpdateBanner: View {
    @ObservedObject var updates: UpdateController = .shared

    var body: some View {
        if let banner = updates.banner {
            content(banner)
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .pulseSurface()
                .transition(.opacity.combined(with: .move(edge: .top)))
        }
    }

    @ViewBuilder
    private func content(_ banner: UpdateController.Banner) -> some View {
        switch banner {
        case .consent:
            VStack(alignment: .leading, spacing: 8) {
                header("arrow.triangle.2.circlepath", L("Проверять обновления автоматически?"))
                Text(L("DiskPulse будет раз в день спрашивать GitHub о новой версии. Ничего о вас и вашем Mac не отправляется."))
                    .font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 8) {
                    Button(L("Включить")) { updates.setAutoCheck(true) }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                    Button(L("Не сейчас")) { updates.deferConsent() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                }
            }
        case .available(let manifest):
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    header("arrow.down.circle.fill", L("Доступна версия \(manifest.version)"))
                    if manifest.critical { StatusChip(text: L("Важное обновление безопасности"), attention: true) }
                    Spacer(minLength: 4)
                    closeButton { updates.remindLater() }
                }
                let headline = UpdateText.headline(manifest.notes(for: .current))
                if !headline.isEmpty {
                    Text(headline).font(.system(size: 10.5)).foregroundColor(.secondary).lineLimit(2)
                }
                HStack(spacing: 8) {
                    primaryAction
                    Button(L("Подробнее")) { openWindow() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                }
            }
        case .working:
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    header("arrow.down.circle", UpdateText.phase(updates))
                    Spacer()
                    if case .downloading = updates.phase {
                        Button(L("Отмена")) { updates.cancel() }
                            .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                    }
                }
                if let progress = UpdateText.progress(updates.phase) {
                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            Capsule()
                                .fill(Color.primary.opacity(0.12))
                                .frame(height: 5)
                            Capsule()
                                .fill(Color.primary)
                                .frame(width: max(5, geo.size.width * CGFloat(min(1.0, max(0.0, progress)))), height: 5)
                        }
                    }
                    .frame(height: 5)
                }
            }
        case .failed(let error):
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    header("exclamationmark.triangle", L("Не удалось обновить: \(L(error.message))"))
                    Spacer(minLength: 4)
                    closeButton { updates.remindLater() }
                }
                HStack(spacing: 8) {
                    if error == .network || error == .cleaningInProgress {
                        Button(L("Повторить")) { updates.install() }
                            .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                    }
                    Button(L("Скачать вручную")) { updates.openReleasePage() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                }
            }
        case .updated(let record):
            HStack(spacing: 8) {
                header("checkmark.seal.fill", L("Обновлено до \(record.to)"))
                Spacer(minLength: 4)
                if record.notes?.isEmpty == false {
                    Button(L("Что нового")) { openWindow() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                }
                Button(L("Понятно")) { updates.dismissUpdatedBanner() }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
            }
        }
    }

    @ViewBuilder
    private var primaryAction: some View {
        if updates.installBlocker == nil {
            Button(L("Обновить и перезапустить")) { updates.install() }
                .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
        } else {
            Button(L("Скачать вручную")) { updates.openReleasePage() }
                .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
        }
    }

    private func header(_ icon: String, _ title: String) -> some View {
        HStack(spacing: 7) {
            Image(systemName: icon).font(.system(size: 12, weight: .semibold))
            Text(title).font(.system(size: 12, weight: .semibold)).lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func closeButton(_ action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(systemName: "xmark") }
            .buttonStyle(PulseIconButtonStyle(size: 20))
            .help(L("Позже"))
    }

    private func openWindow() {
        NotificationCenter.default.post(name: .diskPulseOpenUpdate, object: nil)
    }
}

/// Rows of the «Обновления» group in Settings.
struct UpdateSettingsRows: View {
    @ObservedObject var updates: UpdateController = .shared

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(L("Версия \(updates.currentVersionText)"))
                        .font(.system(size: 12, weight: .medium))
                    let status = UpdateText.phase(updates)
                    if !status.isEmpty {
                        Text(status).font(.system(size: 10)).foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                Spacer()
                if updates.isWorking, UpdateText.progress(updates.phase) == nil { ProgressView().controlSize(.small) }
            }
            if updates.config.isConfigured {
                Toggle(isOn: Binding(get: { updates.autoCheck ?? false }, set: { updates.setAutoCheck($0) })) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(L("Проверять автоматически")).font(.system(size: 12, weight: .medium))
                        Text(L("Ежедневный запрос к GitHub"))
                            .font(.system(size: 10)).foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .toggleStyle(PulseSwitchStyle())
            } else {
                Text(L(updates.installBlocker?.message ?? "Обновления не настроены в этой сборке"))
                    .font(.system(size: 10)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                if updates.manifest != nil {
                    Button(L("Подробнее")) { NotificationCenter.default.post(name: .diskPulseOpenUpdate, object: nil) }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                } else {
                    Button(L("Проверить сейчас")) { updates.checkNow(userInitiated: true) }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                        .disabled(updates.isWorking || !updates.config.isConfigured)
                }
                Button(L("Все версии на GitHub")) { updates.openReleasePage() }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
            }
            if !updates.history.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text(L("История обновлений")).font(.system(size: 10, weight: .semibold)).foregroundColor(.secondary)
                    ForEach(Array(updates.history.suffix(3).reversed().enumerated()), id: \.offset) { _, record in
                        Text("\(record.from) → \(record.to) · \(UpdateText.day(record.date))")
                            .font(.system(size: 10, design: .monospaced)).foregroundColor(.secondary)
                    }
                }
            }
        }
    }
}

/// «Обновление DiskPulse»: full release notes, progress, and every choice (update / later / skip).
struct UpdateWindowView: View {
    @ObservedObject var updates: UpdateController = .shared
    var onClose: () -> Void = {}

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                PulseBadge(systemName: "arrow.down.circle")
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: 15, weight: .semibold))
                    Text(subtitle).font(.system(size: 11)).foregroundColor(.secondary)
                }
                Spacer()
                if let manifest = updates.manifest, manifest.critical {
                    StatusChip(text: L("Важное обновление безопасности"), attention: true)
                }
            }

            if let notes, !notes.isEmpty {
                PulseCappedScroll(height: 280) {
                    ReleaseNotesText(text: notes).padding(14)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.dpRaised.opacity(0.4))
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            } else if case .checking = updates.phase {
                HStack(spacing: 10) {
                    PulseActivityIndicator(size: 18)
                    Text(UpdateText.phase(updates))
                        .font(.system(size: 12, weight: .medium))
                        .foregroundColor(.secondary)
                        .pulseShimmer(true)
                }
                .padding(.vertical, 2)
            } else if case .failed = updates.phase {
                EmptyView()
            } else {
                let status = UpdateText.phase(updates)
                if !status.isEmpty {
                    Text(status)
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
            }

            if let progress = UpdateText.progress(updates.phase) {
                VStack(alignment: .leading, spacing: 6) {
                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            Capsule()
                                .fill(Color.primary.opacity(0.12))
                                .frame(height: 6)
                            Capsule()
                                .fill(Color.primary)
                                .frame(width: max(6, geo.size.width * CGFloat(min(1.0, max(0.0, progress)))), height: 6)
                        }
                    }
                    .frame(height: 6)
                    Text(UpdateText.phase(updates)).font(.system(size: 11, weight: .medium, design: .rounded)).foregroundColor(.secondary)
                }
            } else if case .failed = updates.phase {
                Text(UpdateText.phase(updates)).font(.system(size: 11.5)).foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            } else if updates.manifest != nil, let blocker = updates.installBlocker {
                Text(L(blocker.message)).font(.system(size: 10.5)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if updates.manifest != nil {
                Label(L("Обновление скачивается только с GitHub и проверяется подписью разработчика перед установкой."),
                      systemImage: "lock.shield")
                    .font(.system(size: 10)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            buttons
        }
        .padding(22)
        .frame(minWidth: 480)
        .fixedSize(horizontal: false, vertical: true)
        .background(Color.dpWindow)
    }

    private var title: String {
        if let manifest = updates.manifest { return L("Доступна версия \(manifest.version)") }
        if let record = updates.justUpdated { return L("Обновлено до \(record.to)") }
        return L("Обновление DiskPulse")
    }

    private var subtitle: String {
        var parts = [L("Сейчас установлена \(updates.currentVersionText)")]
        if let date = updates.manifest?.publishedDate { parts.append(UpdateText.day(date)) }
        return parts.joined(separator: " · ")
    }

    private var notes: String? {
        if let manifest = updates.manifest { return manifest.notes(for: .current) }
        return updates.justUpdated?.notes
    }

    @ViewBuilder
    private var buttons: some View {
        HStack(spacing: 8) {
            if updates.manifest != nil {
                if !(updates.manifest?.critical ?? false) {
                    Button(L("Пропустить эту версию")) { updates.skipOfferedVersion(); onClose() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                        .disabled(updates.isWorking)
                }
                Spacer()
                if case .downloading = updates.phase {
                    Button(L("Отмена")) { updates.cancel() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                } else {
                    Button(L("Позже")) { updates.remindLater(); onClose() }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                        .disabled(updates.isWorking)
                }
                if updates.installBlocker == nil {
                    Button(L("Обновить и перезапустить")) { updates.install() }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                        .disabled(updates.isWorking)
                } else {
                    Button(L("Скачать вручную")) { updates.openReleasePage() }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                }
            } else {
                Button(L("Все версии на GitHub")) { updates.openReleasePage() }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                Spacer()
                if updates.justUpdated != nil {
                    Button(L("Понятно")) { updates.dismissUpdatedBanner(); onClose() }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                } else {
                    Button(L("Проверить сейчас")) { updates.checkNow(userInitiated: true) }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                        .disabled(updates.isWorking || !updates.config.isConfigured)
                }
            }
        }
    }
}
