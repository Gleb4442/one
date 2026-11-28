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
    @State private var confirmShown = false
    @State private var windowVisible = true

    var body: some View {
        LocalizedRoot {
            content
                .blur(radius: confirmShown && !reduceTransparency ? 18 : 0)
                .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: confirmShown)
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
        let isSnapshot = ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil
        return VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .center, spacing: 16) {
                Text(L("Управление диском"))
                    .font(.system(size: 20, weight: .semibold))
                Spacer(minLength: 12)
                PulseSegmented(items: [
                    .init(id: 0, title: L("Обзор диска")),
                    .init(id: 2, title: L("Очистка")),
                    .init(id: 1, title: L("Настройки")),
                ], selection: $selectedPage, height: 28, fontSize: 12)
                .frame(width: 340)
            }

            if isSnapshot {
                pageContent(selectedPage)
            } else {
                ZStack(alignment: .topLeading) {
                    ForEach([0, 2, 1], id: \.self) { pageID in
                        let active = selectedPage == pageID
                        let delta = Self.pageOrder(pageID) - Self.pageOrder(selectedPage)
                        ScrollView {
                            pageContent(pageID)
                        }
                        .scrollIndicators(.never)
                        .opacity(active ? 1 : 0)
                        .offset(x: reduceMotion ? 0 : CGFloat(delta) * 22)
                        .allowsHitTesting(active)
                        .accessibilityHidden(!active)
                        .environment(\.pulseAnimationsPaused, !active || !windowVisible)
                    }
                }
                .clipped()
                .animation(PulseMotion.page(reduceMotion: reduceMotion), value: selectedPage)
            }
        }
        .padding(.horizontal, 20)
        .padding(.bottom, 20)
        .padding(.top, isSnapshot ? 20 : 8)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(PulseWindowGlass().ignoresSafeArea())
        .background(ManagementWindowAppearance { windowVisible = $0 })
    }

    private static func pageOrder(_ pageID: Int) -> Int {
        switch pageID {
        case 0: return 0
        case 2: return 1
        default: return 2
        }
    }

    @ViewBuilder
    private func pageContent(_ pageID: Int) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            if pageID == selectedPage {
                UpdateBanner()
            }
            switch pageID {
            case 2:
                ContentView(monitor: monitor, onClose: { selectedPage = 0 }, isEmbedded: true, showHeaderAndHero: false)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            case 1:
                SettingsView(care: monitor.care, standalone: false)
                    .frame(maxWidth: .infinity)
            default:
                overview
            }
        }
    }

    private var overview: some View {
        VStack(alignment: .leading, spacing: 14) {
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
                        .font(.system(size: 34, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .contentTransition(.numericText())
                        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: monitor.diskInfo.freeFormatted)
                    PulseProgressBar(value: monitor.diskInfo.usedPercentage, height: 5)
                    Text(L("Занято \(monitor.diskInfo.usedFormatted) из \(monitor.diskInfo.totalFormatted)"))
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                    if let trend = EnginePresentation.trend(monitor.care.status) {
                        Text(trend).font(.system(size: 12)).foregroundStyle(.secondary).monospacedDigit()
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                VStack(alignment: .leading, spacing: 10) {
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
                        withAnimation(PulseMotion.smooth(reduceMotion: reduceMotion)) { selectedPage = 2 }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(18)
            .pulseSurface()

            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text(L("Последние чистки"))
                        .font(.system(size: 14.5, weight: .semibold))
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
            .padding(18)
            .pulseSurface()
            Label(L("Все данные обрабатываются на этом Mac"), systemImage: "lock.shield")
                .font(.system(size: 11)).foregroundStyle(.secondary)
        }
        .padding(.bottom, 4)
    }

}

/// Системные кнопки окна с единым тулбаром и отслеживанием видимости окна (пауза анимаций при скрытии).
private struct ManagementWindowAppearance: NSViewRepresentable {
    var onVisibilityChange: (Bool) -> Void

    func makeNSView(context: Context) -> WindowSurface {
        let view = WindowSurface()
        view.onVisibilityChange = onVisibilityChange
        return view
    }

    func updateNSView(_ nsView: WindowSurface, context: Context) {
        nsView.onVisibilityChange = onVisibilityChange
    }

    final class WindowSurface: NSView {
        var onVisibilityChange: ((Bool) -> Void)?

        override func viewWillMove(toWindow newWindow: NSWindow?) {
            super.viewWillMove(toWindow: newWindow)
            if let oldWindow = window {
                NotificationCenter.default.removeObserver(self, name: nil, object: oldWindow)
            }
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            guard let window else { return }
            window.styleMask.insert(.fullSizeContentView)
            if window.toolbar == nil {
                let toolbar = NSToolbar(identifier: "DiskPulse.ManagementToolbar")
                window.toolbar = toolbar
            }
            window.toolbarStyle = .unified
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.titlebarSeparatorStyle = .none

            let center = NotificationCenter.default
            let names: [Notification.Name] = [
                NSWindow.didChangeOcclusionStateNotification,
                NSWindow.didMiniaturizeNotification,
                NSWindow.didDeminiaturizeNotification,
                NSWindow.didBecomeKeyNotification,
            ]
            for name in names {
                center.addObserver(self, selector: #selector(handleWindowStateChange), name: name, object: window)
            }
            center.addObserver(self, selector: #selector(handleWindowWillClose), name: NSWindow.willCloseNotification, object: window)
            handleWindowStateChange()
        }

        @objc private func handleWindowStateChange() {
            guard let window else { return }
            let visible = window.isVisible && !window.isMiniaturized && window.occlusionState.contains(.visible)
            onVisibilityChange?(visible)
        }

        @objc private func handleWindowWillClose() {
            onVisibilityChange?(false)
        }
    }
}
