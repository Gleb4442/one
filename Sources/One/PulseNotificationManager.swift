import Foundation
import Darwin
import AppKit
import UserNotifications

public struct QueuedNotification: Codable, Sendable {
    public let id: String
    public let title: String
    public let text: String
    public let ts: Double
    public var kind: String? = nil
    public var limit: Int64? = nil
    public var decision: String? = nil
    public var amount: Int64? = nil

    public init(id: String, title: String, text: String, ts: Double, kind: String = "review", limit: Int64? = nil) {
        self.id = id
        self.title = title
        self.text = text
        self.ts = ts
        self.kind = kind
        self.limit = limit
    }
}

public final class PulseNotificationManager: NSObject, UNUserNotificationCenterDelegate, @unchecked Sendable {
    public static let shared = PulseNotificationManager()

    private let lock = NSLock()
    /// System permission is checked separately from the app heartbeat.
    private var deliverable = false
    public var onNotificationClicked: (@MainActor @Sendable (String, String?) -> Void)?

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
        let review = UNNotificationAction(identifier: "review", title: L("Показать варианты"), options: .foreground)
        let build = UNNotificationAction(identifier: "review", title: L("Посмотреть сборку"), options: .foreground)
        center.setNotificationCategories([
            UNNotificationCategory(identifier: "space", actions: [review], intentIdentifiers: []),
            UNNotificationCategory(identifier: "decision", actions: [build], intentIdentifiers: [])
        ])
        refreshPermission()
    }

    public func requestPermission() {
        guard isAvailable else { return }
        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { settings in
            if settings.authorizationStatus == .denied {
                Task { @MainActor in
                    if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") {
                        NSWorkspace.shared.open(url)
                    }
                }
            } else if settings.authorizationStatus == .notDetermined {
                UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in
                    self.refreshPermission()
                }
            }
        }
    }

    private func refreshPermission() {
        guard isAvailable else { return }
        UNUserNotificationCenter.current().getNotificationSettings { [weak self] settings in
            self?.markDeliverable(settings.authorizationStatus == .authorized ||
                                  settings.authorizationStatus == .provisional)
        }
    }

    public func markDeliverable(_ value: Bool) {
        lock.lock(); defer { lock.unlock() }
        deliverable = value
    }

    /// Снять отметку «я разбираю очередь» (выход из приложения).
    public func clearHeartbeat(in directory: String = EngineConfig.stateDir) {
        try? FileManager.default.removeItem(atPath: directory + "/app-heartbeat")
    }

    public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list])
    }

    public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let callback = onNotificationClicked
        let info = response.notification.request.content.userInfo
        let kind = info["kind"] as? String ?? "review"
        let decision = info["decision"] as? String
        Task { @MainActor in
            callback?(kind, decision)
        }
        completionHandler()
    }

    public func post(title: String, body: String, identifier: String = UUID().uuidString,
                     kind: String = "review", decision: String? = nil) {
        guard isAvailable else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.userInfo = ["kind": kind]
        if let decision {
            content.userInfo["decision"] = decision
        }
        if kind == "space" {
            content.categoryIdentifier = decision == nil ? "space" : "decision"
        }
        let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request, withCompletionHandler: nil)
    }

    @discardableResult
    public func drainQueue(from path: String = EngineConfig.notifyQueuePath) -> [QueuedNotification] {
        refreshPermission()
        lock.lock()
        defer { lock.unlock() }

        let fm = FileManager.default
        let directory = (path as NSString).deletingLastPathComponent
        try? fm.createDirectory(atPath: directory, withIntermediateDirectories: true)
        let beat = directory + "/app-heartbeat"
        if utimes(beat, nil) != 0 { fm.createFile(atPath: beat, contents: Data()) }
        guard deliverable, fm.fileExists(atPath: path) else { return [] }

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
        let config = (try? Data(contentsOf: URL(fileURLWithPath: directory + "/config.json")))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        var volume = statfs()
        let volumePath = fm.fileExists(atPath: "/System/Volumes/Data") ? "/System/Volumes/Data" : NSHomeDirectory()
        let free = statfs(volumePath, &volume) == 0 ? Int64(volume.f_bavail) * Int64(volume.f_bsize) : nil
        let decisions = (try? Data(contentsOf: URL(fileURLWithPath: directory + "/decisions.json")))
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        let pending = decisions?["pending"] as? [[String: Any]] ?? []
        var dispatched: [QueuedNotification] = []
        for item in items {
            guard let kind = item.kind, (0..<300).contains(now - item.ts) else { continue }
            switch kind {
            case "space":
                guard config["notify"] as? Bool != false, let free, let limit = item.limit, free < limit else { continue }
                if let id = item.decision, !pending.contains(where: {
                    $0["id"] as? String == id && ($0["expires"] as? Double ?? 0) > now
                }) { continue }
            case "ready", "ready-once":
                guard kind == "ready-once" || config["notify_build_ready"] as? Bool == true else { continue }
                if let limit = item.limit, (free ?? 0) < limit { continue }
            case "review":
                guard config["notify"] as? Bool != false else { continue }
            default:
                continue
            }
            var title = L(PulseString(key: item.title))
            var body = L(PulseString(key: item.text))
            let formatter = ByteCountFormatter()
            formatter.countStyle = .binary
            if kind == "space", let amount = item.amount {
                title = L("Можно освободить \(formatter.string(fromByteCount: amount))")
            } else if kind == "space", let free, let limit = item.limit {
                body = L("Нужно освободить ещё \(formatter.string(fromByteCount: limit - free)).")
            }
            post(title: title, body: body, identifier: item.id, kind: kind, decision: item.decision)
            dispatched.append(item)
        }
        return dispatched
    }
}
