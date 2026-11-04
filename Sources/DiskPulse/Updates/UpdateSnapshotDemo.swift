import Foundation
import CryptoKit

/// Fictional offer for DISKPULSE_SNAPSHOT renders: a throw-away key signs a fake manifest in memory.
/// Nothing is fetched or installed.
@MainActor
enum UpdateSnapshotDemo {
    private struct MemoryFeed: UpdateFetching {
        let files: [URL: Data]
        func fetch(_ url: URL, limit: Int) async throws -> Data {
            guard let data = files[url] else { throw UpdateError.badResponse }
            return data
        }
        func download(_ url: URL, expectedSize: Int64, to destination: URL,
                      progress: @escaping @Sendable (Double) -> Void) async throws { throw UpdateError.network }
    }

    static func controller() async -> UpdateController {
        let key = Curve25519.Signing.PrivateKey()
        let feed = URL(string: "https://github.com/Gleb4442/diskpulse/releases/latest/download/update.json")!
        let offer = UpdateManifest(
            schema: 1, version: "1.3.0", build: 120, published: "2026-11-02T10:00:00Z", minimumSystem: "15.0",
            critical: false, url: "https://github.com/Gleb4442/diskpulse/releases/download/v1.3.0/DiskPulse-1.3.0.zip",
            size: 2_100_000, sha256: String(repeating: "0", count: 64),
            notes: ["en": "### Added\n- Faster scan of large build folders\n- **Pin** a folder from the panel\n\n### Fixed\n- Notification could repeat after sleep",
                    "ru": "### Добавлено\n- Быстрее сканирует большие папки сборок\n- Папку можно **закрепить** прямо из панели\n\n### Исправлено\n- Уведомление могло повторяться после сна"],
            page: "https://github.com/Gleb4442/diskpulse/releases/tag/v1.3.0")
        let data = (try? JSONEncoder().encode(offer)) ?? Data()
        let signature = Data(((try? key.signature(for: data))?.base64EncodedString() ?? "").utf8)
        let config = UpdateConfig(feedURL: feed, publicKeyBase64: key.publicKey.rawRepresentation.base64EncodedString(),
                                  currentVersion: AppVersion("1.2.0"), currentBuild: 100,
                                  bundleIdentifier: "com.sverkaus.diskpulse")
        // Absolute suite name: the plist lands in the temporary folder, not in ~/Library/Preferences.
        let suite = FileManager.default.temporaryDirectory.appendingPathComponent("diskpulse-snapshot-\(UUID().uuidString)").path
        let defaults = UserDefaults(suiteName: suite) ?? .standard
        defaults.set(true, forKey: "updates.autoCheck")
        defaults.set(try? JSONEncoder().encode([UpdateRecord(from: "1.1.0", to: "1.2.0",
                                                              date: Date(timeIntervalSince1970: 1_792_000_000))]),
                     forKey: "updates.history")
        let controller = UpdateController(config: config, defaults: defaults,
                                          fetcher: MemoryFeed(files: [feed: data, URL(string: feed.absoluteString + ".sig")!: signature]),
                                          trust: CodeSignatureTrust(teamIdentifier: "ABCDE12345"),
                                          bundleURL: URL(fileURLWithPath: "/Applications/DiskPulse.app"))
        controller.checkNow(userInitiated: true)
        await controller.waitForWork()
        return controller
    }

    static func downloadingController() async -> UpdateController {
        let controller = await controller()
        controller.setPhaseForTesting(.downloading(0.68))
        return controller
    }
}
