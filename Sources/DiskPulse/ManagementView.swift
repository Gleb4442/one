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
        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 16) {
                Text(L("Управление диском"))
                    .font(.system(size: 17, weight: .semibold))
                Spacer(minLength: 12)
                PulseSegmented(items: [
                    .init(id: 0, title: L("Обзор диска")),
                    .init(id: 2, title: L("Очистка")),
                    .init(id: 1, title: L("Настройки")),
                ], selection: $selectedPage, height: 30, fontSize: 12.5)
                .frame(width: 360)
            }

            if isSnapshot {
                pageContent(selectedPage)
            } else {
                ZStack(alignment: .topLeading) {
                    ForEach([0, 2, 1], id: \.self) { pageID in
                        let active = selectedPage == pageID
                        let delta = Self.pageOrder(pageID) - Self.pageOrder(selectedPage)
                        pageContainer(pageID)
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
        // Прокручиваемые страницы растворяются у самого низа окна; настройкам нужен отступ под кнопками.
        .padding(.bottom, isSnapshot || selectedPage == 1 ? 20 : 0)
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

    /// Высота мягкого края: содержимое не обрезается о шапку и низ окна, а растворяется.
    static let edgeFade: CGFloat = 18

    /// Маска прокрутки: сверху и снизу содержимое плавно гаснет, а не срезается ровной линией.
    static var softEdges: some View {
        VStack(spacing: 0) {
            LinearGradient(colors: [.clear, .black], startPoint: .top, endPoint: .bottom)
                .frame(height: edgeFade)
            Rectangle().fill(.black)
            LinearGradient(colors: [.black, .clear], startPoint: .top, endPoint: .bottom)
                .frame(height: edgeFade * 2)
        }
    }

    /// Обзор и очистка прокручиваются целиком. Настройки занимают окно по высоте: сайдбар
    /// с нижними кнопками растягивается вместе с окном, прокручивается только сам раздел.
    @ViewBuilder
    private func pageContainer(_ pageID: Int) -> some View {
        if pageID == 1 {
            pageContent(pageID)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        } else {
            ScrollView {
                pageContent(pageID)
                    .padding(.top, Self.edgeFade)
                    .padding(.bottom, Self.edgeFade * 2)
            }
            .scrollIndicators(.never)
            .mask(Self.softEdges)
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
                ContentView(monitor: monitor, onClose: { selectedPage = 0 }, isEmbedded: true, showHeaderAndHero: false,
                            showStorageHero: true)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            case 1:
                SettingsView(care: monitor.care, standalone: false)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            default:
                overview
            }
        }
    }

    private var overview: some View {
        OverviewView(monitor: monitor)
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
            ManagementChrome.apply(to: window)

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

/// Безрамочное окно управления: содержимое заходит под прозрачный заголовок, отдельной серой
/// полосы сверху нет. Применяется сразу при создании окна, до показа, а не только позже из SwiftUI.
enum ManagementChrome {
    static func apply(to window: NSWindow) {
        window.styleMask.insert(.fullSizeContentView)
        if window.toolbar == nil {
            window.toolbar = NSToolbar(identifier: "DiskPulse.ManagementToolbar")
        }
        window.toolbarStyle = .unified
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.titlebarSeparatorStyle = .none
        // Под прозрачным заголовком виден фон самого окна. Системный серый давал полосу сверху,
        // поэтому окно красится в тот же цвет, что и содержимое.
        window.backgroundColor = NSColor(Color.dpWindow)
    }
}
