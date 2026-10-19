import Foundation

/// Builds before 1.2 used the bundle identifier `com.local.diskpulse`. Copy their panel settings once
/// so switching to `com.sverkaus.diskpulse` does not reset language and Dock choices.
enum LegacyDefaultsMigration {
    static let legacyDomain = "com.local.diskpulse"
    static let keys = ["showInDock", "interfaceLanguage"]
    static let marker = "migratedFromLegacyDomain"

    static func run(defaults: UserDefaults = .standard, legacy: UserDefaults? = UserDefaults(suiteName: legacyDomain),
                    bundleIdentifier: String? = Bundle.main.bundleIdentifier) {
        guard bundleIdentifier != legacyDomain, !defaults.bool(forKey: marker) else { return }
        defer { defaults.set(true, forKey: marker) }
        guard let legacy else { return }
        for key in keys where defaults.object(forKey: key) == nil {
            if let value = legacy.object(forKey: key) { defaults.set(value, forKey: key) }
        }
    }
}
