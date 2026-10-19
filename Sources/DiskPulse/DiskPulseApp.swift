import SwiftUI
import AppKit
import Carbon

final class FloatingPanel: NSPanel {
    var onResignKey: (() -> Void)?
    
    init(contentRect: NSRect) {
        super.init(
            contentRect: contentRect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        self.isFloatingPanel = true
        self.level = .floating
        self.isMovableByWindowBackground = true
        self.backgroundColor = .clear
        self.isOpaque = false
        self.hasShadow = false
        self.animationBehavior = .utilityWindow
        self.isReleasedWhenClosed = false
        // Avoid hidesOnDeactivate leaving isVisible == true behind the scenes
        self.hidesOnDeactivate = false
    }
    
    override var canBecomeKey: Bool {
        return true
    }
    
    override var canBecomeMain: Bool {
        return true
    }
    
    override func resignKey() {
        super.resignKey()
        onResignKey?()
    }
    
    override func cancelOperation(_ sender: Any?) {
        self.orderOut(sender)
        onResignKey?()
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem?
    private var panel: FloatingPanel?
    private var managementWindow: NSWindow?
    private var decisions: DecisionPresenter?
    let monitor = DiskMonitor()
    private var updateTask: Task<Void, Never>?
    private var activity: NSObjectProtocol?
    private var hotKeyRef: EventHotKeyRef?
    private var eventHandlerRef: EventHandlerRef?
    private var lastCloseTimestamp: TimeInterval = 0
    private var lastVisualKey = ""
    
    func applicationWillFinishLaunching(_ notification: Notification) {
        // Manage startup explicitly; do not restore stale Settings windows.
        UserDefaults.standard.set(false, forKey: "NSQuitAlwaysKeepsWindows")
    }
    
    func applicationShouldSaveApplicationState(_ app: NSApplication) -> Bool { false }
    func applicationShouldRestoreApplicationState(_ app: NSApplication) -> Bool { false }
    
    func applicationDidFinishLaunching(_ notification: Notification) {
        // Проверка вида без запуска в меню-баре: DISKPULSE_SNAPSHOT=/путь.png
        if let out = ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] {
            renderSnapshot(to: out)
            return
        }
        let showInDock = UserDefaults.standard.bool(forKey: "showInDock")
        NSApp.setActivationPolicy(showInDock ? .regular : .accessory)
        
        activity = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiatedAllowingIdleSystemSleep],
            reason: "Persistent Disk and Swap monitoring"
        )
        
