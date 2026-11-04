import Foundation
import AppKit

/// Everything the update UI shows comes from here: phase, offered version, history, consent.
@MainActor
public final class UpdateController: ObservableObject {
    public enum Phase: Equatable {
        case idle
        case checking
        case upToDate
        case available
        case downloading(Double)
        case verifying
        case installing
        case failed(UpdateError)
    }

    /// What the compact banner in the panel / management window should say, if anything.
    public enum Banner: Equatable {
        case consent
        case available(UpdateManifest)
        case working
        case failed(UpdateError)
        case updated(UpdateRecord)
    }

    enum Key {
        static let autoCheck = "updates.autoCheck"
        static let lastChecked = "updates.lastChecked"
        static let skipped = "updates.skippedVersion"
        static let notified = "updates.notifiedVersion"
        static let history = "updates.history"
        static let lastLaunched = "updates.lastLaunchedVersion"
        static let pendingNotes = "updates.pendingNotes"
        static let updatedBanner = "updates.updatedBannerVersion"
        static let consentDeferred = "updates.consentDeferredAt"
    }

    public static let checkInterval: TimeInterval = 24 * 3600
    static let consentRetry: TimeInterval = 14 * 24 * 3600

    public static let shared = UpdateController()

    @Published public private(set) var phase: Phase = .idle
    @Published public private(set) var manifest: UpdateManifest?
    @Published public private(set) var lastChecked: Date?
    @Published public private(set) var autoCheck: Bool?
    @Published public private(set) var skippedVersion: String?
    @Published public private(set) var history: [UpdateRecord] = []

    internal func setPhaseForTesting(_ phase: Phase) {
        self.phase = phase
    }
    @Published public private(set) var justUpdated: UpdateRecord?
    @Published public private(set) var bannerSnoozed = false
    @Published private var consentDeferredAt: Date?

    public let config: UpdateConfig
    private let defaults: UserDefaults
    private let fetcher: UpdateFetching
    private let installer: UpdateInstaller
    private let trust: BundleTrust?
    private let bundleURL: URL
    private let now: () -> Date
    private var work: Task<Void, Never>?
    private var scheduler: Task<Void, Never>?

    /// Wired by AppDelegate: a running cleanup postpones installation.
    public var isBusyElsewhere: () -> Bool = { false }
    public var notify: (_ title: String, _ body: String) -> Void = { _, _ in }
    public var terminate: () -> Void = { NSApp.terminate(nil) }
    /// Starts the helper that reopens the app once this process exits (replaced in tests).
    public var relaunch: (_ bundle: URL, _ staging: URL) throws -> Void

    public init(config: UpdateConfig, defaults: UserDefaults, fetcher: UpdateFetching,
                installer: UpdateInstaller = UpdateInstaller(), trust: BundleTrust?,
                bundleURL: URL, now: @escaping () -> Date = Date.init) {
        self.config = config
        self.defaults = defaults
        self.fetcher = fetcher
        self.installer = installer
        self.trust = trust
        self.bundleURL = bundleURL
        self.now = now
        relaunch = { bundle, staging in try installer.relaunch(bundle, staging: staging, after: getpid()) }
        autoCheck = defaults.object(forKey: Key.autoCheck) as? Bool
        lastChecked = defaults.object(forKey: Key.lastChecked) as? Date
        skippedVersion = defaults.string(forKey: Key.skipped)
        consentDeferredAt = defaults.object(forKey: Key.consentDeferred) as? Date
        if let data = defaults.data(forKey: Key.history),
           let saved = try? JSONDecoder().decode([UpdateRecord].self, from: data) { history = saved }
    }

    private convenience init() {
        let config = UpdateConfig.fromBundle()
        let team = CodeSignatureTrust.currentTeamIdentifier()
        self.init(config: config, defaults: .standard,
                  fetcher: UpdateTransport(allowLoopback: config.allowLoopback,
                                           version: config.currentVersion?.description ?? "0"),
                  trust: team.map(CodeSignatureTrust.init(teamIdentifier:)),
                  bundleURL: Bundle.main.bundleURL)
    }

    // MARK: - State for the UI

    public var currentVersionText: String {
        let version = config.currentVersion?.description ?? "?"
        return config.currentBuild > 0 ? "\(version) (\(config.currentBuild))" : version
    }

