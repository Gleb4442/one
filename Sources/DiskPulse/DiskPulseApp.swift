import SwiftUI
import AppKit
import Carbon
import Combine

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
        self.hasShadow = true
        self.animationBehavior = .none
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
    private var updateWindow: NSWindow?
    private var welcomeWindow: NSWindow?
    private var moveController: MoveToApplicationsController?
    let monitor = DiskMonitor()
    let updates = UpdateController.shared
    private var updateTask: Task<Void, Never>?
    private var activity: NSObjectProtocol?
    /// Окно «Что удалить» попросили открыть (кризис, кнопка, уведомление) — показать панель.
    private var spaceSubscription: AnyCancellable?
    private var hotKeyRef: EventHotKeyRef?
    private var eventHandlerRef: EventHandlerRef?
    private var lastCloseTimestamp: TimeInterval = 0
    private var lastVisualKey = ""
    private var panelShown = false
    private var panelAnimGeneration = 0
    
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
        // End-to-end updater check: no menu bar, no hotkey, no notification prompt (docs/UPDATES.md).
        if let mode = ProcessInfo.processInfo.environment["DISKPULSE_UPDATE_SELFTEST"] {
            runUpdateSelfTest(mode: mode)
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
        spaceSubscription = monitor.care.$spaceChecklistOpen
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] open in if open { self?.showSpaceChecklist() } }
        setupGlobalHotKey()
        startStatusUpdates()
        NotificationCenter.default.addObserver(self, selector: #selector(openManagement),
            name: Notification.Name("DiskPulse.openManagement"), object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(openQuickPanel),
            name: Notification.Name("DiskPulse.openQuickPanel"), object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(openSessions),
            name: Notification.Name("DiskPulse.openSessions"), object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(openDecisions),
            name: Notification.Name("DiskPulse.openDecisions"), object: nil)
        setupNotifications()
        setupUpdates()
        startFirstRunFlow()
        
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleAppDidResignActive),
            name: NSApplication.didResignActiveNotification,
            object: nil
        )
    }
    
    /// After a download: offer «Move to Applications», then the welcome, then the usual window.
    private func startFirstRunFlow() {
        let bundle = Bundle.main.bundleURL
        let original = AppLocation.originalURL(of: bundle)
        if FirstRun.shouldOfferMove(bundle: bundle, original: original) {
            let controller = MoveToApplicationsController(bundle: bundle, original: original)
            controller.onDecline = { [weak self] in
                self?.welcomeWindow?.close()
                self?.welcomeWindow = nil
                self?.continueAfterMove()
            }
            moveController = controller
            presentFirstRunWindow(title: "DiskPulse", MoveToApplicationsView(controller: controller))
        } else {
            continueAfterMove()
        }
    }

    @objc private func replayWelcome() {
        UserDefaults.standard.removeObject(forKey: FirstRun.welcomeKey)
        welcomeWindow?.close()
        continueAfterMove()
    }

    private func continueAfterMove() {
        guard FirstRun.shouldShowWelcome() else { showManagement(); return }
        presentFirstRunWindow(title: L("Добро пожаловать в DiskPulse"), WelcomeView(care: monitor.care, onFinish: { [weak self] in
            guard let self else { return }
            self.welcomeWindow?.close()
            self.welcomeWindow = nil
            if let button = self.statusItem?.button { self.showNearButton(button) } else { self.showCentered() }
        }))
    }

    private func presentFirstRunWindow<V: View>(title: String, _ view: V) {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 440, height: 240),
                              styleMask: [.titled, .closable, .fullSizeContentView], backing: .buffered, defer: false)
        window.title = title
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.titlebarSeparatorStyle = .none
        window.isOpaque = false
        window.backgroundColor = .clear
        window.isReleasedWhenClosed = false
        let hosting = NSHostingController(rootView: LocalizedRoot { [weak window] in
            view.fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGSize.self, of: { $0.size }) { size in
                    if let window { Self.fit(window, to: size) }
                }
        })
        hosting.sizingOptions = []
        window.contentViewController = hosting
        window.center()
        welcomeWindow = window
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func setupUpdates() {
        LegacyDefaultsMigration.run(
            libraryURL: FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask).first
        )
        NotificationCenter.default.addObserver(self, selector: #selector(openUpdateWindow),
            name: .diskPulseOpenUpdate, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(replayWelcome),
            name: Notification.Name("DiskPulse.showWelcome"), object: nil)
        updates.isBusyElsewhere = { [weak self] in self?.monitor.care.isCleaning ?? false }
        updates.notify = { title, body in
            PulseNotificationManager.shared.post(title: title, body: body, identifier: "diskpulse-update")
        }
        updates.recordLaunch()
        updates.start()
    }

    /// End-to-end check of the real pipeline against a local feed (docs/UPDATES.md → «Проверка»).
    /// Only runs when both DISKPULSE_UPDATE_SELFTEST=1 and a feed override are set.
    private func runUpdateSelfTest(mode: String) {
        let env = ProcessInfo.processInfo.environment
        let report = env["DISKPULSE_UPDATE_SELFTEST_REPORT"] ?? ""
        let log = { (text: String) in
            FileHandle.standardError.write(Data(("update-selftest: " + text + "\n").utf8))
            if !report.isEmpty, let handle = FileHandle(forWritingAtPath: report) ?? {
                FileManager.default.createFile(atPath: report, contents: nil); return FileHandle(forWritingAtPath: report) }() {
                handle.seekToEndOfFile(); handle.write(Data((text + "\n").utf8)); try? handle.close()
            }
        }
        if mode == "relaunched" {
            updates.recordLaunch()
            log("relaunched \(updates.currentVersionText) from \(Bundle.main.bundlePath) history=\(updates.history.map { "\($0.from)->\($0.to)" })")
            exit(0)
        }
        guard mode == "1", env["DISKPULSE_UPDATE_FEED"] != nil else { log("needs DISKPULSE_UPDATE_FEED"); exit(2) }
        updates.recordLaunch()
        updates.relaunch = { bundle, staging in
            try UpdateInstaller().relaunch(bundle, staging: staging, after: getpid(), environment: [
                "DISKPULSE_UPDATE_SELFTEST": "relaunched", "DISKPULSE_UPDATE_SELFTEST_REPORT": report])
        }
        log("running \(updates.currentVersionText)")
        Task { @MainActor in
            updates.checkNow(userInitiated: true)
            await updates.waitForWork()
            log("check -> \(updates.phase) offered=\(updates.manifest?.version ?? "-")")
            guard updates.manifest != nil else { exit(updates.phase == .upToDate ? 0 : 3) }
            if let blocker = updates.installBlocker { log("blocked: \(blocker)"); exit(4) }
            updates.terminate = { log("installed, relaunching"); exit(0) }
            updates.install()
            await updates.waitForWork()
            log("install -> \(updates.phase)")
            exit(5)
        }
    }

    @objc func openUpdateWindow() {
        closePanel()
        if updateWindow == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 220),
                                  styleMask: [.titled, .closable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
            window.title = L("Обновление DiskPulse")
            let toolbar = NSToolbar(identifier: "DiskPulse.UpdateToolbar")
            window.toolbar = toolbar
            window.toolbarStyle = .unified
            window.titleVisibility = .hidden
            window.titlebarAppearsTransparent = true
            window.titlebarSeparatorStyle = .none
            window.isReleasedWhenClosed = false
            window.contentMinSize.width = 480
            let hosting = NSHostingController(rootView: LocalizedRoot { [weak window] in
                UpdateWindowView(onClose: { [weak window] in window?.close() })
                    .frame(maxWidth: .infinity)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self, of: { $0.size.height }) { height in
                        guard let window else { return }
                        window.contentMinSize.height = ceil(height)
                        Self.fit(window, to: CGSize(width: window.contentLayoutRect.width, height: height))
                    }
                    .frame(maxHeight: .infinity, alignment: .top)
            })
            hosting.sizingOptions = []
            window.contentViewController = hosting
            window.center()
            updateWindow = window
        }
        updateWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func checkForUpdatesFromMenu() {
        if updates.manifest == nil { updates.checkNow(userInitiated: true) }
        openUpdateWindow()
    }

    private func setupNotifications() {
        PulseNotificationManager.shared.setup()
        PulseNotificationManager.shared.onNotificationClicked = { [weak self] kind, decision in
            guard let self else { return }
            if kind == "space" {
                self.monitor.care.loadFromDisk()
                let care = self.monitor.care
                if let decision,
                   let pending = care.decisions.first(where: { $0.id == decision && $0.isFresh }),
                   pending.isBuild || pending.isMemory || care.status?.crisis_explain?.space_checklist == false,
                   self.decisions?.openDecision(decision) == true { return }
                care.spaceChecklistOpen = true
            } else {
                self.showCentered()
            }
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
            /// Снимок через настоящее окно: так видны AppKit-элементы (системный сайдбар, сегменты),
            /// которые ImageRenderer не рисует.
            @MainActor func saveWindow<V: View>(_ view: V, size: NSSize, dark: Bool, _ target: String) async {
                let window = NSWindow(contentRect: NSRect(origin: NSPoint(x: -10000, y: -10000), size: size),
                                      styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                      backing: .buffered, defer: false)
                ManagementChrome.apply(to: window)
                window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                let hosting = NSHostingView(rootView: view
                    .environment(\.locale, Locale(identifier: InterfaceLanguage.current.rawValue)))
                hosting.sizingOptions = []
                window.contentView = hosting
                window.orderFrontRegardless()
                try? await Task.sleep(nanoseconds: 900_000_000)
                hosting.layoutSubtreeIfNeeded()
                if let rep = hosting.bitmapImageRepForCachingDisplay(in: hosting.bounds) {
                    hosting.cacheDisplay(in: hosting.bounds, to: rep)
                    if let png = rep.representation(using: .png, properties: [:]) {
                        try? png.write(to: URL(fileURLWithPath: target))
                    }
                }
                window.orderOut(nil)
            }
            let demo = await UpdateSnapshotDemo.controller()
            let demoDownloading = await UpdateSnapshotDemo.downloadingController()
            care.refreshAgentsNow()
            // «Сейчас пишут на диск»: образец из DISKPULSE_ACTIVE_FIXTURE, иначе живой снимок движка.
            care.loadActiveTasksNow()
            for dark in [false, true] {
                let snapshotScheme: ColorScheme = dark ? .dark : .light
                let snapshotSuffix = dark ? "-dark.png" : ".png"
                save(UpdateBanner(updates: demo).frame(width: 408).padding(16)
                        .background(Color.dpWindow).environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-banner" + snapshotSuffix))
                save(UpdateBanner(updates: demoDownloading).frame(width: 408).padding(16)
                        .background(Color.dpWindow).environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-banner-downloading" + snapshotSuffix))
                save(UpdateWindowView(updates: demo).frame(width: 520)
                        .environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-window" + snapshotSuffix))
                save(UpdateWindowView(updates: demoDownloading).frame(width: 520)
                        .environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-downloading" + snapshotSuffix))
                let mover = MoveToApplicationsController(bundle: URL(fileURLWithPath: "/Volumes/DiskPulse/DiskPulse.app"),
                                                         original: URL(fileURLWithPath: "/Volumes/DiskPulse/DiskPulse.app"))
                save(MoveToApplicationsView(controller: mover).environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-install-move" + snapshotSuffix))
                for welcomeStep in 0..<3 {
                    save(WelcomeView(care: care, updates: demo, initialStep: welcomeStep).environment(\.colorScheme, snapshotScheme),
                         path.replacingOccurrences(of: ".png", with: "-welcome-\(welcomeStep)" + snapshotSuffix))
                }
                save(ReleaseNotesText(text: demo.manifest?.notes(for: .current) ?? "").frame(width: 460).padding(14)
                        .pulseSurface().padding(16).background(Color.dpWindow).environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-notes" + snapshotSuffix))
                save(UpdateSettingsRows(updates: demo).frame(width: 336).padding(22)
                        .background(Color.dpWindow).environment(\.colorScheme, snapshotScheme),
                     path.replacingOccurrences(of: ".png", with: "-update-settings" + snapshotSuffix))
                let scheme: ColorScheme = dark ? .dark : .light
                let suffix = dark ? "-dark.png" : ".png"
                save(DiskCareCard(care: care, onAction: { _ in })
                        .frame(width: 418)
                        .padding(16)
                        .background(Color(NSColor.windowBackgroundColor))
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: suffix))
                save(AgentsBanner(care: care).frame(width: 408).padding(16)
                        .background(Color.dpWindow).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-agents-banner" + suffix))
                save(SettingsView(care: care).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-settings" + suffix))
                save(ManagementView(monitor: monitor).frame(width: 700, height: 600)
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-management" + suffix))
                // Обзор целиком: в окне он прокручивается, на снимке — во всю высоту.
                save(ManagementView(monitor: monitor).frame(width: 700)
                        .fixedSize(horizontal: false, vertical: true)
                        .background(Color.dpWindow)
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-overview" + suffix))
                save(ManagementView(monitor: monitor, initialPage: 1).frame(width: 700, height: 600)
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-management-settings" + suffix))
                // Окно по умолчанию (960×820): нижние кнопки настроек у нижнего края, «Очистка» со свободным местом.
                await saveWindow(ManagementView(monitor: monitor, initialPage: 1)
                        .environment(\.colorScheme, scheme),
                     size: NSSize(width: 980, height: 840), dark: scheme == .dark,
                     path.replacingOccurrences(of: ".png", with: "-management-settings-large" + suffix))
                save(ManagementView(monitor: monitor, initialPage: 2).frame(width: 960, height: 820)
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-management-cleanup-large" + suffix))
                save(ContentView(monitor: monitor).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-panel" + suffix))
                // Каждый раздел выбранным: счётчики не должны слипаться с соседями.
                for tab in 1...3 {
                    save(ContentView(monitor: monitor, initialTab: tab).environment(\.colorScheme, scheme),
                         path.replacingOccurrences(of: ".png", with: "-panel-tab\(tab)" + suffix))
                }
                // Окно подтверждения поверх затемнённой панели.
                // «empty» — план готов, но убирать нечего: одна кнопка «Понятно».
                for (name, action) in [("all", DestructiveAction.cleanAll), ("deep", .cleanDeep), ("empty", .cleanAll)] {
                    let samplePlan = CleanupPlan(id: "snapshot", updated_epoch: Date().timeIntervalSince1970,
                        deep: name == "deep", safe_bytes: name == "empty" ? 0 : 2 * 1024 * 1024 * 1024, deep_bytes: 0,
                        items: name == "empty" ? [] : [CleanupPlan.Item(sweep: "derived_orphans", tier: "safe",
                            description: "Сборки удалённого проекта Example", bytes: 2 * 1024 * 1024 * 1024,
                            approximate: true, rebuild: "При возвращении к проекту потребуется пересборка")],
                        skipped: ["Chrome запущен — его кэш подождёт, пока программа закрыта"], failed: [])
                    save(ConfirmSheet(action: action, activity: care.status?.activity, plan: samplePlan,
                                      onCancel: {}, onConfirm: { _ in })
                            .padding(40)
                            .background(Color(NSColor.windowBackgroundColor).overlay(Color.black.opacity(0.32)))
                            .environment(\.colorScheme, scheme),
                         path.replacingOccurrences(of: ".png", with: "-sheet-\(name)" + suffix))
                }
                save(ConfirmSheet(action: .cleanAll, activity: care.status?.activity, plan: nil,
                                  isPlanning: true, onCancel: {}, onConfirm: { _ in })
                        .padding(40)
                        .background(Color(NSColor.windowBackgroundColor).overlay(Color.black.opacity(0.32)))
                        .environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-sheet-planning" + suffix))
            }
            // Вопрос «удалить или оставить?» у значка — образец без настоящих путей.
            let sample = DiskDecision(id: "snapshot", sweep: "tmp_ask", path: "/private/tmp/video-frames",
                short: "/private/tmp/video-frames", bytes: 2_300_000_000, idle_s: 3 * 86400,
                title: "Удалить временную папку?",
                explain: "Во временной папке «video-frames» лежит 2,1 ГБ, её не трогали 3 дн. Чья она, движок не знает, поэтому спрашивает.",
                safe: "Не открыта ни одной программой, внутри нет git и сокетов. Удаляется навсегда.",
                expires: Date().timeIntervalSince1970 + 3600,
                session_title: "Проверить экспорт видео")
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
            // Окно «Неактивные сессии»: образцы без настоящих путей.
            let sampleSessions = SessionsSnapshotDemo.report()
            for dark in [false, true] {
                let scheme: ColorScheme = dark ? .dark : .light
                let suffix = dark ? "-dark.png" : ".png"
                save(SessionsList(care: care, sample: sampleSessions, expanded: ["xw-1"])
                        .padding(16).frame(width: 440).background(Color.dpWindow).environment(\.colorScheme, scheme),
                     path.replacingOccurrences(of: ".png", with: "-sessions" + suffix))
            }
            // Деление по агентам: выбран один агент (кнопка «удалить сессии целиком»).
            for (agent, open) in [("codex", "xw-1"), ("antigravity", "ag-4")] {
                save(SessionsList(care: care, sample: sampleSessions, expanded: [open], initialAgent: agent)
                        .padding(16).frame(width: 440).background(Color.dpWindow).environment(\.colorScheme, .light),
                     path.replacingOccurrences(of: ".png", with: "-sessions-\(agent).png"))
            }
            save(SessionsList(care: care, sample: sampleSessions, initialAgent: "antigravity", previewWholeConfirm: true)
                    .padding(16).frame(width: 440).background(Color.dpWindow).environment(\.colorScheme, .light),
                 path.replacingOccurrences(of: ".png", with: "-sessions-antigravity-confirm.png"))
            // Раздел «Сейчас пишут на диск» отдельно: свёрнут, под курсором, развёрнут.
            if let active = care.activeTasks, ActiveTasksLayout.shows(active) {
                let hoverID = active.tasks.first { ActiveTasksLayout.primaryAction($0) == .pause }?.id
                for dark in [false, true] {
                    let scheme: ColorScheme = dark ? .dark : .light
                    let suffix = dark ? "-dark.png" : ".png"
                    for (name, expanded, hover) in [("active", false, nil as String?), ("active-hover", false, hoverID),
                                                    ("active-expanded", true, nil)] {
                        save(ActiveTasksSection(care: care, initiallyExpanded: expanded, previewHoverID: hover, previewUnclipped: expanded)
                                .padding(.horizontal, 12).padding(.vertical, 14).frame(width: 440)
                                .background(Color.dpSheet).environment(\.colorScheme, scheme),
                             path.replacingOccurrences(of: ".png", with: "-\(name)" + suffix))
                    }
                }
            }
            NSApp.terminate(nil)
        }
    }
    
    @objc private func handleAppDidResignActive() {
        guard !keepsPanelWhileBusy else { return }
        closePanel()
    }

    /// While a plan is being prepared or a cleanup runs, a system dialog (e.g. a folder
    /// permission prompt) takes focus. Closing the panel then would drop the user's cleanup
    /// on the floor: keep it until the work is done. Esc and the menu bar icon still close it.
    private var keepsPanelWhileBusy: Bool {
        monitor.care.isPlanning || monitor.care.isCleaning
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
    
    /// Keep the top edge and horizontal center stable as the visible content changes.
    private static func fit(_ window: NSWindow, to size: CGSize) {
        guard size.width > 0, size.height > 0 else { return }
        let oldFrame = window.frame
        let contentSize = NSSize(width: ceil(size.width), height: ceil(size.height))
        let frameSize = window.frameRect(forContentRect: NSRect(origin: .zero, size: contentSize)).size
        guard abs(oldFrame.width - frameSize.width) > 0.5 || abs(oldFrame.height - frameSize.height) > 0.5 else { return }

        var origin = NSPoint(x: oldFrame.midX - frameSize.width / 2, y: oldFrame.maxY - frameSize.height)
        if window.isVisible, let bounds = window.screen?.visibleFrame {
            origin.x = max(bounds.minX, min(origin.x, bounds.maxX - frameSize.width))
            origin.y = max(bounds.minY, min(origin.y, bounds.maxY - frameSize.height))
        }
        let targetFrame = NSRect(origin: origin, size: frameSize)
        if window.isVisible && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.16
                context.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
                window.animator().setFrame(targetFrame, display: true)
            }
        } else {
            window.setFrame(targetFrame, display: window.isVisible)
        }
    }

    private func setupPanel() {
        let p = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: 440, height: 340))
        let hosting = NSHostingController(rootView: LocalizedRoot { [weak self, weak p, monitor] in
            ContentView(monitor: monitor, onClose: { [weak self] in self?.closePanel() })
                .fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGSize.self, of: { $0.size }) { size in
                    if let p { Self.fit(p, to: size) }
                }
                .frame(maxHeight: .infinity, alignment: .top)
        })
        hosting.sizingOptions = []
        p.contentViewController = hosting
        p.onResignKey = { [weak self] in
            guard let self = self else { return }
            if self.panel?.isVisible == false {   // Esc already hid it
                self.panelShown = false
                self.monitor.dashboardVisible = false
                return
            }
            if !self.isMouseOverStatusButton() && !self.keepsPanelWhileBusy {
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

    @objc private func openDecisions() { decisions?.openNextDecision() }

    @objc private func openManagement() { showManagement() }

    /// «Что удалить»: панель под значком (окно поверх неё рисует ContentView), если она ещё не открыта.
    private func showSpaceChecklist() {
        guard panel?.isVisible != true else { return }
        if let button = statusItem?.button { showNearButton(button) } else { showCentered() }
    }

    /// «Неактивные сессии» — панель под значком меню-бара, сразу на разделе «Сессии».
    @objc func openSessions() {
        monitor.care.sessionsOpen = true
        if panel?.isVisible != true {
            if let button = statusItem?.button { showNearButton(button) } else { showCentered() }
        }
    }

    private static let managementAutosave = "DiskPulse.ManagementWindow.v4"
    private static let managementMinSize = NSSize(width: 720, height: 560)

    private static func managementDefaultSize() -> NSSize {
        let visible = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1440, height: 900)
        return NSSize(width: min(980, (visible.width * 0.9).rounded()),
                      height: min(840, (visible.height * 0.9).rounded()))
    }

    public func showManagement() {
        closePanel()
        if managementWindow == nil {
            // По умолчанию окно крупное: обзор, сборки и память видны без прокрутки.
            // На маленьком экране — не больше 90 % видимой области. Размер, который человек
            // выставил сам, macOS запоминает (frame autosave) и восстанавливает при следующем открытии.
            let window = NSWindow(contentRect: NSRect(origin: .zero, size: Self.managementDefaultSize()),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                  backing: .buffered, defer: false)
            window.title = "DiskPulse"
            ManagementChrome.apply(to: window)
            window.isReleasedWhenClosed = false
            // Размер окна задаём мы, а не SwiftUI. С NSHostingController окно подстраивается под
            // preferredContentSize: с обычными настройками сжималось до 688×633, без них — до ширины 1.
            // NSHostingView без sizingOptions просто заполняет окно любого размера.
            let hosting = NSHostingView(rootView: ManagementView(monitor: monitor))
            hosting.sizingOptions = []
            window.contentView = hosting
            window.contentMinSize = Self.managementMinSize
            let restored = window.setFrameUsingName(Self.managementAutosave)
            let content = window.contentRect(forFrameRect: window.frame).size
            if !restored || content.width < Self.managementMinSize.width || content.height < Self.managementMinSize.height {
                window.setContentSize(Self.managementDefaultSize())
                window.center()
            }
            window.setFrameAutosaveName(Self.managementAutosave)
            managementWindow = window
        }
        monitor.care.refresh()
        monitor.refreshQuickStats()
        managementWindow?.deminiaturize(nil)
        managementWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    public func closePanel() {
        guard let panel = panel, panelShown || panel.isVisible else { return }
        panelShown = false
        panelAnimGeneration += 1
        let gen = panelAnimGeneration
        lastCloseTimestamp = ProcessInfo.processInfo.systemUptime
        monitor.dashboardVisible = false
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion || !panel.isVisible {
            panel.orderOut(nil)
            panel.alphaValue = 1
            return
        }
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.12
            ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
            panel.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.panelAnimGeneration == gen, !self.panelShown else { return }
                self.panel?.orderOut(nil)
                self.panel?.alphaValue = 1
            }
        })
    }
    
    public func toggleDashboard() {
        guard let panel = panel else { return }
        if panelShown && panel.isVisible {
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
        panel.contentView?.layoutSubtreeIfNeeded()
        panel.center()
        presentPanel(targetOrigin: panel.frame.origin, slideOffsetY: -6)
    }
    
    public func showNearButton(_ sender: NSStatusBarButton) {
        guard let panel = panel else { return }
        monitor.dashboardVisible = true
        monitor.care.refresh()
        monitor.refreshQuickStats()
        monitor.refreshFullScan(forceTabs: true)
        
        panel.contentView?.layoutSubtreeIfNeeded()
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
                origin.y = max(screenFrame.minY, origin.y)
            }
            
            presentPanel(targetOrigin: origin, slideOffsetY: 6)
        } else {
            panel.center()
            presentPanel(targetOrigin: panel.frame.origin, slideOffsetY: -6)
        }
    }

    private func presentPanel(targetOrigin: NSPoint, slideOffsetY: CGFloat) {
        guard let panel else { return }
        panelAnimGeneration += 1
        panelShown = true
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.setFrameOrigin(targetOrigin)
            panel.alphaValue = 1
            panel.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        panel.setFrameOrigin(NSPoint(x: targetOrigin.x, y: targetOrigin.y + slideOffsetY))
        panel.alphaValue = 0
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 0.15
            ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
            panel.animator().alphaValue = 1
            panel.animator().setFrameOrigin(targetOrigin)
        }
    }
    
    @objc private func statusBarButtonClicked(_ sender: NSStatusBarButton) {
        guard let panel = panel else { return }
        
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastCloseTimestamp < 0.25 {
            return
        }
        
        if panelShown && panel.isVisible {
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
                Button(L("Неактивные сессии")) { appDelegate.openSessions() }
                Button(L("Проверить обновления…")) { appDelegate.checkForUpdatesFromMenu() }
            }
        }
    }
}
