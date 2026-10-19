import Foundation
import CryptoKit

// Pure update logic: versions, the signed manifest, trust policy. No network, no UI.
// See docs/UPDATES.md for the whole flow.

/// Semantic version: `1.2.0`, `1.2.0-beta.1`. A leading `v` is accepted.
public struct AppVersion: Comparable, Hashable, Sendable, CustomStringConvertible {
    public let numbers: [Int]
    public let prerelease: [String]

    public init?(_ text: String) {
        var value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if value.hasPrefix("v") { value.removeFirst() }
        let parts = value.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard let core = parts.first, !core.isEmpty else { return nil }
        var numbers: [Int] = []
        for piece in core.split(separator: ".", omittingEmptySubsequences: false) {
            guard !piece.isEmpty, piece.allSatisfy(\.isASCII), let number = Int(piece), number >= 0 else { return nil }
            numbers.append(number)
        }
        guard (1...4).contains(numbers.count) else { return nil }
        var prerelease: [String] = []
        if parts.count == 2 {
            prerelease = parts[1].split(separator: ".", omittingEmptySubsequences: false).map(String.init)
            guard prerelease.allSatisfy({ !$0.isEmpty && $0.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber) } })
            else { return nil }
        }
        self.numbers = numbers
        self.prerelease = prerelease
    }

    public var description: String {
        numbers.map(String.init).joined(separator: ".") + (prerelease.isEmpty ? "" : "-" + prerelease.joined(separator: "."))
    }

    public static func < (lhs: AppVersion, rhs: AppVersion) -> Bool {
        let width = max(lhs.numbers.count, rhs.numbers.count)
        for index in 0..<width {
            let l = index < lhs.numbers.count ? lhs.numbers[index] : 0
            let r = index < rhs.numbers.count ? rhs.numbers[index] : 0
            if l != r { return l < r }
        }
        // 1.2.0-beta < 1.2.0
        if lhs.prerelease.isEmpty != rhs.prerelease.isEmpty { return !lhs.prerelease.isEmpty }
        for (l, r) in zip(lhs.prerelease, rhs.prerelease) where l != r {
            switch (Int(l), Int(r)) {
            case let (a?, b?): return a < b
            case (.some, nil): return true
            case (nil, .some): return false
            default: return l < r
            }
        }
        return lhs.prerelease.count < rhs.prerelease.count
    }

    public static func == (lhs: AppVersion, rhs: AppVersion) -> Bool { !(lhs < rhs) && !(rhs < lhs) }
    public func hash(into hasher: inout Hasher) {
        var trimmed = numbers
        while trimmed.count > 1, trimmed.last == 0 { trimmed.removeLast() }
        hasher.combine(trimmed); hasher.combine(prerelease)
    }
}

/// `update.json`, published next to every release and signed with Ed25519 (`update.json.sig`).
public struct UpdateManifest: Codable, Equatable, Sendable {
    public var schema: Int
    public var version: String
    public var build: Int
    public var published: String
    public var minimumSystem: String
    public var critical: Bool
    public var url: String
    public var size: Int64
    public var sha256: String
    public var notes: [String: String]
    public var page: String

    enum CodingKeys: String, CodingKey {
        case schema, version, build, published, critical, url, size, sha256, notes, page
        case minimumSystem = "minimum_system"
    }

    public static let supportedSchema = 1
    /// Manifest and signature are tiny; anything bigger is not ours.
    public static let maxManifestBytes = 256 * 1024
    public static let maxSignatureBytes = 1024
    /// The app is a few MB; a zip above this is refused before download.
    public static let maxArchiveBytes: Int64 = 200 * 1024 * 1024

    public func notes(for language: InterfaceLanguage) -> String {
        notes[language.rawValue] ?? notes["en"] ?? notes.values.sorted().first ?? ""
    }

    public var publishedDate: Date? { ISO8601DateFormatter().date(from: published) }
}

public enum UpdateError: Error, Equatable, Sendable {
    case notConfigured
    case network
    case badResponse
    case badSignature
    case unsupportedSchema
    case damaged
    case requiresSystem(String)
    case notWritable
    case notInApplications
    case untrustedBundle
    case sourceBuild
    case cleaningInProgress

    /// Russian template = PulseCatalog key; rendered with L() in the UI.
    public var message: PulseString {
        switch self {
        case .notConfigured: return "Обновления не настроены в этой сборке"
        case .network: return "нет связи с сервером обновлений"
        case .badResponse, .unsupportedSchema: return "сервер вернул неверные данные"
        case .badSignature: return "подпись обновления не прошла проверку"
        case .damaged: return "файл обновления повреждён"
        case .requiresSystem(let version): return "нужна macOS \(version) или новее"
        case .notWritable: return "нет прав на запись в папку приложения"
        case .notInApplications: return "приложение запущено не из папки «Программы»"
        case .untrustedBundle: return "подпись обновления не прошла проверку"
        case .sourceBuild: return "Эта сборка собрана из исходников: обновите её через git pull && ./install.sh"
        case .cleaningInProgress: return "Дождитесь окончания уборки"
        }
    }
}

/// Where update traffic may go. Everything else is refused, including redirects.
public enum UpdateHostPolicy {
    public static let allowedHosts: Set<String> = [
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    ]

    /// Loopback over plain http exists only for the local end-to-end test (feed override).
    public static func isAllowed(_ url: URL, allowLoopback: Bool = false) -> Bool {
        guard let scheme = url.scheme?.lowercased(), let host = url.host?.lowercased() else { return false }
        if url.user != nil || url.password != nil { return false }
        if allowLoopback, ["127.0.0.1", "localhost"].contains(host), scheme == "http" || scheme == "https" { return true }
        return scheme == "https" && allowedHosts.contains(host)
    }
}

