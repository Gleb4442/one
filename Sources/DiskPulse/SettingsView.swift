import SwiftUI
import AppKit

/// Окно настроек (⌘,) и вкладка «Настройки» в управлении диском: сайдбар с одной скользящей подсветкой
/// и плавной сменой раздела (при «Уменьшить движение» — короткое проявление вместо подъёма).
struct SettingsView: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("showInDock") private var showInDock = false
    @AppStorage("interfaceLanguage") private var interfaceLanguage = "system"
    @State private var openAtLogin = false
    @State private var selectedSection: Section = SettingsView.snapshotSection

    /// Снимки вида (DISKPULSE_SNAPSHOT): DISKPULSE_SETTINGS_SECTION=0…4 открывает нужный раздел.
    private static var snapshotSection: Section {
        let env = ProcessInfo.processInfo.environment
        guard env["DISKPULSE_SNAPSHOT"] != nil, let raw = env["DISKPULSE_SETTINGS_SECTION"],
              let n = Int(raw), let section = Section(rawValue: n) else { return .cleanup }
        return section
    }
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// true — отдельное окно настроек (⌘,), false — страница внутри окна «Управление диском».
    var standalone = true

    fileprivate enum Section: Int, CaseIterable, Identifiable {
        case cleanup, notifications, agents, panel, updates
        var id: Int { rawValue }

        var title: String {
            switch self {
            case .cleanup: return L("Автоуборка")
            case .notifications: return L("Уведомления")
            case .agents: return L("Агенты")
            case .panel: return L("Панель")
            case .updates: return L("Обновления")
            }
        }
    }

    private var sectionTransition: AnyTransition {
        if reduceMotion { return .opacity }
        return .asymmetric(
            insertion: .opacity.combined(with: .offset(y: 10)),
            removal: .opacity
        )
    }

    private static let rowHeight: CGFloat = 34
    private static let rowGap: CGFloat = 2

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if standalone {
                HStack(spacing: 12) {
                    PulseBadge(systemName: "internaldrive.fill", size: 32)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("DiskPulse")
                            .font(.system(size: 14, weight: .semibold))
                        Text(L("Свободное место и автоуборка"))
                            .font(.system(size: 11))
                            .foregroundColor(.secondary)
                    }
                }
            }

            HStack(alignment: .top, spacing: 22) {
                sidebar
                    .frame(width: 196)
                    .frame(maxHeight: .infinity, alignment: .top)

                ZStack(alignment: .topLeading) {
                    sectionScroller
                        .id(selectedSection)
                        .transition(sectionTransition)
                }
                .frame(maxWidth: .infinity, maxHeight: standalone ? nil : .infinity, alignment: .topLeading)
                .clipped()
            }
            // Внутри окна «Управление диском» сайдбар тянется до низа окна, и нижние кнопки
            // едут вместе с его нижней гранью при изменении размера.
            .frame(minHeight: standalone ? 376 : 420, maxHeight: standalone ? nil : .infinity,
                   alignment: .topLeading)
        }
        .padding(standalone ? 20 : 0)
        .frame(width: standalone ? 664 : nil)
        .frame(maxWidth: standalone ? nil : .infinity, maxHeight: standalone ? nil : .infinity,
               alignment: .topLeading)
        .background(standalone ? AnyView(PulseWindowGlass()) : AnyView(Color.clear))
        .onAppear {
            care.refresh()
            openAtLogin = LoginItem.isEnabled
        }
    }

    // MARK: - Сайдбар

    /// Одна подсветка на весь список: она едет к выбранному разделу, а не появляется заново у каждого.
    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            ZStack(alignment: .topLeading) {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.primary.opacity(scheme == .dark ? 0.11 : 0.075))
                    .frame(height: Self.rowHeight)
                    .offset(y: CGFloat(selectedSection.rawValue) * (Self.rowHeight + Self.rowGap))
                    .animation(PulseMotion.slide(reduceMotion: reduceMotion), value: selectedSection)
                    .accessibilityHidden(true)

                VStack(alignment: .leading, spacing: Self.rowGap) {
                    ForEach(Section.allCases) { section in
                        SidebarCategoryRow(section: section, active: selectedSection == section,
                                           height: Self.rowHeight) {
                            guard selectedSection != section else { return }
                            withAnimation(PulseMotion.reveal(reduceMotion: reduceMotion)) {
                                selectedSection = section
                            }
                        }
                    }
                }
            }

            Spacer(minLength: 16)

            VStack(alignment: .leading, spacing: 2) {
                SidebarActionButton(title: L("Открыть отчёт уборки"), icon: "doc.text") {
                    NSWorkspace.shared.open(URL(fileURLWithPath: care.reportPath))
                }
                SidebarActionButton(title: L("Показать знакомство"), icon: "hand.wave") {
                    NotificationCenter.default.post(name: Notification.Name("DiskPulse.showWelcome"), object: nil)
                }
            }
        }
    }

    // MARK: - Разделы

    /// Встроенные настройки прокручивают только раздел; в снимках (ImageRenderer) прокрутки нет.
    @ViewBuilder
    private var sectionScroller: some View {
        if standalone || ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil {
            sectionPage
        } else {
            ScrollView {
                sectionPage
                    .padding(.bottom, 12)
            }
            .scrollIndicators(.never)
        }
    }

    /// Раздел целиком: крупный заголовок (и состояние справа), под ним одна карточка.
    private var sectionPage: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(selectedSection.title)
                    .font(.system(size: 20, weight: .bold))
                Spacer(minLength: 8)
            }
            sectionContent
        }
    }

    @ViewBuilder
    private var sectionContent: some View {
        switch selectedSection {
        case .cleanup:
            VStack(alignment: .leading, spacing: 10) {
                cleanupGroup
                Text(L("Только мусор по белому списку — пересоздаётся сам"))
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                    .padding(.horizontal, 4)
            }
        case .notifications:
            notificationsGroup
        case .agents:
            agentsGroup
        case .panel:
            panelGroup
        case .updates:
            updatesGroup
        }
    }

    private var cleanupGroup: some View {
        group(L("Автоуборка")) {
            row(L("Периодическая уборка"), periodicStatus,
                Binding(get: { care.status?.auto.installed ?? false },
                        set: { care.setAuto($0) }))
            divider
            row(L("Аварийный монитор"), pressureStatus,
                Binding(get: { care.status?.auto.pressure_loaded ?? false },
                        set: { care.setPressureMonitor($0) }))
            divider
            row(L("Автоочистка сборок"), L("При свободном месте <8 ГБ · только кэш"),
                Binding(get: { care.status?.auto.idle_build_cache ?? false },
                        set: { care.setIdleBuildCleanup($0) }))
                .disabled(care.status?.auto.installed != true)
            divider
            row(L("Глубокая автоочистка"), L("Только при запасе <20 ГБ; потребует пересборки"),
                Binding(get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }))
        }
    }

    private var notificationsGroup: some View {
        group(L("Уведомления")) {
            row(L("Уведомления"), L("Когда нужно моё действие"),
                Binding(get: { care.status?.auto.notify ?? true },
                        set: { care.setNotify($0) }))
            divider
            row(L("Сборки"), L("Сообщать, когда можно продолжить"),
                Binding(get: { care.status?.auto.notify_build_ready ?? false },
                        set: { care.setBuildReadyNotifications($0) }))
            divider
            HStack {
                Button {
                    PulseNotificationManager.shared.requestPermission()
                } label: {
                    HStack(spacing: 4) {
                        Text(L("Разрешить уведомления в macOS"))
                        Image(systemName: "chevron.right")
                            .font(.system(size: 8.5, weight: .bold))
                            .accessibilityHidden(true)
                    }
                }
                .buttonStyle(PulseLinkStyle())
                Spacer()
            }
            .padding(.vertical, 9)
        }
    }

    private var periodicStatus: String {
        guard let auto = care.status?.auto else { return L("Проверяем состояние…") }
        if auto.installed { return L("Работает · каждые 5 минут") }
        return auto.configured == true ? L("Настроена, но служба не загружена") : L("Выключена")
    }

    private var pressureStatus: String {
        guard let auto = care.status?.auto, let loaded = auto.pressure_loaded else {
            return L("Проверяем состояние…")
        }
        guard loaded else { return L("Служба не запущена") }
        guard auto.pressure_fresh == true else { return L("Служба загружена · нет свежих данных") }
        return auto.pressure_active_policy == true ? L("Работает · может очищать кэш") : L("Работает · наблюдение")
    }

    private var panelGroup: some View {
        group(L("Панель")) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(L("Язык"))
                        .font(.system(size: 13, weight: .semibold))
                    Text(L("Применяется сразу ко всем окнам"))
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                languagePicker
            }
            .padding(.vertical, 12)
            divider
            row(L("Открывать при входе"), L("DiskPulse появится в строке меню после перезагрузки"),
                Binding(get: { openAtLogin }, set: { LoginItem.set($0); openAtLogin = LoginItem.isEnabled }))
            divider
            row(L("Иконка в Dock"), L("Иначе только в строке меню"),
                Binding(get: { showInDock },
                        set: {
                            showInDock = $0
                            NSApp.setActivationPolicy($0 ? .regular : .accessory)
                        }))
        }
    }

    private var agentsGroup: some View {
        group(L("Агенты")) {
            AgentsSettingsRows(care: care)
                .padding(.vertical, 10)
        }
    }

    private var updatesGroup: some View {
        group(L("Обновления")) {
            UpdateSettingsRows()
                .padding(.vertical, 10)
        }
    }

    private var divider: some View {
        Rectangle().fill(Color.primary.opacity(0.07)).frame(height: 0.5)
    }

    @ViewBuilder private var languagePicker: some View {
        if ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil {
            languageButton
        } else {
            Menu {
                Button(L("Как в системе")) {
                    interfaceLanguage = "system"
                }
                Divider()
                ForEach(InterfaceLanguage.allCases) { language in
                    Button(language.nativeName) {
                        interfaceLanguage = language.rawValue
                    }
                }
            } label: {
                languageButton
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
        }
    }

    /// Карточка раздела. Подпись не рисуем: название раздела уже стоит крупно над карточкой.
    private func group<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(spacing: 0) { content() }
            .padding(.horizontal, 16)
            .padding(.vertical, 2)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(Color.primary.opacity(scheme == .dark ? 0.055 : 0.04))
            )
            .accessibilityElement(children: .contain)
            .accessibilityLabel(title)
    }

    private func row(_ title: String, _ hint: String, _ isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13, weight: .semibold))
                if !hint.isEmpty {
                    Text(hint).font(.system(size: 11.5)).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .toggleStyle(PulseSwitchStyle())
        .padding(.vertical, 12)
    }

    private var currentLanguageName: String {
        if interfaceLanguage == "system" {
            return L("Как в системе")
        }
        return InterfaceLanguage(rawValue: interfaceLanguage)?.nativeName ?? interfaceLanguage
    }

    private var languageButton: some View {
        HStack(spacing: 5) {
            Text(currentLanguageName)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundColor(.primary)
            Image(systemName: "chevron.up.chevron.down")
                .font(.system(size: 8.5, weight: .semibold))
                .foregroundColor(.secondary)
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 5)
        .background(Capsule(style: .continuous).fill(Color.primary.opacity(0.07)))
    }
}

