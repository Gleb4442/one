import SwiftUI
import AppKit

/// Окно настроек (⌘,) и вкладка «Настройки» в управлении диском: сайдбар со стилизованными бейджами и плавными переходами.
struct SettingsView: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("showInDock") private var showInDock = false
    @AppStorage("interfaceLanguage") private var interfaceLanguage = "system"
    @State private var openAtLogin = false
    @State private var selectedSection: Section = .cleanup
    @State private var transitionDirection: CGFloat = 1
    @Namespace private var sidebarNamespace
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

    private var switchAnimation: Animation {
        reduceMotion
            ? .easeOut(duration: 0.14)
            : .spring(response: 0.30, dampingFraction: 0.86)
    }

    private var sectionTransition: AnyTransition {
        if reduceMotion { return .opacity }
        return .asymmetric(
            insertion: .opacity
                .combined(with: .offset(y: transitionDirection * 10))
                .combined(with: .scale(scale: 0.985, anchor: .top)),
            removal: .opacity
                .combined(with: .offset(y: -transitionDirection * 8))
                .combined(with: .scale(scale: 0.99, anchor: .top))
        )
    }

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

            HStack(alignment: .top, spacing: 16) {
                sidebar
                    .frame(width: 208)

                ZStack(alignment: .topLeading) {
                    sectionContent
                        .id(selectedSection)
                        .transition(sectionTransition)
                }
                .frame(maxWidth: .infinity, alignment: .topLeading)
                .clipped()
            }
            .frame(minHeight: standalone ? 376 : 465, alignment: .topLeading)
            .animation(switchAnimation, value: selectedSection)
        }
        .padding(standalone ? 20 : 0)
        .frame(width: standalone ? 664 : nil)
        .frame(maxWidth: standalone ? nil : .infinity, alignment: .topLeading)
        .background(standalone ? AnyView(PulseWindowGlass()) : AnyView(Color.clear))
        .onAppear {
            care.refresh()
            openAtLogin = LoginItem.isEnabled
        }
    }

    // MARK: - Сайдбар

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Section.allCases) { section in
                SidebarCategoryRow(
                    section: section,
                    active: selectedSection == section,
                    namespace: sidebarNamespace
                ) {
                    guard selectedSection != section else { return }
                    transitionDirection = section.rawValue >= selectedSection.rawValue ? 1 : -1
                    withAnimation(switchAnimation) {
                        selectedSection = section
                    }
                }
            }

            Spacer(minLength: 16)

            divider
                .padding(.vertical, 6)
                .padding(.horizontal, 6)

            SidebarActionButton(title: L("Открыть отчёт уборки"), icon: "doc.text.fill") {
                NSWorkspace.shared.open(URL(fileURLWithPath: care.reportPath))
            }
            SidebarActionButton(title: L("Показать знакомство"), icon: "hand.wave.fill") {
                NotificationCenter.default.post(name: Notification.Name("DiskPulse.showWelcome"), object: nil)
            }
        }
    }

    // MARK: - Разделы

    @ViewBuilder
    private var sectionContent: some View {
        switch selectedSection {
        case .cleanup:
            VStack(alignment: .leading, spacing: 10) {
                cleanupGroup
                Text(L("Только мусор по белому списку — пересоздаётся сам"))
                    .font(.system(size: 11))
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
                        .font(.system(size: 12.5, weight: .medium))
                    Text(L("Применяется сразу ко всем окнам"))
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                languagePicker
            }
            .padding(.vertical, 9)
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
        Rectangle().fill(Color.primary.opacity(0.06)).frame(height: 1)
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

    private func group<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.system(size: 11, weight: .semibold))
                .foregroundColor(.secondary)
                .textCase(.uppercase)
                .padding(.leading, 2)
            VStack(spacing: 0) { content() }
                .padding(.horizontal, 14)
                .padding(.vertical, 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.dpRaised.opacity(scheme == .dark ? 0.45 : 0.5))
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func row(_ title: String, _ hint: String, _ isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 12.5, weight: .medium))
                if !hint.isEmpty {
                    Text(hint).font(.system(size: 10.5)).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .toggleStyle(PulseSwitchStyle())
        .padding(.vertical, 9)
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

/// Строка категории в сайдбаре настроек: стилизованный мини-бейдж и скользящая подложка.
private struct SidebarCategoryRow: View {
    let section: SettingsView.Section
    let active: Bool
    let namespace: Namespace.ID
    let action: () -> Void

    @State private var hover = false
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                SidebarSectionGlyph(section: section, active: active, hovered: hover)
                Text(section.title)
                    .font(.system(size: 12.5, weight: active ? .semibold : .medium))
                    .foregroundColor(active ? .primary : .secondary)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background {
                ZStack {
                    if active {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Color.dpRaised.opacity(scheme == .dark ? 0.78 : 0.96))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .strokeBorder(Color.primary.opacity(scheme == .dark ? 0.11 : 0.06), lineWidth: 1)
                            )
                            .shadow(color: Color.black.opacity(scheme == .dark ? 0.22 : 0.045), radius: 4, y: 1)
                            .matchedGeometryEffect(id: "settingsSidebarPill", in: namespace)
                    } else if hover {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Color.primary.opacity(0.04))
                    }
                }
            }
            .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
    }
}

