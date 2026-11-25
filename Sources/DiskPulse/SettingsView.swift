import SwiftUI
import AppKit

/// Окно настроек (⌘,): те же переключатели, что разбросаны по панели, в одном месте.
struct SettingsView: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("showInDock") private var showInDock = false
    @AppStorage("interfaceLanguage") private var interfaceLanguage = "system"
    @State private var openAtLogin = false
    @Environment(\.colorScheme) private var scheme

    /// true — отдельное окно настроек (⌘,), false — страница внутри окна «Управление диском».
    var standalone = true

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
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

            // Две колонки: слева — что делает DiskPulse, справа — с кем он работает.
            HStack(alignment: .top, spacing: 16) {
                VStack(spacing: 16) { cleanupGroup; panelGroup }
                    .frame(maxWidth: .infinity, alignment: .top)
                VStack(spacing: 16) { agentsGroup; updatesGroup }
                    .frame(maxWidth: .infinity, alignment: .top)
            }

            footer
        }
        .padding(standalone ? 20 : 0)
        .frame(width: standalone ? 640 : nil)
        .frame(maxWidth: standalone ? nil : .infinity, alignment: .topLeading)
        .background(standalone ? AnyView(PulseWindowGlass()) : AnyView(Color.clear))
        .onAppear {
            care.refresh()
            openAtLogin = LoginItem.isEnabled
        }
    }

    // MARK: - Группы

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
            divider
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
            .padding(.vertical, 8)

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
                }
                Spacer()
                languagePicker
            }
            .padding(.vertical, 8)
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

    private var footer: some View {
        HStack(spacing: 12) {
            Button {
                NSWorkspace.shared.open(URL(fileURLWithPath: care.reportPath))
            } label: {
                Label(L("Открыть отчёт уборки"), systemImage: "doc.text")
            }
            .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))

            Button {
                NotificationCenter.default.post(name: Notification.Name("DiskPulse.showWelcome"), object: nil)
            } label: {
                Label(L("Показать знакомство"), systemImage: "hand.wave")
            }
            .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))

            Spacer()
        }
        .padding(.top, 4)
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
        .padding(.vertical, 8)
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
