import SwiftUI
import AppKit

/// Окно настроек (⌘,): те же переключатели, что разбросаны по панели, в одном месте.
struct SettingsView: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("showInDock") private var showInDock = false
    @AppStorage("interfaceLanguage") private var interfaceLanguage = "system"
    @State private var openAtLogin = false
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                PulseBadge(systemName: "internaldrive.fill")
                VStack(alignment: .leading, spacing: 2) {
                    Text("DiskPulse")
                        .font(.system(size: 14, weight: .semibold))
                    Text(L("Свободное место и автоуборка"))
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            group(L("Язык интерфейса")) {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(L("Язык"))
                            .font(.system(size: 12, weight: .medium))
                        Text(L("Применяется сразу ко всем окнам"))
                            .font(.system(size: 10))
                            .foregroundColor(.secondary)
                    }
                    Spacer()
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
            }

            group(L("Автоуборка")) {
                row(L("Убирать в фоне"), L("Раз в 5 минут, даже когда DiskPulse закрыт"),
                    Binding(get: { care.status?.auto.installed ?? false },
                            set: { care.setAuto($0) }))
                row(L("Глубокая автоочистка"), L("Только при запасе <20 ГБ; потребует пересборки"),
                    Binding(get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }))
                row(L("Уведомления"), L("Когда места мало или уборка не успевает"),
                    Binding(get: { care.status?.auto.notify ?? true },
                            set: { care.setNotify($0) }))
            }

            group(L("Агенты")) {
                AgentsSettingsRows(care: care)
            }

            group(L("Обновления")) {
                UpdateSettingsRows()
            }

            group(L("Панель")) {
                Text(L("Очистка, закрытие вкладок и завершение процессов всегда требуют подтверждения."))
                    .font(.system(size: 10)).foregroundColor(.secondary)
                row(L("Открывать при входе"), L("DiskPulse появится в строке меню после перезагрузки"),
                    Binding(get: { openAtLogin }, set: { LoginItem.set($0); openAtLogin = LoginItem.isEnabled }))
                row(L("Иконка в Dock"), L("Иначе только в строке меню"),
                    Binding(get: { showInDock },
                            set: {
                                showInDock = $0
                                NSApp.setActivationPolicy($0 ? .regular : .accessory)
                            }))
            }

            Button {
                NSWorkspace.shared.open(URL(fileURLWithPath: care.reportPath))
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "doc.text")
                    Text(L("Открыть отчёт уборки"))
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: false))

            Button(L("Показать знакомство")) {
                NotificationCenter.default.post(name: Notification.Name("DiskPulse.showWelcome"), object: nil)
            }
            .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
        }
        .padding(22)
        .frame(width: 380)
        .background(Color.dpWindow)
        .onAppear {
            care.refresh()
            openAtLogin = LoginItem.isEnabled
        }
    }

    private func group<Content: View>(_ title: String, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title.uppercased())
                .font(.system(size: 9, weight: .semibold))
                .tracking(0.6)
                .foregroundColor(.secondary)
            VStack(spacing: 12) { content() }
                .padding(12)
                .pulseSurface()
        }
    }

    private func row(_ title: String, _ hint: String, _ isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 12, weight: .medium))
                Text(hint).font(.system(size: 10)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .toggleStyle(PulseSwitchStyle())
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
        .padding(.horizontal, 9)
        .padding(.vertical, 4.5)
        .background(Color.dpRaised)
        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
    }
}