/// Стилизованный монохромный бейдж для разделов настроек.
private struct SidebarSectionGlyph: View {
    let section: SettingsView.Section
    let active: Bool
    let hovered: Bool
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(badgeBackground)
                .overlay(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .strokeBorder(
                            Color.primary.opacity(active ? 0.08 : (scheme == .dark ? 0.08 : 0.05)),
                            lineWidth: 1
                        )
                )

            glyph
                .foregroundColor(active ? .dpOnInk : .primary.opacity(hovered ? 0.88 : 0.68))
                .scaleEffect(!reduceMotion && active ? 1.0 : 0.94)
        }
        .frame(width: 24, height: 24)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: active)
    }

    private var badgeBackground: some ShapeStyle {
        if active {
            return AnyShapeStyle(
                LinearGradient(
                    colors: [Color.dpInk, Color.dpInk.opacity(0.84)],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                )
            )
        }
        return AnyShapeStyle(Color.primary.opacity(hovered ? 0.09 : 0.055))
    }

    @ViewBuilder
    private var glyph: some View {
        switch section {
        case .cleanup:
            PulseSparkles(size: 12, variant: .astroid)
        case .notifications:
            Image(systemName: "bell.badge.fill")
                .font(.system(size: 11.5, weight: .semibold))
                .symbolRenderingMode(.hierarchical)
        case .agents:
            Image(systemName: "cpu.fill")
                .font(.system(size: 11.5, weight: .semibold))
                .symbolRenderingMode(.hierarchical)
        case .panel:
            Image(systemName: "macwindow.on.rectangle")
                .font(.system(size: 11, weight: .semibold))
                .symbolRenderingMode(.hierarchical)
        case .updates:
            Image(systemName: "arrow.down.circle.fill")
                .font(.system(size: 12, weight: .semibold))
                .symbolRenderingMode(.hierarchical)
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
            HStack(spacing: 8) {
                ZStack {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Color.primary.opacity(hover ? 0.09 : 0.05))
                    Image(systemName: icon)
                        .font(.system(size: 10.5, weight: .semibold))
                        .symbolRenderingMode(.hierarchical)
                        .foregroundColor(.primary.opacity(hover ? 0.9 : 0.68))
                }
                .frame(width: 20, height: 20)

                Text(title)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundColor(.primary.opacity(hover ? 0.95 : 0.84))
                    .lineLimit(1)
                Spacer(minLength: 4)
                Image(systemName: "chevron.right")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundColor(.secondary.opacity(hover ? 0.95 : 0.65))
                    .offset(x: !reduceMotion && hover ? 2 : 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(hover ? Color.primary.opacity(0.045) : Color.clear)
            )
            .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hover = $0 }
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
    }
}