        setupPanel()
        setupStatusItem()
        decisions = DecisionPresenter(care: monitor.care, anchor: { [weak self] in self?.statusItem?.button })
        setupGlobalHotKey()
        startStatusUpdates()
        NotificationCenter.default.addObserver(self, selector: #selector(openManagement),
            name: Notification.Name("DiskPulse.openManagement"), object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(openQuickPanel),
            name: Notification.Name("DiskPulse.openQuickPanel"), object: nil)
        setupNotifications()
        showManagement()
        
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleAppDidResignActive),
            name: NSApplication.didResignActiveNotification,
            object: nil
        )
    }
    
    private func setupNotifications() {
        PulseNotificationManager.shared.setup()
        PulseNotificationManager.shared.onNotificationClicked = { [weak self] in
            self?.showCentered()
        }
        PulseNotificationManager.shared.drainQueue()
    }
    
    private func renderSnapshot(to path: String) {
        let care = monitor.care
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 500_000_000)
            @MainActor func save<V: View>(_ view: V, _ target: String) {
                let r = ImageRenderer(content: view
                    .environment(\.locale, Locale(identifier: InterfaceLanguage.current.rawValue))
                    .environment(\.layoutDirection, InterfaceLanguage.current == .arabic ? .rightToLeft : .leftToRight))
                r.scale = 2
                if let img = r.nsImage, let tiff = img.tiffRepresentation,
                   let rep = NSBitmapImageRep(data: tiff),
                   let png = rep.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: target))
                }
            }
            for dark in [false, true] {
                let scheme: ColorScheme = dark ? .dark : .light
                let suffix = dark ? "-dark.png" : ".png"
                save(DiskCareCard(care: care, onAction: { _ in })
                        .frame(width: 418)
                        .padding(16)
                        .background(Color(NSColor.windowBackgroundColor))
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: suffix))
                save(SettingsView(care: care).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-settings" + suffix))
                save(ManagementView(monitor: monitor).frame(width: 760, height: 720)
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-management" + suffix))
                save(ContentView(monitor: monitor).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-panel" + suffix))
                // Окно подтверждения поверх затемнённой панели.
                for (name, action) in [("all", DestructiveAction.cleanAll), ("deep", .cleanDeep)] {
                    let samplePlan = CleanupPlan(id: "snapshot", updated_epoch: Date().timeIntervalSince1970,
                        deep: name == "deep", safe_bytes: 2 * 1024 * 1024 * 1024, deep_bytes: 0,
                        items: [CleanupPlan.Item(sweep: "derived_orphans", tier: "safe",
                            description: "Сборки удалённого проекта Example", bytes: 2 * 1024 * 1024 * 1024,
                            approximate: true, rebuild: "При возвращении к проекту потребуется пересборка")],
                        skipped: ["Chrome используется — сначала закройте приложение"], failed: [])
                    save(ConfirmSheet(action: action, activity: care.status?.activity, plan: samplePlan,
                                      onCancel: {}, onConfirm: {})
                            .padding(40)
                            .background(Color(NSColor.windowBackgroundColor).overlay(Color.black.opacity(0.32)))
                            .environment(\.colorScheme, scheme),
                         path.replacingOccurrences(of: ".png", with: "-sheet-\(name)" + suffix))
                }
            }
            // Вопрос «удалить или оставить?» у значка — образец без настоящих путей.
            let sample = DiskDecision(id: "snapshot", sweep: "tmp_ask", path: "/private/tmp/video-frames",
                short: "/private/tmp/video-frames", bytes: 2_300_000_000, idle_s: 3 * 86400,
                title: "Удалить временную папку?",
                explain: "Во временной папке «video-frames» лежит 2,1 ГБ, её не трогали 3 дн. Чья она, движок не знает, поэтому спрашивает.",
                safe: "Не открыта ни одной программой, внутри нет git и сокетов. Удаляется навсегда.",
                expires: Date().timeIntervalSince1970 + 3600)
            for dark in [false, true] {
                let scheme: ColorScheme = dark ? .dark : .light
                let suffix = dark ? "-dark.png" : ".png"
                for (name, state) in [("ask", DecisionState.ask), ("working", .working),
                                      ("done", .done("Удалено — освобождено ≈2,1 ГБ"))] {
                    save(DecisionCard(decision: sample, state: state, more: name == "ask" ? 1 : 0)
                            .padding(30)
                            .background(Color(NSColor.windowBackgroundColor))
                            .environment(\.colorScheme, scheme),
                         path.replacingOccurrences(of: ".png", with: "-decision-\(name)" + suffix))
                }
            }
            NSApp.terminate(nil)
        }
    }
    
    @objc private func handleAppDidResignActive() {
        closePanel()
    }
    
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showManagement()
        // false: иначе SwiftUI при повторном запуске открывает ещё и окно настроек.
        return false
    }
    
    func applicationWillTerminate(_ notification: Notification) {
        if let activity = activity {
            ProcessInfo.processInfo.endActivity(activity)
        }
        updateTask?.cancel()
        PulseNotificationManager.shared.clearHeartbeat()
        if let hotKey = hotKeyRef {
            UnregisterEventHotKey(hotKey)
        }
    }
    
    private func setupPanel() {
        let p = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: 450, height: 610))
        let hosting = NSHostingController(rootView: LocalizedRoot { [weak self, monitor] in ContentView(monitor: monitor, onClose: { [weak self] in
            self?.closePanel()
        }) })
        p.contentViewController = hosting
        p.onResignKey = { [weak self] in
            guard let self = self else { return }
            if !self.isMouseOverStatusButton() {
                self.closePanel()
            }
        }
        p.contentView?.wantsLayer = true
        p.contentView?.layer?.cornerRadius = 16
        p.contentView?.layer?.masksToBounds = true
        self.panel = p
    }
    
    private func isMouseOverStatusButton() -> Bool {
        guard let button = statusItem?.button, let window = button.window else { return false }
        let mouseLocation = NSEvent.mouseLocation
        let buttonRect = button.convert(button.bounds, to: nil)
        let screenRect = window.convertToScreen(buttonRect)
        return screenRect.insetBy(dx: -4, dy: -4).contains(mouseLocation)
    }
    
    private func setupStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem?.autosaveName = "com.local.diskpulse.permanent_status_item"
        statusItem?.behavior = [.removalAllowed]
        
        if let button = statusItem?.button {
            button.target = self
            button.action = #selector(statusBarButtonClicked(_:))
            // React instantly on mouse down like native macOS menu extras
            button.sendAction(on: [.leftMouseDown, .rightMouseDown])
            updateButtonVisuals()
        }
    }
    
    private func setupGlobalHotKey() {
        var eventType = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        let ptr = Unmanaged.passUnretained(self).toOpaque()
        
        InstallEventHandler(
            GetApplicationEventTarget(),
            { (nextHandler, theEvent, userData) -> OSStatus in
                guard let userData = userData else { return noErr }
                let delegate = Unmanaged<AppDelegate>.fromOpaque(userData).takeUnretainedValue()
                Task { @MainActor in
                    delegate.toggleDashboard()
                }
                return noErr
            },
            1,
            &eventType,
            ptr,
            &eventHandlerRef
        )
        
        let hotKeyID = EventHotKeyID(signature: OSType(0x4450554C), id: 1) // 'DPUL'
        // Register Control + Option + D (kVK_ANSI_D = 2)
        RegisterEventHotKey(
            UInt32(kVK_ANSI_D),
            UInt32(controlKey | optionKey),
            hotKeyID,
            GetApplicationEventTarget(),
            0,
            &hotKeyRef
        )
    }
    
    private func startStatusUpdates() {
        updateTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_000_000_000) // 2s
                guard let self = self else { break }
                self.updateButtonVisuals()
            }
        }
    }
    
    private func updateButtonVisuals() {
        guard let button = statusItem?.button else { return }
        // Раз в 2 с значок и подпись обычно те же: не перерисовываем кнопку впустую.
        let care = monitor.care.status.map { EnginePresentation.headline($0) } ?? ""
        let visualKey = [monitor.statusIcon, monitor.statusTitle, care].joined(separator: "|")
        guard visualKey != lastVisualKey else { return }
        lastVisualKey = visualKey
        
        let config = NSImage.SymbolConfiguration(pointSize: 12, weight: .medium)
        if monitor.statusIcon == "sparkles" {
            let img = NSImage.pulseSparkles(size: 13, variant: .astroid)
            button.image = img
            button.imagePosition = .imageLeading
        } else if let img = NSImage(systemSymbolName: monitor.statusIcon, accessibilityDescription: "DiskPulse")?.withSymbolConfiguration(config) {
            img.isTemplate = true
            button.image = img
            button.imagePosition = .imageLeading
        }
        
        button.title = " " + monitor.statusTitle
        button.toolTip = "DiskPulse: \(monitor.statusTitle) · " + L("Свободно") + "\n\(care)\n⌃⌥D"
    }
    
    /// Dock and Settings open a persistent management window; the menu item stays transient.
    @objc private func openQuickPanel() { showCentered() }

    @objc private func openManagement() { showManagement() }

    public func showManagement() {
        closePanel()
        if managementWindow == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 660),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                  backing: .buffered, defer: false)
            window.title = "DiskPulse"
            window.isReleasedWhenClosed = false
            window.minSize = NSSize(width: 720, height: 620)
            window.contentViewController = NSHostingController(rootView: ManagementView(monitor: monitor))
            window.center()
            managementWindow = window
        }
        monitor.care.refresh()
        monitor.refreshQuickStats()
        managementWindow?.deminiaturize(nil)
        managementWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    public func closePanel() {
        guard let panel = panel, panel.isVisible else { return }
        lastCloseTimestamp = ProcessInfo.processInfo.systemUptime
        panel.orderOut(nil)
        monitor.dashboardVisible = false
    }
    
    public func toggleDashboard() {
        guard let panel = panel else { return }
        if panel.isVisible {
            closePanel()
        } else {
            showCentered()
        }
    }
    
    public func showCentered() {
        guard let panel = panel else { return }
        monitor.dashboardVisible = true
        monitor.care.refresh()
        monitor.refreshQuickStats()
        monitor.refreshFullScan(forceTabs: true)
        panel.center()
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    
    public func showNearButton(_ sender: NSStatusBarButton) {
        guard let panel = panel else { return }
        monitor.dashboardVisible = true
        monitor.care.refresh()
        monitor.refreshQuickStats()
        monitor.refreshFullScan(forceTabs: true)
        
        if let window = sender.window {
            let buttonRect = sender.convert(sender.bounds, to: nil)
            let screenRect = window.convertToScreen(buttonRect)
            let panelSize = panel.frame.size
            
            var origin = NSPoint(
                x: screenRect.midX - panelSize.width / 2,
                y: screenRect.minY - panelSize.height - 4
            )
            
            if let screen = window.screen ?? NSScreen.main {
                let screenFrame = screen.visibleFrame
                if origin.x + panelSize.width > screenFrame.maxX {
                    origin.x = screenFrame.maxX - panelSize.width - 8
                }
                if origin.x < screenFrame.minX {
                    origin.x = screenFrame.minX + 8
                }
            }
            
            panel.setFrameOrigin(origin)
        } else {
            panel.center()
        }
        
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    
    @objc private func statusBarButtonClicked(_ sender: NSStatusBarButton) {
        guard let panel = panel else { return }
        
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastCloseTimestamp < 0.25 {
            return
        }
        
        if panel.isVisible {
            closePanel()
        } else {
            showNearButton(sender)
        }
    }
}

@main
struct DiskPulseApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate
    
    var body: some Scene {
        Settings {
            LocalizedRoot { SettingsView(care: appDelegate.monitor.care) }
        }
        .windowResizability(.contentSize)
        // Иначе SwiftUI открывает единственную сцену (настройки) при каждом запуске.
        .defaultLaunchBehavior(.suppressed)
        .commands {
            CommandGroup(after: .appInfo) {
                Button(L("Открыть DiskPulse")) { appDelegate.showManagement() }
                    .keyboardShortcut("0", modifiers: .command)
            }
        }
    }
}
