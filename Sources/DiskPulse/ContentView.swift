import SwiftUI
import AppKit

enum DestructiveAction: Identifiable {
    case closeTab(WebTabItem)
    case cleanApp(AppResourceItem)
    case cleanDev(DeveloperCacheItem)
    case cleanAll
    case cleanDeep
    case killOrphan(DiskCareStatus.Orphan)
    
    var requiresPlan: Bool {
        switch self { case .cleanApp, .cleanDev, .cleanAll, .cleanDeep: return true; default: return false }
    }
    var requiresConfirmation: Bool {
        switch self { case .killOrphan, .cleanDeep, .closeTab: return true; default: return false }
    }

    var id: String {
        switch self {
        case .closeTab(let tab): return "tab-\(tab.id)"
        case .cleanApp(let app): return "app-\(app.id)"
        case .cleanDev(let dev): return "dev-\(dev.id)"
        case .cleanAll: return "all"
        case .cleanDeep: return "deep"
        case .killOrphan(let o): return "orphan-\(o.pid)"
        }
    }
    
    var title: String {
        switch self {
        case .closeTab:
            return L("Закрыть вкладку?")
        case .cleanApp(let app):
            return L("Очистить кэш «\(app.name)»?")
        case .cleanDev(let dev):
            return L("Очистить кэш «\(dev.name)»?")
        case .cleanAll:
            return L("Почистить безопасно?")
        case .cleanDeep:
            return L("Почистить глубже?")
        case .killOrphan(let o):
            return L("Завершить процесс \(o.pid)?")
        }
    }
    
    var message: String {
        switch self {
        case .closeTab(let tab):
            return L("Вкладка «\(tab.title)» будет закрыта в \(tab.browserName).\n\nОбъём освобождаемой памяти заранее неизвестен. Несохраненные данные на странице могут быть потеряны.")
        case .cleanApp:
            return L("Удаляются только поддерживаемые кэши после проверки. Если приложение работает, очистка будет пропущена. Данные Telegram очищайте в его настройках.")
        case .cleanDev(let dev):
            if dev.cleanedByEngine {
                return L("Уйдут только сборки удалённых воркtree, старый PIFCache и ModuleCache. Сборки, которые идут или нужны живым сессиям, останутся.")
            }
            return L("Кандидаты будут проверены движком. Неподдерживаемые, занятые и защищённые объекты останутся.")
        case .cleanAll:
            return L("Только мусор по белому списку: tmp завершённых задач Claude, сборки удалённых воркtree, старые кэши Xcode, npm, Docker.\n\nЖивые сборки, сессии и память агентов, склады SPM и личные файлы не трогаются.")
        case .cleanDeep:
            return L("Плюс сборки воркtree без активности сутки, симуляторы завершённых задач, .build и node_modules неактивных воркtree. Следующая сборка там будет полной — дольше обычного.")
        case .killOrphan(let o):
            return L("Сирота (родитель умер) работает \(DiskCareCard.age(o.age_s)):\n\(o.cmd)\n\nЗавершайте, только если это не чужая живая задача.")
        }
    }
    
    var confirmButtonText: String {
        switch self {
        case .closeTab: return L("Закрыть вкладку")
        case .cleanApp: return L("Очистить файлы")
        case .cleanDev: return L("Очистить кэш")
        case .cleanAll: return L("Почистить")
        case .cleanDeep: return L("Почистить глубже")
        case .killOrphan: return L("Завершить")
        }
    }
    
    /// Строка под заголовком окна.
    var subtitle: String? {
        switch self {
        case .cleanAll: return L("Только мусор по белому списку — пересоздаётся сам")
        case .cleanDeep: return L("Безопасная уборка плюс то, что давно не трогали")
        case .cleanDev(let dev) where dev.cleanedByEngine: return L("Через движок автоуборки, мимо живых сборок")
        default: return nil
        }
    }

    /// Разделы «Уйдёт / Не тронется». Пусто — окно покажет `message`.
    var removes: [String] {
        switch self {
        case .cleanAll:
            return [L("tmp закрытых задач Claude (процесса нет 2+ часа)"),
                    L("Сборки удалённых воркtree"),
                    L("Старые кэши Xcode, npm, VS Code, Docker"),
                    L("Зависшие копии приложений из Загрузок")]
        case .cleanDeep:
            return [L("Всё из безопасной уборки"),
                    L("Сборки и .build/node_modules воркtree без активности сутки"),
                    L("Выключенные симуляторы завершённых задач")]
        case .cleanDev(let dev) where dev.cleanedByEngine:
            return [L("Сборки удалённых воркtree"),
                    L("PIFCache старше суток, ModuleCache старше 2 дней")]
        default:
            return []
        }
    }

