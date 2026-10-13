import SwiftUI
import AppKit

/// Окно настроек (⌘,): те же переключатели, что разбросаны по панели, в одном месте.
struct SettingsView: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("showInDock") private var showInDock = false
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                PulseBadge(systemName: "internaldrive.fill")
                VStack(alignment: .leading, spacing: 2) {
                    Text("DiskPulse")
                        .font(.system(size: 14, weight: .semibold))
                    Text(care.status?.headline ?? "Свободное место и автоуборка")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            group("Автоуборка") {
                row("Убирать в фоне", "Раз в 5 минут, даже когда DiskPulse закрыт",
                    Binding(get: { care.status?.auto.installed ?? false },
                            set: { care.setAuto($0) }))
                row("Глубокая автоочистка", "Только при запасе <20 ГБ; потребует пересборки",
                    Binding(get: { care.status?.auto.deep ?? false }, set: { care.setAutoDeep($0) }))
                row("Уведомления", "Когда места мало или уборка не успевает",
                    Binding(get: { care.status?.auto.notify ?? true },
                            set: { care.setNotify($0) }))
            }

            group("Панель") {
                Text("Очистка, закрытие вкладок и завершение процессов всегда требуют подтверждения.")
                    .font(.system(size: 10)).foregroundColor(.secondary)
                row("Иконка в Dock", "Иначе только в строке меню",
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
                    Text("Открыть отчёт уборки")
                }
            }
            .buttonStyle(PulseButtonStyle(prominent: false))
        }
        .padding(22)
        .frame(width: 380)
        .background(Color.dpWindow)
        .onAppear { care.refresh() }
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
}
