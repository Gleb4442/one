import SwiftUI
import AppKit

/// Overview is for decisions; preferences live on their own page.
struct ManagementView: View {
    @ObservedObject var monitor: DiskMonitor
    @State private var selectedPage = 0
    @State private var showQuickActions = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        LocalizedRoot {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    Text(L("Управление диском"))
                        .font(.system(size: 24, weight: .semibold))
                    Spacer()
                    Button {
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) {
                            selectedPage = 0
                            showQuickActions.toggle()
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Text(L("Быстрые действия"))
                            Image(systemName: showQuickActions ? "chevron.up" : "chevron.down")
                                .font(.system(size: 10, weight: .semibold))
                        }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: showQuickActions, height: 36, expand: false))
                    .accessibilityValue(showQuickActions ? L("Быстрые действия") : L("Обзор диска"))
                }
                pageNavigation

                if showQuickActions {
                    ScrollView {
                        ContentView(monitor: monitor, onClose: { showQuickActions = false }, isEmbedded: true)
                            .frame(maxWidth: .infinity)
                    }
                } else {
                    ScrollView {
                        if selectedPage == 0 {
                            overview
                        } else {
                            SettingsView(care: monitor.care)
                                .frame(maxWidth: .infinity)
                        }
                    }
                }
            }
            .padding(24)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Color.dpWindow.ignoresSafeArea())
            .background(ManagementWindowAppearance())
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
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) { showQuickActions = true }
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

    private var pageNavigation: some View {
        HStack(spacing: 24) {
            pageTab("Обзор диска", page: 0)
            pageTab("Настройки", page: 1)
            Spacer(minLength: 0)
        }
        .overlay(alignment: .bottom) { Rectangle().fill(.primary.opacity(0.08)).frame(height: 1) }
    }

    private func pageTab(_ title: PulseString, page: Int) -> some View {
        let selected = selectedPage == page
        return Button {
            selectedPage = page
            showQuickActions = false
        } label: {
            VStack(spacing: 12) {
                Text(L(title))
                    .font(.system(size: 14, weight: selected ? .semibold : .medium))
                    .foregroundStyle(selected ? Color.primary : .secondary)
                    .padding(.horizontal, 3)
                Capsule().fill(selected ? Color.dpInk : .clear).frame(height: 3)
            }
            .padding(.top, 6)
            .fixedSize(horizontal: true, vertical: false)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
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
            window.backgroundColor = NSColor(Color.dpWindow)
        }
    }
}
