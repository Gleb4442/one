import Foundation

/// Builds released as DiskPulse used the bundle identifier `com.sverkaus.diskpulse`. Copy their panel
/// settings once so switching to `com.sverkaus.one` does not reset language and Dock choices, and reclaim
/// regenerable caches left under the retired bundle identifier.
enum LegacyDefaultsMigration {
    static let legacyDomain = "com.sverkaus.diskpulse"
    static let keys = ["showInDock", "interfaceLanguage"]
    static let marker = "migratedFromLegacyDomain"
    static let cacheCleanupMarker = "cleanedLegacyCaches"
    static let legacyCacheSubdirs = ["Caches", "HTTPStorages"]

    static func run(defaults: UserDefaults = .standard, legacy: UserDefaults? = UserDefaults(suiteName: legacyDomain),
                    bundleIdentifier: String? = Bundle.main.bundleIdentifier,
                    libraryURL: URL? = nil, fileManager: FileManager = .default) {
        guard bundleIdentifier != legacyDomain else { return }
        if !defaults.bool(forKey: marker) {
            defer { defaults.set(true, forKey: marker) }
            if let legacy {
                for key in keys where defaults.object(forKey: key) == nil {
                    if let value = legacy.object(forKey: key) { defaults.set(value, forKey: key) }
                }
            }
        }
        if let libraryURL {
            cleanupLegacyCaches(defaults: defaults, libraryURL: libraryURL,
                                bundleIdentifier: bundleIdentifier, fileManager: fileManager)
        }
    }

    static func cleanupLegacyCaches(defaults: UserDefaults = .standard, libraryURL: URL,
                                    bundleIdentifier: String? = Bundle.main.bundleIdentifier,
                                    fileManager: FileManager = .default) {
        guard bundleIdentifier != legacyDomain, !defaults.bool(forKey: cacheCleanupMarker) else { return }
        defer { defaults.set(true, forKey: cacheCleanupMarker) }
        for subdir in legacyCacheSubdirs {
            let target = libraryURL
                .appendingPathComponent(subdir, isDirectory: true)
                .appendingPathComponent(legacyDomain, isDirectory: true)
            guard fileManager.fileExists(atPath: target.path) else { continue }
            try? fileManager.removeItem(at: target)
        }
    }
}