/// Строка раздела в сайдбаре: тонкий значок и название. Подсветку выбранного рисует сам сайдбар.
private struct SidebarCategoryRow: View {
    let section: SettingsView.Section
    let active: Bool
    let height: CGFloat
    let action: () -> Void

    @State private var hover = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                icon
                    .frame(width: 20)
                    .accessibilityHidden(true)
                Text(section.title)
                    .font(.system(size: 13, weight: active ? .semibold : .medium))
                    .foregroundColor(active ? .primary : .secondary)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .frame(height: height)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.primary.opacity(hover && !active ? 0.04 : 0))
            )
            .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
        .animation(PulseMotion.slide(reduceMotion: reduceMotion), value: active)
        .accessibilityAddTraits(active ? .isSelected : [])
    }

    private var icon: some View {
        SettingsGlyph(kind: glyphKind, active: active, size: 18)
    }

    private var glyphKind: SettingsGlyph.Kind {
        switch section {
        case .cleanup: return .cleanup
        case .notifications: return .notifications
        case .agents: return .agents
        case .panel: return .panel
        case .updates: return .updates
        }
    }
}

private struct SidebarActionButton: View {
    let title: String
    let icon: String
    let action: () -> Void
    @State private var hover = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .regular))
                    .frame(width: 18)
                    .accessibilityHidden(true)
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .foregroundColor(.secondary.opacity(hover ? 1 : 0.85))
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .frame(minHeight: 30)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(Color.primary.opacity(hover ? 0.045 : 0))
            )
            .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
    }
}