    var keeps: [String] {
        switch self {
        case .cleanAll, .cleanDeep, .cleanDev:
            return [L("Открытые сессии, даже ждущие ответа: история, память, tmp"),
                    L("Идущие сборки и запущенные симуляторы"),
                    L("Склады SPM, код и твои файлы")]
        default:
            return []
        }
    }

    var note: String? {
        switch self {
        case .cleanDeep: return L("В неактивных воркtree следующая сборка будет полной, а в стёртых общих симуляторах приложение придётся поставить заново.")
        default: return nil
        }
    }

    var showsLiveWork: Bool { !removes.isEmpty }

    var iconName: String {
        switch self {
        case .closeTab: return "xmark.circle.fill"
        case .cleanApp: return "trash.fill"
        case .cleanDev: return "hammer.fill"
        case .cleanAll: return "sparkles"
        case .cleanDeep: return "sparkles"
        case .killOrphan: return "xmark.octagon.fill"
        }
    }
}

public struct ContentView: View {
    @ObservedObject var monitor: DiskMonitor
    @ObservedObject var care: DiskCareBridge
    var onClose: () -> Void = {}
    var isEmbedded = false
    var showHeaderAndHero = true
    /// Крупная цифра свободного места. В окне «Управление диском» на странице «Очистка» она нужна
    /// без шапки панели и без второго баннера обновления.
    var showStorageHero = true
    
