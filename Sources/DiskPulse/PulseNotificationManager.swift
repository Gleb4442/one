import Foundation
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
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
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
        guard fm.fileExists(atPath: path) else { return [] }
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