public enum UpdateSignature {
    public static func publicKey(base64: String) -> Curve25519.Signing.PublicKey? {
        guard let raw = Data(base64Encoded: base64.trimmingCharacters(in: .whitespacesAndNewlines)), raw.count == 32
        else { return nil }
        return try? Curve25519.Signing.PublicKey(rawRepresentation: raw)
    }

    public static func verify(_ data: Data, signature: Data, key: Curve25519.Signing.PublicKey) -> Bool {
        guard let text = String(data: signature, encoding: .utf8),
              let raw = Data(base64Encoded: text.trimmingCharacters(in: .whitespacesAndNewlines)), raw.count == 64
        else { return false }
        return key.isValidSignature(raw, for: data)
    }

    public static func sha256(fileAt url: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try handle.read(upToCount: 1 << 20), !chunk.isEmpty { hasher.update(data: chunk) }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

/// Build-time settings from Info.plist (written by build_app.sh), plus the test-only feed override.
public struct UpdateConfig: Sendable {
    public var feedURL: URL?
    public var publicKeyBase64: String?
    public var currentVersion: AppVersion?
    public var currentBuild: Int
    public var bundleIdentifier: String
    public var allowLoopback: Bool
    public var releasesPage: URL

    public static let defaultReleasesPage = URL(string: "https://github.com/Gleb4442/diskpulse/releases")!

    public init(feedURL: URL?, publicKeyBase64: String?, currentVersion: AppVersion?, currentBuild: Int,
                bundleIdentifier: String, allowLoopback: Bool = false, releasesPage: URL = defaultReleasesPage) {
        self.feedURL = feedURL; self.publicKeyBase64 = publicKeyBase64
        self.currentVersion = currentVersion; self.currentBuild = currentBuild
        self.bundleIdentifier = bundleIdentifier; self.allowLoopback = allowLoopback
        self.releasesPage = releasesPage
    }

    public static func fromBundle(_ bundle: Bundle = .main,
                                  environment: [String: String] = ProcessInfo.processInfo.environment) -> UpdateConfig {
        let info = bundle.infoDictionary ?? [:]
        var feed = (info["DPUpdateFeedURL"] as? String).flatMap(URL.init(string:))
        var loopback = false
        // The signature check still applies: an override can only point at a feed signed with our key.
        if let override = environment["DISKPULSE_UPDATE_FEED"], let url = URL(string: override) {
            feed = url; loopback = true
        }
        if let url = feed, !UpdateHostPolicy.isAllowed(url, allowLoopback: loopback) { feed = nil }
        let key = (info["DPUpdatePublicKey"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        return UpdateConfig(
            feedURL: feed,
            publicKeyBase64: key,
            currentVersion: (info["CFBundleShortVersionString"] as? String).flatMap(AppVersion.init),
            currentBuild: Int(info["CFBundleVersion"] as? String ?? "") ?? 0,
            bundleIdentifier: bundle.bundleIdentifier ?? "com.sverkaus.diskpulse",
            allowLoopback: loopback)
    }

    public var isConfigured: Bool {
        feedURL != nil && currentVersion != nil && publicKeyBase64.flatMap(UpdateSignature.publicKey) != nil
    }

    public var signatureURL: URL? { feedURL.map { URL(string: $0.absoluteString + ".sig")! } }
}

public enum UpdateDecision: Equatable, Sendable {
    case upToDate
    case available(UpdateManifest)
}

public enum UpdatePolicy {
    /// Verifies the signature, then decides. Order matters: nothing in the manifest is trusted before the signature.
    public static func evaluate(manifestData: Data, signature: Data, config: UpdateConfig,
                                system: OperatingSystemVersion = ProcessInfo.processInfo.operatingSystemVersion)
        throws -> UpdateDecision {
        guard let keyText = config.publicKeyBase64, let key = UpdateSignature.publicKey(base64: keyText),
              let current = config.currentVersion else { throw UpdateError.notConfigured }
        guard manifestData.count <= UpdateManifest.maxManifestBytes,
              signature.count <= UpdateManifest.maxSignatureBytes else { throw UpdateError.badResponse }
        guard UpdateSignature.verify(manifestData, signature: signature, key: key) else { throw UpdateError.badSignature }
        let manifest: UpdateManifest
        do { manifest = try JSONDecoder().decode(UpdateManifest.self, from: manifestData) }
        catch { throw UpdateError.badResponse }
        guard manifest.schema == UpdateManifest.supportedSchema else { throw UpdateError.unsupportedSchema }
        guard let offered = AppVersion(manifest.version),
              let archive = URL(string: manifest.url),
              UpdateHostPolicy.isAllowed(archive, allowLoopback: config.allowLoopback),
              manifest.size > 0, manifest.size <= UpdateManifest.maxArchiveBytes,
              manifest.sha256.count == 64, manifest.sha256.allSatisfy(\.isHexDigit)
        else { throw UpdateError.badResponse }
        guard offered > current || (offered == current && manifest.build > config.currentBuild && config.currentBuild > 0)
        else { return .upToDate }
        if let minimum = AppVersion(manifest.minimumSystem) {
            let running = AppVersion("\(system.majorVersion).\(system.minorVersion).\(system.patchVersion)")!
            if running < minimum { throw UpdateError.requiresSystem(manifest.minimumSystem) }
        }
        return .available(manifest)
    }
}

/// One line of «История обновлений».
public struct UpdateRecord: Codable, Equatable, Sendable {
    public var from: String
    public var to: String
    public var date: Date
    public var notes: String?
}
