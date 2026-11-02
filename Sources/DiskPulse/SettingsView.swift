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
        .padding(standalone ? 24 : 0)
        .frame(width: standalone ? 660 : nil)
        .frame(maxWidth: standalone ? nil : .infinity, alignment: .topLeading)
        .background(standalone ? Color.dpWindow : Color.clear)
        .onAppear {
            care.refresh()
            openAtLogin = LoginItem.isEnabled
        }
    }

    // MARK: - Группы

    private var cleanupGroup: some View {
        group(L("Автоуборка")) {
            row(L("Убирать в фоне"), L("Раз в 5 минут, даже когда DiskPulse закрыт"),
                Binding(get: { care.status?.auto.installed ?? false },
                        set: { care.setAuto($0) }))
            divider
            row(L("Глубокая автоочистка"), L("Только при запасе <20 ГБ; потребует пересборки"),
                Binding(get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }))
            divider
            row(L("Уведомления"), L("Когда места мало или уборка не успевает"),
                Binding(get: { care.status?.auto.notify ?? true },
                        set: { care.setNotify($0) }))
        }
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
            .padding(.vertical, 10)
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
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) {
                footerButtons
                Spacer(minLength: 12)
                footerNote
            }
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) { footerButtons }
                footerNote
            }
        }
    }

    @ViewBuilder private var footerButtons: some View {
        Button {
            NSWorkspace.shared.open(URL(fileURLWithPath: care.reportPath))
        } label: {
            Label(L("Открыть отчёт уборки"), systemImage: "doc.text")
        }
        .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))

        Button(L("Показать знакомство")) {
            NotificationCenter.default.post(name: Notification.Name("DiskPulse.showWelcome"), object: nil)
        }
        .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
    }

    private var footerNote: some View {
        Label(L("Очистка, закрытие вкладок и завершение процессов всегда требуют подтверждения."),
              systemImage: "lock.shield")
            .font(.system(size: 11))
            .foregroundColor(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var divider: some View {
        Rectangle().fill(Color.primary.opacity(0.07)).frame(height: 1)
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
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundColor(.primary.opacity(0.85))
                .padding(.leading, 4)
            VStack(spacing: 0) { content() }
                .padding(.horizontal, 14)
                .padding(.vertical, 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .pulseSurface(radius: 14)
        }
    }

    private func row(_ title: String, _ hint: String, _ isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 12.5, weight: .medium))
                Text(hint).font(.system(size: 11)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .toggleStyle(PulseSwitchStyle())
        .padding(.vertical, 10)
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