    /// Why «Обновить» would not install in place; the UI offers the release page instead.
    public var installBlocker: UpdateError? {
        if !config.isConfigured { return .notConfigured }
        if trust == nil { return .sourceBuild }
        return installer.blocker(for: bundleURL)
    }

    public var isWorking: Bool {
        switch phase {
        case .checking, .downloading, .verifying, .installing: return true
        default: return false
        }
    }

    public var banner: Banner? {
        switch phase {
        case .downloading, .verifying, .installing: return .working
        case .failed(let error) where manifest != nil && !bannerSnoozed: return .failed(error)
        default: break
        }
        if let manifest, !bannerSnoozed, manifest.version != skippedVersion || manifest.critical {
            return .available(manifest)
        }
        if let justUpdated { return .updated(justUpdated) }
        if autoCheck == nil, config.isConfigured,
           consentDeferredAt.map({ now().timeIntervalSince($0) > Self.consentRetry }) ?? true {
            return .consent
        }
        return nil
    }

    public var releasePage: URL {
        manifest.flatMap { URL(string: $0.page) }.flatMap { UpdateHostPolicy.isAllowed($0) ? $0 : nil }
            ?? config.releasesPage
    }

    // MARK: - Lifecycle

    /// Call once per launch, before `start()`: records «История обновлений» after an update.
    public func recordLaunch() {
        guard let current = config.currentVersion else { return }
        let currentText = current.description
        if let lastText = defaults.string(forKey: Key.lastLaunched), let last = AppVersion(lastText), current > last {
            var notes: String?
            if let pending = defaults.dictionary(forKey: Key.pendingNotes) as? [String: String],
               pending["version"] == currentText { notes = pending["notes"] }
            let record = UpdateRecord(from: last.description, to: currentText, date: now(), notes: notes)
            history = Array((history + [record]).suffix(20))
            saveHistory()
            defaults.set(currentText, forKey: Key.updatedBanner)
        }
        defaults.set(currentText, forKey: Key.lastLaunched)
        defaults.removeObject(forKey: Key.pendingNotes)
        if defaults.string(forKey: Key.updatedBanner) == currentText, let last = history.last, last.to == currentText {
            justUpdated = last
        }
    }

