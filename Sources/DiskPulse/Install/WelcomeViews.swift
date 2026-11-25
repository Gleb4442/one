import SwiftUI
import AppKit

// Post-download screens: «Move to Applications» and the three-step welcome.
// Views only call the closures/controllers below; moving files and settings live in Core.

@MainActor
final class MoveToApplicationsController: ObservableObject {
    @Published var working = false
    @Published var failure: String?
    let bundle: URL
    let original: URL
    var onDecline: () -> Void = {}

    init(bundle: URL, original: URL) {
        self.bundle = bundle
        self.original = original
    }

    var fromDiskImage: Bool { AppLocation.diskImageVolume(of: original) != nil }

    func move() {
        working = true
        failure = nil
        let mover = AppMover()
        let identifier = Bundle.main.bundleIdentifier ?? "com.sverkaus.diskpulse"
        let source = FileManager.default.fileExists(atPath: original.path) ? original : bundle
        do {
            // An older copy may be running from Applications; it is replaced, so ask it to quit first.
            for other in NSRunningApplication.runningApplications(withBundleIdentifier: identifier)
            where other.processIdentifier != getpid() { other.terminate() }
            let canMove = !fromDiskImage && !source.path.contains("/AppTranslocation/")
            let destination = try mover.install(from: source, move: canMove)
            if let team = CodeSignatureTrust.currentTeamIdentifier(),
               (try? CodeSignatureTrust(teamIdentifier: team).check(candidate: destination, bundleIdentifier: identifier)) != nil {
                mover.clearQuarantine(destination)
            }
            try mover.relaunch(destination, ejecting: AppLocation.diskImageVolume(of: original), after: getpid())
            NSApp.terminate(nil)
        } catch {
            working = false
            failure = L("Не удалось переместить: \(error.localizedDescription)")
        }
    }

    func decline() {
        UserDefaults.standard.set(original.standardizedFileURL.path, forKey: FirstRun.moveDeclinedKey)
        onDecline()
    }
}

struct MoveToApplicationsView: View {
    @ObservedObject var controller: MoveToApplicationsController
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 14) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 56, height: 56)
                Image(systemName: "arrow.right").font(.system(size: 16, weight: .semibold)).foregroundColor(.secondary)
                Image(nsImage: NSWorkspace.shared.icon(forFile: "/Applications")).resizable().frame(width: 56, height: 56)
            }
            Text(L("Переместить DiskPulse в «Программы»?"))
                .font(.system(size: 17, weight: .semibold))
            Text(controller.fromDiskImage
                 ? L("Сейчас DiskPulse открыт прямо с образа диска. После извлечения образа он пропадёт, а автоуборка и обновления работают только из папки «Программы».")
                 : L("Сейчас DiskPulse лежит не в папке «Программы». Автоуборка и обновления работают только оттуда."))
                .font(.system(size: 12)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            if let failure = controller.failure {
                Text(failure).font(.system(size: 11)).foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
                    .transition(.opacity)
            }
            HStack(spacing: 8) {
                Button(L("Не сейчас")) { controller.decline() }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                    .disabled(controller.working)
                Spacer()
                if controller.working { PulseActivityIndicator(size: 16) }
                Button(L("Переместить и открыть")) { controller.move() }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                    .keyboardShortcut(.defaultAction)
                    .disabled(controller.working)
            }
        }
        .padding(24)
        .frame(width: 440)
        .background(PulseWindowGlass().ignoresSafeArea())
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: controller.failure)
    }
}

/// Three steps: what DiskPulse is → your settings → where to find it.
struct WelcomeView: View {
    @ObservedObject var care: DiskCareBridge
    @ObservedObject var updates: UpdateController = .shared
    var onFinish: () -> Void = {}

    @State private var step: Int
    @State private var movingForward = true
    @State private var autoClean = true
    @State private var notify = true
    @State private var checkUpdates = true
    @State private var openAtLogin = true
    @State private var pythonReady = SystemReadiness.pythonAvailable()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private let stableLocation = !AppLocation.isTemporary(Bundle.main.bundleURL)

