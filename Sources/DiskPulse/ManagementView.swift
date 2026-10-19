import SwiftUI

/// The Dock opens this persistent workspace; menu-bar quick actions remain in ContentView.
struct ManagementView: View {
    @ObservedObject var monitor: DiskMonitor
    var body: some View {
        LocalizedRoot {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(L("Управление диском"))
                            .font(.system(size: 27, weight: .semibold))
                        Text(L("Обзор, настройки и история. Быстрые действия — в строке меню."))
                            .foregroundStyle(.secondary)
                    }
                    UpdateBanner()
                    HStack(alignment: .top, spacing: 16) {
                        VStack(alignment: .leading, spacing: 14) {
                            Label(L("Обзор диска"), systemImage: "internaldrive")
                                .font(.headline)
                            Text(monitor.diskInfo.freeFormatted)
                                .font(.system(size: 32, weight: .semibold, design: .rounded))
                            Text(L("Свободно"))
                                .foregroundStyle(.secondary)
                            ProgressView(value: monitor.diskInfo.usedPercentage)
                            Text(L("\(monitor.diskInfo.usedFormatted) из \(monitor.diskInfo.totalFormatted)"))
                                .font(.caption).foregroundStyle(.secondary)
                            Divider()
                            Text(L("Последние чистки"))
                                .font(.headline)
                            if let history = monitor.care.status?.history, !history.isEmpty {
                                ForEach(Array(history.suffix(5).reversed().enumerated()), id: \.offset) { _, clean in
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(DiskCareCard.time(clean.ts)).font(.caption)
                                        Text(DiskCareBridge.summary(clean)).font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                }
                            } else {
                                Text(L("Пока не было")).foregroundStyle(.secondary)
                            }
                            Button(L("Обновить")) {
                                monitor.refreshQuickStats()
                                monitor.care.refresh()
                            }
                            .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                        }
                        .padding(20)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .pulseSurface()
                        SettingsView(care: monitor.care)
                    }
                    Button {
                        NotificationCenter.default.post(name: Notification.Name("DiskPulse.openQuickPanel"), object: nil)
                    } label: {
                        Label(L("Быстрые действия"), systemImage: "menubar.rectangle")
                    }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 32, expand: false))
                    Label(L("Все данные обрабатываются на этом Mac"), systemImage: "lock.shield")
                        .font(.caption).foregroundStyle(.secondary)
                }
                .padding(28)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.dpWindow)
        }
    }
}
