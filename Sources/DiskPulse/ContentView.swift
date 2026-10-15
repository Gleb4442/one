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
            return "Закрыть вкладку?"
        case .cleanApp(let app):
            return "Очистить кэш «\(app.name)»?"
        case .cleanDev(let dev):
            return "Очистить кэш «\(dev.name)»?"
        case .cleanAll:
            return "Почистить безопасно?"
        case .cleanDeep:
            return "Почистить глубже?"
        case .killOrphan(let o):
            return "Завершить процесс \(o.pid)?"
        }
    }
    
    var message: String {
        switch self {
        case .closeTab(let tab):
            return "Вкладка «\(tab.title)» будет закрыта в \(tab.browserName).\n\nОбъём освобождаемой памяти заранее неизвестен. Несохраненные данные на странице могут быть потеряны."
        case .cleanApp:
            return "Удаляются только поддерживаемые кэши после проверки. Если приложение работает, очистка будет пропущена. Данные Telegram очищайте в его настройках."
        case .cleanDev(let dev):
            if dev.cleanedByEngine {
                return "Уйдут только сборки удалённых воркtree, старый PIFCache и ModuleCache. Сборки, которые идут или нужны живым сессиям, останутся."
            }
            return "Кандидаты будут проверены движком. Неподдерживаемые, занятые и защищённые объекты останутся."
        case .cleanAll:
            return "Только мусор по белому списку: tmp завершённых задач Claude, сборки удалённых воркtree, старые кэши Xcode, npm, Docker.\n\nЖивые сборки, сессии и память агентов, склады SPM и личные файлы не трогаются."
        case .cleanDeep:
            return "Плюс сборки воркtree без активности сутки, симуляторы завершённых задач, .build и node_modules неактивных воркtree. Следующая сборка там будет полной — дольше обычного."
        case .killOrphan(let o):
            return "Сирота (родитель умер) работает \(DiskCareCard.age(o.age_s)):\n\(o.cmd)\n\nЗавершайте, только если это не чужая живая задача."
        }
    }
    
    var confirmButtonText: String {
        switch self {
        case .closeTab: return "Закрыть вкладку"
        case .cleanApp: return "Очистить файлы"
        case .cleanDev: return "Очистить кэш"
        case .cleanAll: return "Почистить"
        case .cleanDeep: return "Почистить глубже"
        case .killOrphan: return "Завершить"
        }
    }
    
    /// Строка под заголовком окна.
    var subtitle: String? {
        switch self {
        case .cleanAll: return "Только мусор по белому списку — пересоздаётся сам"
        case .cleanDeep: return "Безопасная уборка плюс то, что давно не трогали"
        case .cleanDev(let dev) where dev.cleanedByEngine: return "Через движок автоуборки, мимо живых сборок"
        default: return nil
        }
    }

    /// Разделы «Уйдёт / Не тронется». Пусто — окно покажет `message`.
    var removes: [String] {
        switch self {
        case .cleanAll:
            return ["tmp закрытых задач Claude (процесса нет 2+ часа)",
                    "Сборки удалённых воркtree",
                    "Старые кэши Xcode, npm, VS Code, Docker",
                    "Зависшие копии приложений из Загрузок"]
        case .cleanDeep:
            return ["Всё из безопасной уборки",
                    "Сборки и .build/node_modules воркtree без активности сутки",
                    "Выключенные симуляторы завершённых задач"]
        case .cleanDev(let dev) where dev.cleanedByEngine:
            return ["Сборки удалённых воркtree",
                    "PIFCache старше суток, ModuleCache старше 2 дней"]
        default:
            return []
        }
    }

    var keeps: [String] {
        switch self {
        case .cleanAll, .cleanDeep, .cleanDev:
            return ["Открытые сессии, даже ждущие ответа: история, память, tmp",
                    "Идущие сборки и запущенные симуляторы",
                    "Склады SPM, код и твои файлы"]
        default:
            return []
        }
    }

    var note: String? {
        switch self {
        case .cleanDeep: return "В неактивных воркtree следующая сборка будет полной, а в стёртых общих симуляторах приложение придётся поставить заново."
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
    
    @AppStorage("showInDock") private var showInDock: Bool = false
    
    @State private var selectedTab: Int = 0 // 0: Вкладки, 1: Приложения, 2: Кэши сборок
    @State private var pendingAction: DestructiveAction? = nil
    @Environment(\.colorScheme) private var scheme
    
    public init(monitor: DiskMonitor, onClose: @escaping () -> Void = {}) {
        self.monitor = monitor
        self.care = monitor.care
        self.onClose = onClose
    }
    
    public var body: some View {
        ZStack {
            // MARK: - Главный интерфейс
            VStack(spacing: 12) {
                // 1. Верхний бар окна
                topWindowBar
                    .padding(.horizontal, 16)
                    .padding(.top, 14)
                
                // 2. Цельная карточка памяти (Hero Card)
                storageHeroCard
                    .padding(.horizontal, 16)
                
                // 3. Автоуборка (движок diskcare.py)
                DiskCareCard(care: care, onAction: triggerAction)
                    .padding(.horizontal, 16)
                
                // 4. Переключатель разделов
                sectionTabs
                    .padding(.horizontal, 16)
                
                // 5. Основной список
                ScrollView(.vertical, showsIndicators: false) {
                    VStack(spacing: 5) {
                        if selectedTab == 0 {
                            heavyWebTabsList
                        } else if selectedTab == 1 {
                            activeAppsList
                        } else {
                            developerCachesList
                        }
                    }
                    .padding(5)
                }
                .frame(height: 230)
                .background(Color.dpRaised.opacity(0.35))
                .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                .padding(.horizontal, 16)
                
                // Статус тост (если есть)
                if let msg = monitor.statusMessage ?? care.lastMessage {
                    HStack(spacing: 7) {
                        Image(systemName: "info.circle.fill")
                            .foregroundColor(.dpInk)
                        Text(msg)
                            .font(.system(size: 11, weight: .medium))
                            .lineLimit(2)
                        Spacer()
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .pulseSurface(radius: 9)
                    .padding(.horizontal, 16)
                }
                
                // 6. Нижний футер
                footerSection
                    .padding(.horizontal, 16)
                    .padding(.bottom, 12)
            }
            .frame(width: 440)
            .background(
                ZStack {
                    VisualEffectView(material: .popover, blendingMode: .behindWindow)
                    Color.dpWindow.opacity(scheme == .dark ? 0.8 : 0.6)
                }
            )
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            
            // MARK: - Всплывающее окно подтверждения (In-Window Confirmation Modal)
            if let action = pendingAction {
                ZStack {
                    VisualEffectView(material: .popover, blendingMode: .withinWindow)
                        .overlay(Color.black.opacity(scheme == .dark ? 0.38 : 0.16))
                }
                .edgesIgnoringSafeArea(.all)
                .transition(.opacity)
                .onTapGesture {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                        pendingAction = nil
                    }
                }
                
                ConfirmSheet(
                    action: action,
                    activity: care.status?.activity,
                    plan: care.plan,
                    isPlanning: care.isPlanning,
                    planError: care.planError,
                    onShowPlan: { care.openPlan() },
                    onCancel: {
                        withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                            pendingAction = nil
                        }
                    },
                    onConfirm: {
                        let toRun = action
                        withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                            pendingAction = nil
                        }
                        executeAction(toRun)
                    }
                )
                .transition(.scale(scale: 0.95).combined(with: .opacity))
            }
        }
        .onReceive(Timer.publish(every: 10, on: .main, in: .common).autoconnect()) { _ in
            if pendingAction?.requiresPlan == true { care.refreshPlanIfStale() }
        }
        .onExitCommand {
            if pendingAction != nil {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                    pendingAction = nil
                }
            } else {
                onClose()
            }
        }
    }
    
    // MARK: - Выполнение действий после подтверждения
    private func executeAction(_ action: DestructiveAction) {
        switch action {
        case .closeTab(let tab):
            monitor.closeWebTab(tab: tab)
        case .cleanApp(let app):
            monitor.cleanAppCache(app: app)
        case .cleanDev(let dev):
            monitor.cleanDevCache(item: dev)
        case .cleanAll:
            monitor.cleanAllSafe()
        case .cleanDeep:
            monitor.cleanAllSafe(deep: true)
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
        withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) { pendingAction = action }
    }

    // MARK: - 1. Верхний бар окна
    private var topWindowBar: some View {
        HStack(alignment: .center, spacing: 8) {
            Image(systemName: "internaldrive.fill")
                .font(.system(size: 13, weight: .semibold))
                .foregroundColor(.primary)
            Text("DiskPulse")
                .font(.system(size: 13, weight: .semibold))
            
            Spacer()
            
            StatusChip(text: healthText, attention: monitor.health.freeGB < 15)
            
            Button(action: onClose) {
                Image(systemName: "xmark")
            }
            .buttonStyle(PulseIconButtonStyle(size: 22))
            .help("Закрыть окно (Esc или клик снаружи)")
        }
    }
    
    private var healthText: String {
        let free = monitor.health.freeGB
        return free >= 30 ? "Места достаточно" : free >= 15 ? "Места мало" : "Критически мало места"
    }
    
    // MARK: - 2. Цельная карточка памяти
    private var storageHeroCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(monitor.diskInfo.freeFormatted)
                        .font(.system(size: 26, weight: .semibold, design: .rounded))
                        .foregroundColor(.primary)
                    Text("Свободно")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.secondary)
                }
                
                Spacer()
                
                VStack(alignment: .trailing, spacing: 2) {
                    Text("\(monitor.diskInfo.usedFormatted) из \(monitor.diskInfo.totalFormatted)")
                        .font(.system(size: 11.5, weight: .medium, design: .rounded))
                        .foregroundColor(.primary.opacity(0.85))
                    Text("\(Int(monitor.diskInfo.usedPercentage * 100))% занято")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                }
            }
            
            GeometryReader { geo in
                let used = CGFloat(min(1.0, max(0.0, monitor.diskInfo.usedPercentage)))
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.dpRaised)
                    Capsule()
                        .fill(Color.dpInk)
                        .frame(width: max(8, geo.size.width * used))
                }
            }
            .frame(height: 5)
            
            if monitor.diskInfo.purgeableBytes > 0 {
                HStack(spacing: 3) {
                    PulseSparkles(size: 9)
                    Text("+\(monitor.diskInfo.purgeableFormatted) может освободить macOS")
                        .font(.system(size: 10))
                }
                .foregroundColor(.secondary)
            }
        }
        .padding(12)
        .pulseSurface()
    }
    
    // MARK: - 3. Переключатель разделов
    private var sectionTabs: some View {
        HStack(spacing: 3) {
            sectionTab(0, "safari", "Вкладки", monitor.webTabs.count)
            sectionTab(1, "square.grid.2x2", "Приложения", monitor.apps.count)
            sectionTab(2, "hammer", "Сборки", monitor.devCaches.count)
        }
        .padding(3)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.black.opacity(scheme == .dark ? 0.35 : 0.07))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .stroke(Color.white.opacity(scheme == .dark ? 0.05 : 0.1), lineWidth: 0.5)
        )
    }
    
    private func sectionTab(_ tag: Int, _ icon: String, _ title: String, _ count: Int) -> some View {
        let on = selectedTab == tag
        return Button {
            withAnimation(.easeOut(duration: 0.12)) { selectedTab = tag }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 10.5, weight: on ? .semibold : .regular))
                Text(title)
                    .font(.system(size: 11, weight: on ? .semibold : .medium))
                Text("\(count)")
                    .font(.system(size: 9.5, weight: on ? .bold : .medium, design: .rounded))
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(
                        Capsule()
                            .fill(on ? Color.white.opacity(scheme == .dark ? 0.16 : 0.12) : Color.clear)
                    )
                    .foregroundColor(on ? .primary : .secondary.opacity(0.8))
            }
            .foregroundColor(on ? .primary : .secondary)
            .frame(maxWidth: .infinity)
            .frame(height: 25)
            .background(
                Group {
                    if on {
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(scheme == .dark ? Color(white: 0.28) : Color.white)
                            .overlay(
                                RoundedRectangle(cornerRadius: 6, style: .continuous)
                                    .stroke(
                                        scheme == .dark
                                            ? Color.white.opacity(0.18)
                                            : Color.black.opacity(0.06),
                                        lineWidth: 0.5
                                    )
                            )
                            .shadow(
                                color: Color.black.opacity(scheme == .dark ? 0.35 : 0.10),
                                radius: 2.5,
                                y: 1
                            )
                    }
                }
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
    
    // MARK: - 4. Список Вкладок
    private var heavyWebTabsList: some View {
        VStack(spacing: 6) {
            if monitor.webTabs.isEmpty {
                VStack(spacing: 8) {
                    ProgressView()
                    Text("Сканирование открытых вкладок...")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
                .padding(.vertical, 40)
            } else {
                ForEach(monitor.webTabs) { tab in
                    HStack(spacing: 10) {
                        tabIconView(tab: tab)
                        
                        VStack(alignment: .leading, spacing: 2) {
                            Text(tab.title)
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                            
                            HStack(spacing: 5) {
                                Image(systemName: "globe")
                                    .font(.system(size: 9))
                                    .foregroundColor(.secondary)
                                Text(tab.domain)
                                    .font(.system(size: 10))
                                    .foregroundColor(.secondary)
                                    .lineLimit(1)
                                
                                Text("•")
                                    .font(.system(size: 10))
                                    .foregroundColor(.secondary)
                                
                                Text(tab.browserName)
                                    .font(.system(size: 10))
                                    .foregroundColor(.secondary)
                            }
                        }
                        
                        Spacer()
                        
                        Text(tab.memoryFormatted)
                            .font(.system(size: 10.5, weight: .semibold, design: .rounded))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3)
                            .background(Color.dpRaised)
                            .foregroundColor(.secondary)
                            .help("Память конкретной вкладки не измерена; память браузера показана в Приложениях")
                            .clipShape(Capsule())
                        
                        Button {
                            triggerAction(.closeTab(tab))
                        } label: {
                            Image(systemName: "xmark")
                        }
                        .buttonStyle(PulseIconButtonStyle(size: 22))
                        .help("Закрыть вкладку")
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.dpSurface.opacity(0.6))
                    )
                }
            }
        }
    }
    
    // MARK: - 5. Список Приложений
    private var activeAppsList: some View {
        VStack(spacing: 6) {
            if monitor.apps.isEmpty {
                VStack(spacing: 8) {
                    ProgressView()
                    Text("Сканирование запущенных программ...")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                }
                .padding(.vertical, 40)
            } else {
                ForEach(monitor.apps) { app in
                    HStack(spacing: 10) {
                        appIconView(app: app)
                        
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(app.name)
                                    .font(.system(size: 12, weight: .semibold))
                                    .lineLimit(1)
                                
                                if app.tabCount > 1 {
                                    Text("\(app.tabCount) вкладок/проц.")
                                        .font(.system(size: 9, weight: .medium))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1)
                                        .background(Color.dpRaised)
                                        .foregroundColor(.secondary)
                                        .clipShape(Capsule())
                                }
                            }
                            
                            HStack(spacing: 6) {
                                if app.memoryBytes > 0 {
                                    HStack(spacing: 3) {
                                        Image(systemName: "memorychip")
                                            .font(.system(size: 9))
                                        Text(app.memoryFormatted)
                                        .help("Сумма RSS процессов приложения; общие страницы могут учитываться повторно")
                                            .font(.system(size: 10, weight: .semibold))
                                    }
                                    .foregroundColor(app.memoryBytes > 2_000_000_000 ? .dpSignal : .secondary)
                                }
                                
                                if app.cacheBytes > 0 {
                                    Text("•")
                                        .font(.system(size: 10))
                                        .foregroundColor(.secondary)
                                    HStack(spacing: 3) {
                                        Image(systemName: "internaldrive")
                                            .font(.system(size: 9))
                                        Text("Кэш: \(app.cacheFormatted)")
                                            .font(.system(size: 10, weight: .semibold))
                                    }
                                    .foregroundColor(.primary)
                                }
                            }
                        }
                        
                        Spacer()
                        
                        HStack(spacing: 6) {
                            if !app.cachePaths.isEmpty {
                                Button {
                                    if let first = app.cachePaths.first {
                                        monitor.revealInFinder(path: first)
                                    }
                                } label: {
                                    Image(systemName: "magnifyingglass")
                                }
                                .buttonStyle(PulseIconButtonStyle(size: 22))
                                .help("Показать в Finder")
                                
                                if app.cacheBytes > 5_000_000 && !monitor.supportedCachePaths(app.cachePaths).isEmpty {
                                    Button {
                                        triggerAction(.cleanApp(app))
                                    } label: {
                                        Image(systemName: "trash")
                                    }
                                    .buttonStyle(PulseIconButtonStyle(size: 22))
                                    .help("Очистить кэш")
                                }
                            }
                        }
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.dpSurface.opacity(0.6))
                    )
                }
            }
        }
    }
    
    // MARK: - 6. Список Кэшей Сборок
    private var developerCachesList: some View {
        VStack(spacing: 6) {
            if monitor.devCaches.isEmpty {
                Text("Крупных кэшей не найдено")
                    .font(.system(size: 12))
                    .foregroundColor(.secondary)
                    .padding(.vertical, 40)
            } else {
                ForEach(monitor.devCaches) { item in
                    HStack(spacing: 10) {
                        if item.iconName == "sparkles" {
                            PulseSparkles(size: 15)
                                .foregroundColor(.secondary)
                                .frame(width: 26, height: 26)
                        } else {
                            Image(systemName: item.iconName)
                                .font(.system(size: 15))
                                .foregroundColor(.secondary)
                                .frame(width: 26, height: 26)
                        }
                        
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name)
                                .font(.system(size: 12, weight: .semibold))
                            Text(item.description)
                                .font(.system(size: 10))
                                .foregroundColor(.secondary)
                        }
                        
                        Spacer()
                        
                        Text(item.sizeFormatted)
                            .help("Размер содержимого: " + DiskCareBridge.bytes(item.logicalBytes ?? 0) + "; оценка освобождения уточняется в плане")
                            .font(.system(size: 12, weight: .bold, design: .rounded))
                            .foregroundColor(.primary)
                        
                        HStack(spacing: 6) {
                            Button {
                                monitor.revealInFinder(path: item.path)
                            } label: {
                                Image(systemName: "magnifyingglass")
                            }
                            .buttonStyle(PulseIconButtonStyle(size: 22))
                            .help("Показать в Finder")
                            
                            if item.isProtected {
                                Image(systemName: "lock.fill")
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary)
                                    .help("Защищён: общий склад пакетов живых сборок, снос = перекачка гигабайт")
                            } else if item.cleanedByEngine || DiskScanner.isCleanableCache(item.path) || item.path == NSHomeDirectory() + "/.npm" {
                                Button {
                                    triggerAction(.cleanDev(item))
                                } label: {
                                    Image(systemName: "trash")
                                }
                                .buttonStyle(PulseIconButtonStyle(size: 22))
                                .disabled(item.cleanedByEngine && care.isBusy)
                                .help(item.cleanedByEngine ? "Убрать мусор сборок через автоуборку" : "Очистить кэш")
                            }
                        }
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.dpSurface.opacity(0.6))
                    )
                }
            }
        }
    }
    
    // MARK: - Helpers
    @ViewBuilder
    private func tabIconView(tab: WebTabItem) -> some View {
        if let appUrl = NSWorkspace.shared.urlForApplication(withBundleIdentifier: tab.browserBundleId) {
            let icon = NSWorkspace.shared.icon(forFile: appUrl.path)
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 28, height: 28)
                .shadow(color: .black.opacity(0.1), radius: 1, y: 1)
        } else if let runningApp = NSWorkspace.shared.runningApplications.first(where: {
            $0.bundleIdentifier == tab.browserBundleId || $0.localizedName?.lowercased() == tab.browserName.lowercased()
        }), let icon = runningApp.icon {
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 28, height: 28)
                .shadow(color: .black.opacity(0.1), radius: 1, y: 1)
        } else {
            Image(systemName: "safari")
                .font(.system(size: 13, weight: .medium))
                .foregroundColor(.secondary)
                .frame(width: 28, height: 28)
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
                .frame(width: 28, height: 28)
                .shadow(color: .black.opacity(0.1), radius: 1, y: 1)
        } else if let appUrl = NSWorkspace.shared.urlForApplication(withBundleIdentifier: app.bundleId) {
            let icon = NSWorkspace.shared.icon(forFile: appUrl.path)
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .scaledToFit()
                .frame(width: 28, height: 28)
                .shadow(color: .black.opacity(0.1), radius: 1, y: 1)
        } else {
            Image(systemName: "app.fill")
                .resizable()
                .scaledToFit()
                .frame(width: 28, height: 28)
                .foregroundColor(.secondary)
        }
    }
    
    // MARK: - 7. Footer
    private var footerSection: some View {
        HStack(spacing: 14) {
            if monitor.isScanning {
                HStack(spacing: 5) {
                    ProgressView()
                        .controlSize(.mini)
                    Text("Обновление…")
                }
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
            } else {
                Button {
                    monitor.refreshFullScan()
                } label: {
                    Label("Обновить", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.plain)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundColor(.primary.opacity(0.8))
            }
            
            Toggle(isOn: $showInDock) {
                Text("В Dock")
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
            }
            .toggleStyle(PulseSwitchStyle(compact: true))
            .onChange(of: showInDock) { _, newValue in
                NSApp.setActivationPolicy(newValue ? .regular : .accessory)
            }
            
            Spacer()
            
            Button("Выход") {
                NSApplication.shared.terminate(nil)
            }
            .buttonStyle(.plain)
            .font(.system(size: 10.5))
            .foregroundColor(.secondary)
        }
    }
}

// MARK: - Visual Effect View
struct VisualEffectView: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    let blendingMode: NSVisualEffectView.BlendingMode

    func makeNSView(context: Context) -> NSVisualEffectView {
        let visualEffectView = NSVisualEffectView()
        visualEffectView.material = material
        visualEffectView.blendingMode = blendingMode
        visualEffectView.state = .active
        return visualEffectView
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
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