    /// 0: Вкладки, 1: Приложения, 2: Кэши сборок, 3: Сессии агентов. nil — человек ещё не выбирал:
    /// открываем первый раздел, где есть что освободить на диске.
    @State private var pickedTab: Int? = nil
    /// Разделы (сессии, сборки, приложения, вкладки) в панели свёрнуты: панель не громоздкая.
    /// Разворачивает кнопка в подвале; при закрытии панели снова сворачиваются.
    @State private var sectionsExpanded = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.pulseAnimationsPaused) private var parentAnimationsPaused
    @State private var pendingAction: DestructiveAction? = nil
    @State private var tabDirection: CGFloat = 1
    /// Какая кнопка запустила очистку: блик бежит по ней, а не по соседней.
    @State private var deepRunning = false
    @Environment(\.colorScheme) private var scheme
    @ObservedObject private var updates = UpdateController.shared
    @AppStorage("agents.dismissed") private var dismissedAgentsRaw = ""
    
    public init(monitor: DiskMonitor, onClose: @escaping () -> Void = {}, initialTab: Int? = nil,
                isEmbedded: Bool = false, showHeaderAndHero: Bool = true, showStorageHero: Bool? = nil) {
        self.monitor = monitor
        self.care = monitor.care
        self.onClose = onClose
        self.isEmbedded = isEmbedded
        self.showHeaderAndHero = showHeaderAndHero
        self.showStorageHero = showStorageHero ?? showHeaderAndHero
        self._pickedTab = State(initialValue: initialTab)
    }
    
    private var hasModalOverlay: Bool {
        !isEmbedded && (pendingAction != nil || care.spaceChecklistOpen)
    }

    private var animationsPaused: Bool {
        if ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil { return false }
        return parentAnimationsPaused || (!isEmbedded && !monitor.dashboardVisible)
    }

    public var body: some View {
        ZStack {
            dashboard
                .blur(radius: hasModalOverlay && !reduceTransparency ? 14 : 0)
                .allowsHitTesting(!hasModalOverlay)
                .environment(\.pulseAnimationsPaused, animationsPaused)

            if !isEmbedded, let action = pendingAction {
                ConfirmBackdrop(onDismiss: dismissAction) {
                    confirmationSheet(action)
                }
            } else if !isEmbedded && care.spaceChecklistOpen {
                ConfirmBackdrop(onDismiss: closeSpaceChecklist) {
                    SpaceChecklistSheet(care: care, onClose: closeSpaceChecklist)
                }
            }
        }
        .background(isEmbedded ? Color.clear : Color.dpSheet)
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: hasModalOverlay)
        // Во встроенном виде окно подтверждения показывает окно приложения — поверх всей страницы.
        .preference(key: ConfirmOverlayKey.self, value: isEmbedded ? (
            pendingAction.map { action in
                ConfirmOverlayItem(id: action.id, content: AnyView(confirmationSheet(action)), dismiss: dismissAction)
            } ?? (care.spaceChecklistOpen ? ConfirmOverlayItem(
                id: "space-checklist",
                content: AnyView(SpaceChecklistSheet(care: care, onClose: closeSpaceChecklist, framed: false)),
                dismiss: closeSpaceChecklist
            ) : nil)
        ) : nil)
        .preference(key: ConfirmShownKey.self, value: isEmbedded && (pendingAction != nil || care.spaceChecklistOpen))
        .onChange(of: care.isBusy) { _, busy in
            if !busy { deepRunning = false }
        }
        // Меню приложения «Неактивные сессии» открывает панель сразу на этом разделе.
        .onChange(of: care.sessionsOpen) { _, open in
            guard open else { return }
            withAnimation(PulseMotion.spring(reduceMotion: reduceMotion)) { pickedTab = 3; sectionsExpanded = true }
            care.sessionsOpen = false
        }
        .onChange(of: selectedTab) { oldTab, newTab in
            tabDirection = Self.tabOrder(newTab) >= Self.tabOrder(oldTab) ? 1 : -1
        }
        .onAppear {
            if isEmbedded {
                monitor.refreshFullScan()
                care.loadSessions()
            }
            if care.sessionsOpen { pickedTab = 3; sectionsExpanded = true; care.sessionsOpen = false }
        }
        .onChange(of: monitor.dashboardVisible) { _, visible in
            if !visible && !isEmbedded { sectionsExpanded = false }
        }
        .onReceive(Timer.publish(every: 10, on: .main, in: .common).autoconnect()) { _ in
            if pendingAction?.requiresPlan == true && (isEmbedded || monitor.dashboardVisible) { care.refreshPlanIfStale() }
        }
        .onExitCommand {
            if care.spaceChecklistOpen && pendingAction == nil {
                closeSpaceChecklist()
            } else if pendingAction != nil {
                dismissAction()
            } else {
                onClose()
            }
        }
    }

    private var hasTopBanner: Bool {
        let dismissed = Set(dismissedAgentsRaw.split(separator: ",").map(String.init))
        let hasUpdates = showHeaderAndHero && updates.banner != nil
        return hasUpdates || AgentsAdvice.next(care.agents, dismissed: dismissed) != nil
    }

    /// Во встроенном виде (окно «Управление диском») разделы видны всегда.
    private var showsSections: Bool { isEmbedded || sectionsExpanded }

    private var dashboard: some View {
        VStack(spacing: 0) {
            if !isEmbedded {
                topWindowBar
                    .padding(.horizontal, 18)
                    .padding(.top, 10)
            }

            // Обновление и агенты появляются, только когда есть что сказать.
            if hasTopBanner {
                VStack(spacing: 8) {
                    if showHeaderAndHero { UpdateBanner() }
                    AgentsBanner(care: care)
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if showStorageHero {
                storageHero
                    .padding(.horizontal, 18)
                    .padding(.top, isEmbedded ? 4 : 6)
            }

            // Что прямо сейчас пишет на диск. Только в панели: опрос идёт, пока она открыта.
            if !isEmbedded && ActiveTasksLayout.shows(care.activeTasks) {
                ActiveTasksSection(care: care)
                    .padding(.horizontal, 12)
                    .padding(.top, 12)
                    .transition(.opacity)
            }

            DiskCareCard(care: care, onAction: triggerAction, deepRunning: deepRunning,
                         onShowDiskSections: {
                             withAnimation(PulseMotion.smooth(reduceMotion: reduceMotion)) {
                                 pickedTab = autoTab == 1 ? 2 : autoTab
                                 sectionsExpanded = true
                             }
                         })
                .padding(.horizontal, 18)
                .padding(.top, showStorageHero ? 10 : 6)

            Rectangle()
                .fill(Color.primary.opacity(0.07))
                .frame(height: 1)
                .padding(.top, 10)

            if showsSections {
            sectionTabs
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 5)

            // Встроенный вид делит прокрутку со страницей.
            // В панели все 4 вкладки живут в едином ZStack со стабильной высотой:
            // скролл, раскрытые строки и переключение остаются плавными и без пересоздания.
            if isEmbedded {
                Group {
                    embeddedResourceRows(for: selectedTab)
                }
                .id(selectedTab)
                .transition(embeddedTabTransition)
                .clipped()
                .animation(PulseMotion.spring(reduceMotion: reduceMotion), value: selectedTab)
            } else if ProcessInfo.processInfo.environment["DISKPULSE_SNAPSHOT"] != nil {
                Group {
                    if selectedTab == 3 {
                        SessionsList(care: care, pinnedHeight: Self.listHeight, showRefresh: false)
                            .frame(height: Self.listHeight)
                    } else {
                        ScrollView { resourceRows(for: selectedTab) }
                            .frame(height: Self.listHeight)
                            .pulseSoftTopEdge()
                    }
                }
            } else {
                ZStack(alignment: .top) {
                    ForEach([3, 2, 1, 0], id: \.self) { tabID in
                        let active = selectedTab == tabID
                        let delta = Self.tabOrder(tabID) - Self.tabOrder(selectedTab)
                        Group {
                            if tabID == 3 {
                                SessionsList(care: care, pinnedHeight: Self.listHeight, showRefresh: false)
                                    .frame(height: Self.listHeight)
                            } else {
                                ScrollView { resourceRows(for: tabID) }
                                    .frame(height: Self.listHeight)
                                    .pulseSoftTopEdge()
                            }
                        }
                        .opacity(active ? 1 : 0)
                        .offset(x: reduceMotion ? 0 : CGFloat(delta) * 16)
                        .allowsHitTesting(active)
                        .accessibilityHidden(!active)
                        .environment(\.pulseAnimationsPaused, animationsPaused || !active)
                    }
                }
                .frame(height: Self.listHeight)
                .clipped()
                .animation(PulseMotion.spring(reduceMotion: reduceMotion), value: selectedTab)
            }
            }

            if let msg = monitor.statusMessage ?? care.lastMessage {
                HStack(spacing: 7) {
                    Image(systemName: "info.circle")
                        .foregroundColor(.secondary)
                    Text(Self.statusText(msg))
                        .font(.system(size: 11))
                        .foregroundColor(.primary.opacity(0.8))
                        .lineLimit(2)
                    Spacer()
                }
                .help(msg)
                .padding(.horizontal, 18)
                .padding(.top, 6)
                .transition(.opacity)
            }

            footerSection
                .padding(.horizontal, 18)
                .padding(.top, 6)
                .padding(.bottom, isEmbedded ? 4 : 10)
        }
        .frame(width: isEmbedded ? nil : 440)
        .frame(maxWidth: isEmbedded ? .infinity : nil)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: hasTopBanner)
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: sectionsExpanded)
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: monitor.statusMessage ?? care.lastMessage)
    }

    /// Пока движок исполняет отмеченное, окно не закрывается: итог по каждой строке важнее.
    private func closeSpaceChecklist() {
        guard !care.isApplyingSpace else { return }
        withAnimation(sheetAnimation) { care.closeSpaceChecklist() }
    }

    static let listHeight: CGFloat = 240

    private func dismissAction() {
        care.resetPlan()
        withAnimation(sheetAnimation) { pendingAction = nil }
    }

    private func confirmationSheet(_ action: DestructiveAction) -> some View {
        ConfirmSheet(
                    action: action,
                    activity: care.status?.activity,
                    plan: care.plan,
                    isPlanning: care.isPlanning,
                    planError: care.planError,
                    onCancel: dismissAction,
                    onConfirm: { selection in
                        let toRun = action
                        withAnimation(sheetAnimation) {
                            pendingAction = nil
                        }
                        executeAction(toRun, selection: selection)
                    },
                    framed: !isEmbedded
                )
    }

    /// Keep engine diagnostics available in the tooltip without making the stack trace the headline.
    nonisolated static func statusText(_ message: String) -> String {
        guard message.hasPrefix("Traceback (most recent call last):") else { return message }
        if let lastLine = message.split(separator: "\n").last,
           let marker = lastLine.range(of: "Refused: ") {
            return localizedDiagnostic(String(lastLine[marker.upperBound...]))
        }
        return L("Не удалось выполнить действие")
    }

    // MARK: - Выполнение действий после подтверждения
    private func executeAction(_ action: DestructiveAction, selection: CleanupPlan.Selection?) {
        switch action {
        case .closeTab(let tab):
            monitor.closeWebTab(tab: tab)
        case .cleanApp(let app):
            guard let selection else { return }
            monitor.cleanAppCache(app: app, selection: selection)
        case .cleanDev(let dev):
            guard let selection else { return }
            monitor.cleanDevCache(item: dev, selection: selection)
        case .cleanAll:
            guard let selection else { return }
            deepRunning = false
            monitor.cleanAllSafe(selection: selection)
        case .cleanDeep:
            guard let selection else { return }
            deepRunning = true
            monitor.cleanAllSafe(deep: true, selection: selection)
        case .killOrphan(let o):
            care.terminate(o)
            care.refresh()
        }
    }
    
    private func triggerAction(_ action: DestructiveAction) {
        care.resetPlan()
        switch action {
        case .cleanAll: care.preparePlan()
        case .cleanDeep: care.preparePlan(deep: true)
        case .cleanApp(let app):
            let paths = monitor.supportedCachePaths(app.cachePaths)
            guard !paths.isEmpty else { monitor.revealInFinder(path: app.cachePaths.first ?? NSHomeDirectory()); return }
            care.preparePlan(cachePaths: paths)
        case .cleanDev(let dev):
            if dev.cleanedByEngine { care.preparePlan(only: ["derived_orphans", "pif", "module_cache"]) }
            else if dev.path == NSHomeDirectory() + "/.npm" { care.preparePlan(only: ["tool_caches"]) }
            else { care.preparePlan(cachePaths: [dev.path]) }
        default: break
        }
        // Cleanup and process termination always require explicit confirmation.
        withAnimation(sheetAnimation) { pendingAction = action }
    }

    private static func tabOrder(_ tabID: Int) -> Int {
        switch tabID {
        case 3: return 0
        case 2: return 1
        case 1: return 2
        default: return 3
        }
    }

    private var embeddedTabTransition: AnyTransition {
        if reduceMotion { return .opacity }
        return .asymmetric(
            insertion: .opacity.combined(with: .offset(x: tabDirection * 18)),
            removal: .opacity.combined(with: .offset(x: -tabDirection * 14))
        )
    }

    @ViewBuilder
    private func embeddedResourceRows(for tabID: Int) -> some View {
        resourceRows(for: tabID)
            .padding(.horizontal, isEmbedded ? 2 : 0)
    }

    private func resourceRows(for tabID: Int) -> some View {
        LazyVStack(spacing: 2) {
            if tabID == 0 {
                heavyWebTabsList
            } else if tabID == 1 {
                activeAppsList
            } else if tabID == 2 {
                developerCachesList
            } else {
                SessionsList(care: care)
            }
        }
        .padding(.horizontal, isEmbedded ? 4 : 12)
        .padding(.vertical, 2)
    }

    // MARK: - 1. Верхний бар окна: тихое имя слева, два значка справа
    private var topWindowBar: some View {
        HStack(alignment: .center, spacing: 2) {
            Text("DiskPulse")
                .font(.system(size: 12, weight: .semibold))
                .foregroundColor(.secondary)
            Spacer()
            Button {
                NotificationCenter.default.post(name: Notification.Name("DiskPulse.openManagement"), object: nil)
            } label: {
                Image(systemName: "gearshape")
            }
            .buttonStyle(PulseIconButtonStyle(size: 26))
            .pulseHelp(L("Управление диском"))
            Button(action: onClose) {
                Image(systemName: "xmark")
            }
            .buttonStyle(PulseIconButtonStyle(size: 26))
            .pulseHelp(L("Закрыть окно (Esc или клик снаружи)"))
        }
    }

    private var diskState: EnginePresentation.DiskState {
        EnginePresentation.diskState(care.status, freeGB: monitor.health.freeGB)
    }

    // MARK: - 2. Состояние диска: одна крупная цифра, тонкая полоса, причина одной строкой
    private var storageHero: some View {
        let state = diskState
        let reason = EnginePresentation.reason(care.status)
        let trend = EnginePresentation.trend(care.status)
        return VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(monitor.diskInfo.freeFormatted)
                        .font(.system(size: 32, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .tracking(-0.5)
                        .foregroundColor(.primary)
                        .contentTransition(.numericText())
                        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: monitor.diskInfo.freeFormatted)
                        .help(monitor.diskInfo.purgeableBytes > 0
                              ? L("+\(monitor.diskInfo.purgeableFormatted) может освободить macOS") + "\n"
                                + L("Очищаемое место: macOS освобождает его сама, когда место нужно")
                              : "")
                    Text(L("свободно из \(monitor.diskInfo.totalFormatted)"))
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                        .monospacedDigit()
                }
                Spacer(minLength: 8)
                StatusChip(text: state.title, attention: state.tone == .attention)
            }
            .accessibilityElement(children: .combine)

            PulseProgressBar(value: monitor.diskInfo.usedPercentage, height: 4)
                .padding(.top, 7)

            if reason != nil || trend != nil {
                VStack(alignment: .leading, spacing: 2) {
                    if let reason {
                        Text(reason)
                            .font(.system(size: 11.5))
                            .foregroundColor(.primary.opacity(0.75))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let trend {
                        Text(trend)
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                            .monospacedDigit()
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 5)
            }
        }
    }

    // MARK: - 3. Разделы: просто слова, выбранное — чернилами
    private var sectionTabs: some View {
        // Сначала то, что занимает диск; память (приложения, вкладки) — после.
        PulseSegmented(items: [
            .init(id: 3, title: L("Сессии"), count: care.sessions?.offered.count ?? 0, help: sectionExplanation(3)),
            .init(id: 2, title: L("Сборки"), count: monitor.devCaches.count, help: sectionExplanation(2)),
            .init(id: 1, title: L("Приложения"), count: monitor.apps.count, help: sectionExplanation(1)),
            .init(id: 0, title: L("Вкладки"), count: monitor.webTabs.count, help: sectionExplanation(0)),
        ], selection: Binding(get: { selectedTab }, set: { pickedTab = $0 }))
    }

    private func sectionExplanation(_ tag: Int) -> String {
        switch tag {
        case 0: L("Закрытие вкладок освобождает память, а не место на диске.")
        case 1: L("Память — RAM приложения. Кэш — файлы на диске.")
        case 2: L("Кэши сборок на диске. Перед удалением — проверка и план.")
        default: L("Файлы сессий на диске. Активные сессии защищены.")
        }
    }

    private var selectedTab: Int { pickedTab ?? autoTab }

    private var sheetAnimation: Animation? {
        reduceMotion ? nil : .spring(response: 0.28, dampingFraction: 0.82)
    }

    /// Раздел по умолчанию: где сейчас можно освободить место на диске.
    private var autoTab: Int {
        if (care.sessions?.offered.count ?? 0) > 0 { return 3 }
        if !monitor.devCaches.isEmpty { return 2 }
        return 1
    }

    // MARK: - 4. Список Вкладок
    private var heavyWebTabsList: some View {
        VStack(spacing: 2) {
            if monitor.isScanning && monitor.webTabs.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    Text(L("Сканирование открытых вкладок..."))
                        .font(.system(size: 12, weight: .medium))
                        .foregroundColor(.secondary)
                        .pulseShimmer(true)
                    PulsePlanScanner(rows: 3)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 8)
                .padding(.vertical, 10)
            } else if monitor.webTabs.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "safari")
                        .font(.system(size: 18, weight: .light))
                        .foregroundColor(.secondary.opacity(0.45))
                    Text(L("Тяжёлых вкладок не найдено"))
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 16)
            } else {
                ForEach(monitor.webTabs) { tab in
                    HStack(spacing: 10) {
                        tabIconView(tab: tab)
                        
                        VStack(alignment: .leading, spacing: 2) {
                            Text(tab.title)
                                .font(.system(size: 12.5, weight: .medium))
                                .lineLimit(1)
                            
                            HStack(spacing: 5) {
                                Image(systemName: "globe")
                                    .font(.system(size: 9))
                                    .foregroundColor(.secondary)
                                Text(tab.domain)
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary)
                                    .lineLimit(1)
                                
                                Text("•")
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary.opacity(0.5))
                                
                                Text(tab.browserName)
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary)
                            }
                        }
                        
                        Spacer(minLength: 8)
                        
                        if tab.memoryBytes != nil {
                        Text(tab.memoryFormatted)
                            .font(.system(size: 11.5, weight: .medium, design: .rounded))
                            .foregroundColor(.secondary)
                            .help(L("Память конкретной вкладки не измерена; память браузера показана в Приложениях"))
                            .clipShape(Capsule())
                        
                        }
                        Button {
                            triggerAction(.closeTab(tab))
                        } label: {
                            Image(systemName: "xmark")
                        }
                        .buttonStyle(PulseIconButtonStyle(size: 22))
                        .pulseHelp(L("Закрыть вкладку"))
                    }
                    .pulseRow()
                }
            }
        }
    }
    
    // MARK: - 5. Список Приложений
    private var activeAppsList: some View {
        VStack(spacing: 2) {
            if monitor.isScanning && monitor.apps.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    Text(L("Сканирование запущенных программ..."))
                        .font(.system(size: 12, weight: .medium))
                        .foregroundColor(.secondary)
                        .pulseShimmer(true)
                    PulsePlanScanner(rows: 3)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 8)
                .padding(.vertical, 10)
            } else if monitor.apps.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "square.grid.2x2")
                        .font(.system(size: 18, weight: .light))
                        .foregroundColor(.secondary.opacity(0.45))
                    Text(L("Активных приложений не найдено"))
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 16)
            } else {
                ForEach(monitor.apps) { app in
                    HStack(spacing: 10) {
                        appIconView(app: app)
                        
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(app.name)
                                    .font(.system(size: 12.5, weight: .medium))
                                    .lineLimit(1)
                                
                                if app.tabCount > 1 {
                                    Text(L("\(app.tabCount) вкладок/проц."))
                                        .font(.system(size: 9, weight: .medium))
                                        .foregroundColor(.secondary)
                                }
                            }
                            
                            HStack(spacing: 6) {
                                if app.memoryBytes > 0 {
                                    HStack(spacing: 3) {
                                        Text("RAM: " + app.memoryFormatted)
                                            .font(.system(size: 11, weight: .semibold, design: .rounded))
                                    }
                                    .help(L("Сумма RSS процессов приложения; общие страницы могут учитываться повторно"))
                                    .foregroundColor(app.memoryBytes > 2_000_000_000 ? .dpSignal : .secondary)
                                }
                                
                                if app.cacheBytes > 0 {
                                    if app.memoryBytes > 0 {
                                        Text("•")
                                            .font(.system(size: 11))
                                            .foregroundColor(.secondary.opacity(0.5))
                                    }
                                    HStack(spacing: 3) {
                                        Text(L("Кэш: \(app.cacheFormatted)"))
                                            .font(.system(size: 11, weight: .medium, design: .rounded))
                                    }
                                    .foregroundColor(.secondary)
                                }
                            }
                        }
                        
                        Spacer(minLength: 8)
                        
                        HStack(spacing: 4) {
                            if !app.cachePaths.isEmpty {
                                Button {
                                    if let first = app.cachePaths.first {
                                        monitor.revealInFinder(path: first)
                                    }
                                } label: {
                                    Image(systemName: "magnifyingglass")
                                }
                                .buttonStyle(PulseIconButtonStyle(size: 22))
                                .pulseHelp(L("Показать в Finder"))
                                
                                if app.cacheBytes > 5_000_000 && !monitor.supportedCachePaths(app.cachePaths).isEmpty {
                                    Button {
                                        triggerAction(.cleanApp(app))
                                    } label: {
                                        Image(systemName: "trash")
                                    }
                                    .buttonStyle(PulseIconButtonStyle(size: 22))
                                    .pulseHelp(L("Очистить кэш"))
                                }
                            }
                        }
                    }
                    .pulseRow()
                }
            }
        }
    }
    
    // MARK: - 6. Список Кэшей Сборок
    private var developerCachesList: some View {
        VStack(spacing: 2) {
            if monitor.devCaches.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "hammer")
                        .font(.system(size: 18, weight: .light))
                        .foregroundColor(.secondary.opacity(0.45))
                    Text(L("Крупных кэшей не найдено"))
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 16)
            } else {
                ForEach(monitor.devCaches) { item in
                    HStack(spacing: 10) {
                        devIconView(item: item)

                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name)
                                .font(.system(size: 12.5, weight: .medium))
                            Text(item.description)
                                .font(.system(size: 11))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                        }
                        
                        Spacer(minLength: 8)
                        
                        Text(item.sizeFormatted)
                            .help(L("Размер содержимого: ") + DiskCareBridge.bytes(item.logicalBytes ?? 0) + L("; оценка освобождения уточняется в плане"))
                            .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                            .monospacedDigit()
                            .foregroundColor(.primary)
                        
                        HStack(spacing: 4) {
                            Button {
                                monitor.revealInFinder(path: item.path)
                            } label: {
                                Image(systemName: "magnifyingglass")
                            }
                            .buttonStyle(PulseIconButtonStyle(size: 22))
                            .pulseHelp(L("Показать в Finder"))
                            
                            if item.isProtected {
                                Image(systemName: "lock.fill")
                                    .font(.system(size: 10.5))
                                    .foregroundColor(.secondary.opacity(0.7))
                                    .frame(width: 22, height: 22)
                                    .help(L("Защищён: общий склад пакетов живых сборок, снос = перекачка гигабайт"))
                            } else if item.cleanedByEngine || DiskScanner.isCleanableCache(item.path) || item.path == NSHomeDirectory() + "/.npm" {
                                Button {
                                    triggerAction(.cleanDev(item))
                                } label: {
                                    Image(systemName: "trash")
                                }
                                .buttonStyle(PulseIconButtonStyle(size: 22))
                                .disabled(item.cleanedByEngine && care.isBusy)
                                .pulseHelp(item.cleanedByEngine ? L("Убрать мусор сборок через автоуборку") : L("Очистить кэш"))
                            }
                        }
                    }
                    .pulseRow()
                }
            }
        }
    }
    
    // MARK: - Helpers
    @ViewBuilder
    private func devIconView(item: DeveloperCacheItem) -> some View {
        let icon: String = item.isProtected ? "lock.shield" : item.cleanedByEngine ? "hammer" : "shippingbox"
        ZStack {
            RoundedRectangle(cornerRadius: 6, style: .continuous)
                .fill(Color.primary.opacity(0.06))
                .frame(width: 24, height: 24)
            Image(systemName: icon)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundColor(.secondary)
        }
    }

    @ViewBuilder
    private func tabIconView(tab: WebTabItem) -> some View {
        if let appUrl = NSWorkspace.shared.urlForApplication(withBundleIdentifier: tab.browserBundleId) {
            let icon = NSWorkspace.shared.icon(forFile: appUrl.path)
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 24, height: 24)
                .shadow(color: .black.opacity(0.08), radius: 1, y: 1)
        } else if let runningApp = NSWorkspace.shared.runningApplications.first(where: {
            $0.bundleIdentifier == tab.browserBundleId || $0.localizedName?.lowercased() == tab.browserName.lowercased()
        }), let icon = runningApp.icon {
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 24, height: 24)
                .shadow(color: .black.opacity(0.08), radius: 1, y: 1)
        } else {
            Image(systemName: "safari")
                .font(.system(size: 12, weight: .medium))
                .foregroundColor(.secondary)
                .frame(width: 24, height: 24)
                .background(Color.dpRaised)
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
    }
    
    @ViewBuilder
    private func appIconView(app: AppResourceItem) -> some View {
        if let runningApp = NSWorkspace.shared.runningApplications.first(where: { $0.processIdentifier == app.pid }),
           let icon = runningApp.icon {
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 24, height: 24)
                .shadow(color: .black.opacity(0.08), radius: 1, y: 1)
        } else if let appUrl = NSWorkspace.shared.urlForApplication(withBundleIdentifier: app.bundleId) {
            let icon = NSWorkspace.shared.icon(forFile: appUrl.path)
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 24, height: 24)
                .shadow(color: .black.opacity(0.08), radius: 1, y: 1)
        } else {
            Image(systemName: "app.fill")
                .resizable()
                .scaledToFit()
                .frame(width: 24, height: 24)
                .foregroundColor(.secondary)
        }
    }
    
    // MARK: - 7. Подвал: обновить слева, выход справа — мелко и тихо
    private var footerSection: some View {
        let isRefreshing = selectedTab == 3 ? care.isScanningSessions : monitor.isScanning
        let usesEmptyShimmer = (selectedTab == 0 && monitor.webTabs.isEmpty)
            || (selectedTab == 1 && monitor.apps.isEmpty)
            || (selectedTab == 3 && (care.sessions?.shown.isEmpty ?? true))

        return HStack(spacing: 12) {
            if isRefreshing {
                HStack(spacing: 5) {
                    PulseRefreshIcon(spinning: true)
                    Text(L("Обновление…"))
                        .pulseShimmer(!usesEmptyShimmer)
                }
                .font(.system(size: 11))
                .foregroundColor(.secondary)
                .transition(.opacity)
            } else {
                Button {
                    if selectedTab == 3 {
                        care.scanSessions()
                    } else {
                        monitor.refreshFullScan()
                    }
                } label: {
                    Label(L("Обновить"), systemImage: "arrow.clockwise")
                }
                .buttonStyle(.plain)
                .font(.system(size: 11))
                .foregroundColor(.secondary)
                .transition(.opacity)
            }

            Spacer()

            if !isEmbedded {
                Button(L("Выход")) { NSApplication.shared.terminate(nil) }
                    .buttonStyle(.plain)
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
            }
        }
        .frame(minHeight: 18)
        // Кнопка разделов — ровно по центру панели, независимо от ширины «Обновить» и «Выход».
        .overlay(alignment: .center) {
            if !isEmbedded {
                Button {
                    withAnimation(PulseMotion.smooth(reduceMotion: reduceMotion)) { sectionsExpanded.toggle() }
                } label: {
                    HStack(spacing: 4) {
                        Text(sectionsExpanded ? L("Свернуть") : L("Сессии и приложения"))
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .semibold))
                            .rotationEffect(.degrees(sectionsExpanded ? 180 : 0))
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(Color.primary.opacity(0.06)))
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(.secondary)
                .help(sectionsExpanded ? L("Скрыть разделы") : L("Показать сессии, сборки, приложения и вкладки"))
            }
        }
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: isRefreshing)
    }
}

// MARK: - Favicon Loader
struct FaviconView: View {
    let domain: String
    
    // Значок сайта не загружается из сети: запрос к сервису фавиконок выдал бы
    // ему список открытых вкладок. DiskPulse работает только локально.
    var body: some View {
        fallbackView
    }
    
    private var fallbackView: some View {
        ZStack {
            Color.dpRaised
            Image(systemName: "safari")
                .font(.system(size: 12))
                .foregroundColor(.secondary)
        }
    }
}
