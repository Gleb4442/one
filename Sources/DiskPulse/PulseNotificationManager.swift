import Foundation
import Darwin
import UserNotifications

public struct QueuedNotification: Codable, Sendable {
    public let id: String
    public let title: String
    public let text: String
    public let ts: Double

    public init(id: String, title: String, text: String, ts: Double) {
        self.id = id
        self.title = title
        self.text = text
        self.ts = ts
    }
}

public final class PulseNotificationManager: NSObject, UNUserNotificationCenterDelegate, @unchecked Sendable {
    public static let shared = PulseNotificationManager()

    private let lock = NSLock()
    /// Доставка возможна: есть bundle id и пользователь разрешил уведомления. Только тогда
    /// DiskPulse отмечается живым (heartbeat) — иначе движок шлёт уведомление сам, через osascript.
    private var deliverable = false
    public var onNotificationClicked: (@MainActor @Sendable () -> Void)?

    public override init() {
        super.init()
    }

    public var isAvailable: Bool {
        Bundle.main.bundleIdentifier != nil
    }

    public func setup() {
        guard isAvailable else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, _ in
            self?.markDeliverable(granted)
        }
    }

    public func markDeliverable(_ value: Bool) {
        lock.lock(); defer { lock.unlock() }
        deliverable = value
    }

    /// Снять отметку «я разбираю очередь» (выход из приложения): движок вернётся к osascript.
    public func clearHeartbeat(in directory: String = EngineConfig.stateDir) {
        try? FileManager.default.removeItem(atPath: directory + "/app-heartbeat")
    }

    public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let callback = onNotificationClicked
        Task { @MainActor in
            callback?()
        }
        completionHandler()
    }

    public func post(title: String, body: String, identifier: String = UUID().uuidString) {
        guard isAvailable else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request, withCompletionHandler: nil)
    }

    @discardableResult
    public func drainQueue(from path: String = EngineConfig.notifyQueuePath) -> [QueuedNotification] {
        lock.lock()
        defer { lock.unlock() }

        let fm = FileManager.default
        let directory = (path as NSString).deletingLastPathComponent
        if deliverable {
            // Движок кладёт уведомления в очередь только пока этот файл свежий (<30 с).
            let beat = directory + "/app-heartbeat"
            if utimes(beat, nil) != 0 { fm.createFile(atPath: beat, contents: Data()) }
        }
        guard fm.fileExists(atPath: path) else { return [] }

        // Тот же flock берёт движок на чтение-изменение-запись очереди: запись, пришедшая
        // между нашим чтением и удалением, не пропадёт.
        let lockPath = (path as NSString).deletingPathExtension + ".lock"
        let lockFD = open(lockPath, O_CREAT | O_RDWR, 0o600)
        // Called on the main actor: leave the queue intact and retry on the next tick.
        guard lockFD >= 0 else { return [] }
        guard flock(lockFD, LOCK_EX | LOCK_NB) == 0 else { close(lockFD); return [] }
        defer { if lockFD >= 0 { close(lockFD) } }   // закрытие снимает блокировку

        guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
              let items = try? JSONDecoder().decode([QueuedNotification].self, from: data) else {
            try? fm.removeItem(atPath: path)
            return []
        }
        try? fm.removeItem(atPath: path)

        let now = Date().timeIntervalSince1970
        var dispatched: [QueuedNotification] = []
        for item in items {
            // Drop stale notifications older than 5 minutes
            if now - item.ts < 300 {
                post(title: item.title, body: item.text, identifier: item.id)
                dispatched.append(item)
            }
        }
        return dispatched
    }
}
