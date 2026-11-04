import SwiftUI
import AppKit

/// Overview is for decisions; preferences live on their own page.
struct ManagementView: View {
    @ObservedObject var monitor: DiskMonitor
    /// 0 — обзор, 2 — очистка (та же панель, встроенная), 1 — настройки.
    @State private var selectedPage: Int

    init(monitor: DiskMonitor, initialPage: Int = 0) {
        self.monitor = monitor
        self._selectedPage = State(initialValue: initialPage)
    }
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorScheme) private var scheme
    @State private var confirmShown = false

    var body: some View {
        LocalizedRoot {
            content
                .blur(radius: confirmShown && !reduceTransparency ? 18 : 0)
                .onPreferenceChange(ConfirmShownKey.self) { confirmShown = $0 }
                .overlayPreferenceValue(ConfirmOverlayKey.self) { item in
                    ZStack {
                        if let item {
                            ConfirmBackdrop(onDismiss: item.dismiss) { item.content }
                        }
                    }
                    .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: item)
                }
        }
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .center, spacing: 16) {
                Text(L("Управление диском"))
                    .font(.system(size: 22, weight: .semibold))
                Spacer(minLength: 12)
                PulseSegmented(items: [
                    .init(id: 0, title: L("Обзор диска")),
                    .init(id: 2, title: L("Очистка")),
                    .init(id: 1, title: L("Настройки")),
                ], selection: $selectedPage, height: 30, fontSize: 12.5)
                .frame(width: 360)
            }

            if ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil {
                switch selectedPage {
                case 2:
                    ContentView(monitor: monitor, onClose: { selectedPage = 0 }, isEmbedded: true)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 6)
                        .pulseSurface(radius: 18)
                case 1:
                    SettingsView(care: monitor.care, standalone: false)
                        .frame(maxWidth: .infinity)
                default:
                    overview
                }
            } else {
                ScrollView {
                    switch selectedPage {
                    case 2:
                        ContentView(monitor: monitor, onClose: { selectedPage = 0 }, isEmbedded: true)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 6)
                            .pulseSurface(radius: 18)
                    case 1:
                        SettingsView(care: monitor.care, standalone: false)
                            .frame(maxWidth: .infinity)
                    default:
                        overview
                    }
                }
                .scrollIndicators(.never)
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(windowGlass.ignoresSafeArea())
        .background(ManagementWindowAppearance())
    }

    /// Окно как панель: стекло рабочего стола под лёгким оттенком.
    private var windowGlass: some View {
        ZStack {
            if !reduceTransparency && ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] == nil {
                VisualEffectView(material: .underWindowBackground, blendingMode: .behindWindow)
                Color.dpWindow.opacity(scheme == .dark ? 0.55 : 0.5)
            } else {
                Color.dpWindow
            }
        }
    }

    private var overview: some View {
        VStack(alignment: .leading, spacing: 18) {
            UpdateBanner()
            HStack(alignment: .top, spacing: 20) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text(L("Свободно"))
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(.secondary)
                        Spacer(minLength: 8)
                        let state = EnginePresentation.diskState(monitor.care.status, freeGB: monitor.health.freeGB)
                        StatusChip(text: state.title, attention: state.tone == .attention)
                    }
                    Text(monitor.diskInfo.freeFormatted)
                        .font(.system(size: 36, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                    ProgressView(value: monitor.diskInfo.usedPercentage)
                        .tint(.dpInk)
                    Text(L("Занято \(monitor.diskInfo.usedFormatted) из \(monitor.diskInfo.totalFormatted)"))
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                    if let trend = EnginePresentation.trend(monitor.care.status) {
                        Text(trend).font(.system(size: 12)).foregroundStyle(.secondary).monospacedDigit()
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                VStack(alignment: .leading, spacing: 12) {
                    Label { Text(L("Очистка")) } icon: { PulseSparkles(size: 18) }
                        .font(.system(size: 14, weight: .semibold))
                    if let reason = EnginePresentation.reason(monitor.care.status) {
                        Text(reason)
                            .font(.system(size: 12.5))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Text(L("Сначала покажем план. Удаление — после подтверждения."))
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button(L("Перейти к очистке")) {
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) { selectedPage = 2 }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(20)
            .pulseSurface()

            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text(L("Последние чистки"))
                        .font(.system(size: 15, weight: .semibold))
                    Spacer()
                    Button {
                        monitor.refreshQuickStats()
                        monitor.care.refresh()
                    } label: {
                        Label(L("Обновить"), systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                }
                if let history = monitor.care.status?.history, !history.isEmpty {
                    ForEach(Array(history.suffix(5).reversed().enumerated()), id: \.offset) { index, clean in
                        if index > 0 { Divider().opacity(0.4) }
                        HStack(alignment: .firstTextBaseline, spacing: 16) {
                            Text(DiskCareCard.time(clean.ts))
                                .font(.system(size: 12, weight: .medium))
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 80, alignment: .leading)
                            Text(DiskCareCard.trigger(clean.trigger))
                                .font(.system(size: 12))
                                .foregroundStyle(.secondary)
                                .frame(width: 90, alignment: .leading)
                            Text(EnginePresentation.cleanResult(clean))
                                .font(.system(size: 12, weight: (clean.freed_estimate ?? 0) > 0 ? .semibold : .regular))
                                .frame(maxWidth: .infinity, alignment: .leading)
                            if let free = clean.free_after {
                                Text(L("Свободно") + " " + DiskCareBridge.bytes(free))
                                    .font(.system(size: 12)).monospacedDigit()
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                } else {
                    Text(L("Пока не было"))
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }
            .padding(20)
            .pulseSurface()
            Label(L("Все данные обрабатываются на этом Mac"), systemImage: "lock.shield")
                .font(.system(size: 11)).foregroundStyle(.secondary)
        }
        .padding(.bottom, 4)
    }

}

/// Keep macOS window controls and title-bar dragging, with the app's own surface
/// extending behind them. Content still respects the title bar's safe area.
private struct ManagementWindowAppearance: NSViewRepresentable {
    func makeNSView(context: Context) -> WindowSurface { WindowSurface() }
    func updateNSView(_ nsView: WindowSurface, context: Context) {}

    final class WindowSurface: NSView {
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            guard let window else { return }
            window.styleMask.insert(.fullSizeContentView)
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.titlebarSeparatorStyle = .none
            // Стекло под окном: фон рисует ManagementView (или сплошной цвет при «Уменьшить прозрачность»).
            window.isOpaque = false
            window.backgroundColor = .clear
        }
    }
}