    /// Background schedule: first look shortly after launch, then hourly «is a daily check due?».
    public func start() {
        scheduler?.cancel()
        scheduler = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 20_000_000_000)
            while !Task.isCancelled {
                self?.checkIfDue()
                try? await Task.sleep(nanoseconds: 3_600_000_000_000)
            }
        }
    }

    public func checkIfDue() {
        guard autoCheck == true, !isWorking else { return }
        if let lastChecked, now().timeIntervalSince(lastChecked) < Self.checkInterval { return }
        checkNow(userInitiated: false)
    }

    // MARK: - Actions

    public func setAutoCheck(_ enabled: Bool) {
        autoCheck = enabled
        defaults.set(enabled, forKey: Key.autoCheck)
        if enabled { checkIfDue() }
    }

    /// «Не сейчас» on the consent card: ask again in two weeks, keep checks off meanwhile.
    public func deferConsent() {
        consentDeferredAt = now()
        defaults.set(consentDeferredAt, forKey: Key.consentDeferred)
    }

    public func checkNow(userInitiated: Bool) {
        guard work == nil else { return }
        guard config.isConfigured, let feed = config.feedURL, let signatureURL = config.signatureURL else {
            if userInitiated { phase = .failed(.notConfigured) }
            return
        }
        if userInitiated { bannerSnoozed = false }
        phase = .checking
        let fetcher = self.fetcher, config = self.config
        work = Task { [weak self] in
            do {
                async let manifestData = fetcher.fetch(feed, limit: UpdateManifest.maxManifestBytes)
                async let signature = fetcher.fetch(signatureURL, limit: UpdateManifest.maxSignatureBytes)
                let decision = try UpdatePolicy.evaluate(manifestData: try await manifestData,
                                                         signature: try await signature, config: config)
                self?.finishCheck(decision, userInitiated: userInitiated)
            } catch {
                self?.failCheck(error as? UpdateError ?? .network, userInitiated: userInitiated)
            }
            self?.work = nil
        }
    }

    private func finishCheck(_ decision: UpdateDecision, userInitiated: Bool) {
        lastChecked = now()
        defaults.set(lastChecked, forKey: Key.lastChecked)
        switch decision {
        case .upToDate:
            manifest = nil
            phase = .upToDate
        case .available(let offered):
            manifest = offered
            phase = .available
            let wanted = offered.version != skippedVersion || offered.critical
            if !userInitiated, wanted, defaults.string(forKey: Key.notified) != offered.version {
                defaults.set(offered.version, forKey: Key.notified)
                notify(L("Новая версия DiskPulse"),
                       L("\(offered.version) готова к установке. Нажмите, чтобы посмотреть, что нового."))
            }
        }
    }

    private func failCheck(_ error: UpdateError, userInitiated: Bool) {
        // Background failures (offline, GitHub hiccup) stay silent; the next daily check retries.
        if userInitiated || error == .badSignature {
            phase = .failed(error)
        } else {
            phase = manifest == nil ? .idle : .available
        }
    }

    public func remindLater() { bannerSnoozed = true }

    public func skipOfferedVersion() {
        guard let manifest else { return }
        skippedVersion = manifest.version
        defaults.set(manifest.version, forKey: Key.skipped)
        bannerSnoozed = true
    }

    public func dismissUpdatedBanner() {
        justUpdated = nil
        defaults.removeObject(forKey: Key.updatedBanner)
    }

    public func cancel() {
        work?.cancel()
    }

    public func openReleasePage() {
        NSWorkspace.shared.open(releasePage)
    }

    /// Download → size + SHA-256 from the signed manifest → unpack → Info.plist → Developer ID of our team
    /// → atomic swap → relaunch. Any failure leaves the installed app untouched.
    public func install() {
        guard let manifest, work == nil else { return }
        if let blocker = installBlocker { phase = .failed(blocker); return }
        guard let trust, let archiveURL = URL(string: manifest.url) else { phase = .failed(.notConfigured); return }
        if isBusyElsewhere() { phase = .failed(.cleaningInProgress); return }
        phase = .downloading(0)
        bannerSnoozed = false
        let installer = self.installer, fetcher = self.fetcher, bundleURL = self.bundleURL
        let identifier = config.bundleIdentifier
        let sink: @Sendable (Double) -> Void = { [weak self] value in
            guard let self else { return }
            Task { @MainActor in self.showProgress(value) }
        }
        work = Task { [weak self] in
            var staging: URL?
            do {
                let directory = try installer.stagingDirectory(near: bundleURL)
                staging = directory
                let archive = directory.appendingPathComponent("update.zip")
                try await fetcher.download(archiveURL, expectedSize: manifest.size, to: archive, progress: sink)
                try Task.checkCancellation()
                self?.phase = .verifying
                let candidate = try await Task.detached(priority: .userInitiated) {
                    let size = (try? FileManager.default.attributesOfItem(atPath: archive.path)[.size] as? NSNumber)??.int64Value
                    guard size == manifest.size,
                          try UpdateSignature.sha256(fileAt: archive) == manifest.sha256.lowercased()
                    else { throw UpdateError.damaged }
                    let unpacked = directory.appendingPathComponent("unpacked")
                    try FileManager.default.createDirectory(at: unpacked, withIntermediateDirectories: false)
                    let app = try installer.extract(archive: archive, into: unpacked)
                    try installer.checkInfo(of: app, manifest: manifest, bundleIdentifier: identifier)
                    try trust.check(candidate: app, bundleIdentifier: identifier)
                    return app
                }.value
                try Task.checkCancellation()
                guard let self else { return }
                if self.isBusyElsewhere() { throw UpdateError.cleaningInProgress }
                self.phase = .installing
                self.defaults.set(["version": manifest.version, "notes": manifest.notes(for: .current)],
                                  forKey: Key.pendingNotes)
                try installer.swap(current: bundleURL, candidate: candidate)
                try self.relaunch(bundleURL, directory)
                self.terminate()
            } catch {
                if let staging { installer.discard(staging) }
                if error is CancellationError || Task.isCancelled {
                    self?.phase = .available
                } else {
                    self?.phase = .failed(error as? UpdateError ?? .network)
                }
            }
            self?.work = nil
        }
    }

    private func showProgress(_ value: Double) {
        if case .downloading = phase { phase = .downloading(value) }
    }

    /// Waits for the current check or installation (used by the end-to-end self-test).
    public func waitForWork() async {
        await work?.value
    }

    private func saveHistory() {
        if let data = try? JSONEncoder().encode(history) { defaults.set(data, forKey: Key.history) }
    }
}