    init(care: DiskCareBridge, updates: UpdateController = .shared, initialStep: Int = 0, onFinish: @escaping () -> Void = {}) {
        self.care = care
        self.updates = updates
        self.onFinish = onFinish
        _step = State(initialValue: initialStep)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Group {
                switch step {
                case 0: intro
                case 1: settings
                default: done
                }
            }
            .id(step)
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .transition(reduceMotion
                        ? .opacity
                        : .asymmetric(
                            insertion: .move(edge: movingForward ? .trailing : .leading).combined(with: .opacity),
                            removal: .move(edge: movingForward ? .leading : .trailing).combined(with: .opacity)
                        ))

            HStack(spacing: 6) {
                ForEach(0..<3, id: \.self) { index in
                    Capsule().fill(index == step ? Color.dpInk : Color.dpRaised)
                        .frame(width: index == step ? 18 : 6, height: 6)
                }
                Spacer()
                if step > 0 && step < 2 {
                    Button(L("Назад")) {
                        movingForward = false
                        withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) { step -= 1 }
                    }
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                }
                Button(step == 2 ? L("Открыть DiskPulse") : L("Дальше")) { advance() }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: false))
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(28)
        .frame(width: 540)
        .clipped()
        .background(PulseWindowGlass().ignoresSafeArea())
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: step)
    }

    private var appIcon: NSImage {
        if let icon = NSImage(contentsOfFile: "AppIcon.icns") ?? NSImage(contentsOfFile: Bundle.main.bundlePath + "/Contents/Resources/AppIcon.icns") {
            return icon
        }
        return NSApp.applicationIconImage
    }

    private var intro: some View {
        VStack(alignment: .leading, spacing: 20) {
            Image(nsImage: appIcon)
                .resizable()
                .frame(width: 56, height: 56)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                .shadow(color: Color.black.opacity(0.12), radius: 6, x: 0, y: 3)

            VStack(alignment: .leading, spacing: 4) {
                Text(L("Добро пожаловать в DiskPulse"))
                    .font(.system(size: 24, weight: .bold))
                Text(L("Умный контроль свободного места и безопасная очистка диска."))
                    .font(.system(size: 13))
                    .foregroundColor(.secondary)
            }

            VStack(alignment: .leading, spacing: 14) {
                point("menubar.rectangle",
                      L("Всегда под рукой"),
                      L("Свободное место на виду, быстрое открытие по ⌃⌥D."))
                point("checkmark.shield",
                      L("Безопасная очистка"),
                      L("Только возобновляемый кэш. Ваши файлы и проекты не трогаются."))
                point("lock.shield",
                      L("Полная приватность"),
                      L("Работает локально, без аккаунтов и сбора данных."))
            }
        }
    }

    private var settings: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(L("Настройте под себя")).font(.system(size: 22, weight: .semibold))
            Text(L("Всё можно поменять позже в настройках."))
                .font(.system(size: 12)).foregroundColor(.secondary)
            if !pythonReady {
                VStack(alignment: .leading, spacing: 8) {
                    Label(L("Для уборки нужны инструменты Apple (Command Line Tools)"), systemImage: "wrench.and.screwdriver")
                        .font(.system(size: 12, weight: .semibold))
                    Text(L("Бесплатный компонент от Apple, ставится системным окном за несколько минут. Без него DiskPulse только показывает место."))
                        .font(.system(size: 11)).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 8) {
                        Button(L("Установить")) { SystemReadiness.installCommandLineTools() }
                            .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                        Button(L("Проверить снова")) { pythonReady = SystemReadiness.pythonAvailable() }
                            .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                    }
                }
                .padding(12)
                .background(Color.dpRaised.opacity(0.45))
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            VStack(spacing: 0) {
                toggle($autoClean, L("Автоуборка в фоне"), L("Раз в 5 минут; чистит, только когда места мало"))
                    .disabled(!pythonReady || !stableLocation)
                    .opacity(pythonReady && stableLocation ? 1 : 0.5)
                divider
                toggle($notify, L("Уведомлять, когда места мало"), L("Обычные уведомления macOS"))
                divider
                toggle($checkUpdates, L("Проверять обновления"), L("Раз в день один запрос к GitHub, без данных о вас"))
                divider
                toggle($openAtLogin, L("Открывать при входе"), L("DiskPulse появится в строке меню после перезагрузки"))
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 4)
            .background(Color.dpRaised.opacity(0.45))
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
    }

    private var done: some View {
        VStack(alignment: .leading, spacing: 20) {
            ZStack {
                Circle()
                    .fill(Color.dpInk.opacity(0.12))
                    .frame(width: 44, height: 44)
                Image(systemName: "checkmark")
                    .font(.system(size: 20, weight: .bold))
                    .foregroundColor(.dpInk)
            }
            Text(L("Готово")).font(.system(size: 24, weight: .bold))
            VStack(alignment: .leading, spacing: 14) {
                point("arrow.up.right", L("Ищите значок в строке меню"), L("Справа вверху, рядом с часами: там свободное место и панель DiskPulse."))
                point("keyboard", L("⌃⌥D — из любого приложения"), L("Control + Option + D открывает и закрывает панель."))
                point("gearshape", L("Настройки и история"), L("Кнопка настроек — в панели DiskPulse: автоуборка, обновления, отчёты."))
            }
        }
    }

    private var divider: some View {
        Rectangle().fill(Color.primary.opacity(0.06)).frame(height: 1)
    }

    private func point(_ icon: String, _ title: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack {
                Circle()
                    .fill(Color.primary.opacity(0.06))
                    .frame(width: 32, height: 32)
                Image(systemName: icon)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.primary.opacity(0.85))
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13, weight: .semibold))
                Text(text).font(.system(size: 11.5)).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func toggle(_ value: Binding<Bool>, _ title: String, _ hint: String) -> some View {
        Toggle(isOn: value) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 12.5, weight: .medium))
                Text(hint).font(.system(size: 10.5)).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .toggleStyle(PulseSwitchStyle())
        .padding(.vertical, 8)
    }

    private func advance() {
        movingForward = true
        switch step {
        case 1:
            applySettings()
            withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) { step = 2 }
        case 2:
            FirstRun.completeWelcome()
            onFinish()
        default:
            withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) { step += 1 }
        }
    }

    /// The welcome is an explicit choice for every switch it shows, including leaving one off.
    private func applySettings() {
        let wantsClean = autoClean && pythonReady && stableLocation
        if wantsClean != (care.status?.auto.installed ?? false) { care.setAuto(wantsClean) }
        if notify != (care.status?.auto.notify ?? true) { care.setNotify(notify) }
        if updates.config.isConfigured { updates.setAutoCheck(checkUpdates) }
        if openAtLogin != LoginItem.isEnabled { LoginItem.set(openAtLogin) }
    }
}
