import Foundation
import CryptoKit
import Testing
@testable import DiskPulse

// Updates: signed manifest, trust policy, controller state, installer. No real network:
// a stub fetcher serves bytes from memory.

private let feed = URL(string: "https://github.com/Gleb4442/diskpulse/releases/latest/download/update.json")!

private struct StubFetcher: UpdateFetching {
    var responses: [URL: Data]
    var archive: Data = Data()
    var failing = false

    func fetch(_ url: URL, limit: Int) async throws -> Data {
        if failing { throw UpdateError.network }
        guard let data = responses[url] else { throw UpdateError.badResponse }
        return data
    }

    func download(_ url: URL, expectedSize: Int64, to destination: URL,
                  progress: @escaping @Sendable (Double) -> Void) async throws {
        progress(0.5)
        try archive.write(to: destination)
        progress(1)
    }
}

private struct AcceptAll: BundleTrust {
    func check(candidate: URL, bundleIdentifier: String) throws {}
}

private func manifest(version: String = "1.3.0", build: Int = 90, url: String? = nil, size: Int64 = 1234,
                      sha: String = String(repeating: "a", count: 64), minimum: String = "15.0",
                      schema: Int = 1, critical: Bool = false) -> UpdateManifest {
    UpdateManifest(schema: schema, version: version, build: build, published: "2026-10-19T10:00:00Z",
                   minimumSystem: minimum, critical: critical,
                   url: url ?? "https://github.com/Gleb4442/diskpulse/releases/download/v\(version)/DiskPulse-\(version).zip",
                   size: size, sha256: sha, notes: ["en": "### Added\n- Update banner", "ru": "### Добавлено\n- Баннер"],
                   page: "https://github.com/Gleb4442/diskpulse/releases/tag/v\(version)")
}

private func signed(_ value: UpdateManifest, key: Curve25519.Signing.PrivateKey) throws -> (Data, Data) {
    let data = try JSONEncoder().encode(value)
    let signature = try key.signature(for: data).base64EncodedString()
    return (data, Data(signature.utf8))
}

private func config(key: Curve25519.Signing.PrivateKey, version: String = "1.2.0", build: Int = 80) -> UpdateConfig {
    UpdateConfig(feedURL: feed, publicKeyBase64: key.publicKey.rawRepresentation.base64EncodedString(),
                 currentVersion: AppVersion(version), currentBuild: build, bundleIdentifier: "com.sverkaus.diskpulse")
}

private func temporaryDirectory() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("diskpulse-update-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

/// An absolute suite name keeps the plist in the temporary folder instead of ~/Library/Preferences.
private func freshDefaults() -> UserDefaults {
    let path = FileManager.default.temporaryDirectory.appendingPathComponent("diskpulse-tests-\(UUID().uuidString)").path
    return UserDefaults(suiteName: path)!
}

/// A fake DiskPulse.app with only an Info.plist, enough for Info checks and swapping.
private func fakeApp(at parent: URL, version: String, build: Int, identifier: String = "com.sverkaus.diskpulse") throws -> URL {
    let app = parent.appendingPathComponent("DiskPulse.app")
    try FileManager.default.createDirectory(at: app.appendingPathComponent("Contents/MacOS"), withIntermediateDirectories: true)
    let info: NSDictionary = ["CFBundleIdentifier": identifier, "CFBundleShortVersionString": version,
                              "CFBundleVersion": String(build)]
    info.write(to: app.appendingPathComponent("Contents/Info.plist"), atomically: true)
    return app
}

private func zip(_ app: URL, to archive: URL) throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
    process.arguments = ["-c", "-k", "--keepParent", app.path, archive.path]
    try process.run(); process.waitUntilExit()
    #expect(process.terminationStatus == 0)
}

// MARK: - Versions and policy

@Test func versionsCompareLikeSemver() {
    #expect(AppVersion("1.2.0")! < AppVersion("1.10.0")!)
    #expect(AppVersion("v1.2")! == AppVersion("1.2.0")!)
    #expect(AppVersion("1.2.0-beta.2")! < AppVersion("1.2.0")!)
    #expect(AppVersion("1.2.0-beta.2")! < AppVersion("1.2.0-beta.10")!)
    #expect(AppVersion("1.2.0-alpha")! < AppVersion("1.2.0-beta")!)
    #expect(AppVersion("1.2.0")!.description == "1.2.0")
    for bad in ["", "1..2", "x.1", "1.2.3.4.5", "-1.0", "1.0-", "1.0-be ta", "١.٢"] { #expect(AppVersion(bad) == nil) }
}

@Test func onlyGitHubOverHTTPSIsAllowed() {
    #expect(UpdateHostPolicy.isAllowed(feed))
    #expect(UpdateHostPolicy.isAllowed(URL(string: "https://release-assets.githubusercontent.com/x")!))
    #expect(!UpdateHostPolicy.isAllowed(URL(string: "http://github.com/x")!))
    #expect(!UpdateHostPolicy.isAllowed(URL(string: "https://github.com.evil.example/x")!))
    #expect(!UpdateHostPolicy.isAllowed(URL(string: "https://user:pw" + "@" + "github.com/x")!))
    #expect(!UpdateHostPolicy.isAllowed(URL(string: "http://127.0.0.1:8000/u.json")!))
    #expect(UpdateHostPolicy.isAllowed(URL(string: "http://127.0.0.1:8000/u.json")!, allowLoopback: true))
    #expect(!UpdateHostPolicy.isAllowed(URL(string: "file:///tmp/u.json")!, allowLoopback: true))
}

@Test func feedOverrideCannotPointAtAnArbitraryHost() {
    let bundle = Bundle(for: BundleMarker.self)
    let evil = UpdateConfig.fromBundle(bundle, environment: ["DISKPULSE_UPDATE_FEED": "https://evil.example/u.json"])
    #expect(evil.feedURL == nil)
    let local = UpdateConfig.fromBundle(bundle, environment: ["DISKPULSE_UPDATE_FEED": "http://127.0.0.1:9/u.json"])
    #expect(local.feedURL?.host == "127.0.0.1")
    #expect(local.allowLoopback)
}
private final class BundleMarker {}

@Test func signedManifestOffersNewerVersion() throws {
    let key = Curve25519.Signing.PrivateKey()
    let (data, signature) = try signed(manifest(), key: key)
    let decision = try UpdatePolicy.evaluate(manifestData: data, signature: signature, config: config(key: key))
    #expect(decision == .available(manifest()))
    #expect(try UpdatePolicy.evaluate(manifestData: data, signature: signature,
                                      config: config(key: key, version: "1.3.0", build: 90)) == .upToDate)
    #expect(try UpdatePolicy.evaluate(manifestData: data, signature: signature,
                                      config: config(key: key, version: "2.0.0")) == .upToDate)
    // Same version, newer build (a re-spin) is offered.
    #expect(try UpdatePolicy.evaluate(manifestData: data, signature: signature,
                                      config: config(key: key, version: "1.3.0", build: 89)) == .available(manifest()))
}

@Test func anythingUnsignedOrTamperedIsRefused() throws {
    let key = Curve25519.Signing.PrivateKey()
    let (data, signature) = try signed(manifest(), key: key)
    var tampered = data
    tampered[tampered.startIndex + 20] ^= 0x01
    #expect(throws: UpdateError.badSignature) {
        try UpdatePolicy.evaluate(manifestData: tampered, signature: signature, config: config(key: key))
    }
    #expect(throws: UpdateError.badSignature) {
        try UpdatePolicy.evaluate(manifestData: data, signature: signature,
                                  config: config(key: Curve25519.Signing.PrivateKey()))
    }
    #expect(throws: UpdateError.badSignature) {
        try UpdatePolicy.evaluate(manifestData: data, signature: Data("not base64".utf8), config: config(key: key))
    }
    var unconfigured = config(key: key); unconfigured.publicKeyBase64 = nil
    #expect(throws: UpdateError.notConfigured) {
        try UpdatePolicy.evaluate(manifestData: data, signature: signature, config: unconfigured)
    }
}

@Test func signedButUnsafeManifestsAreStillRefused() throws {
    let key = Curve25519.Signing.PrivateKey()
    let cases: [(UpdateManifest, UpdateError)] = [
        (manifest(url: "https://evil.example/DiskPulse.zip"), .badResponse),
        (manifest(url: "http://github.com/DiskPulse.zip"), .badResponse),
        (manifest(size: 0), .badResponse),
        (manifest(size: UpdateManifest.maxArchiveBytes + 1), .badResponse),
        (manifest(sha: "zz"), .badResponse),
        (manifest(schema: 2), .unsupportedSchema),
        (manifest(minimum: "99.0"), .requiresSystem("99.0")),
    ]
    for (value, expected) in cases {
        let (data, signature) = try signed(value, key: key)
        #expect(throws: expected) { try UpdatePolicy.evaluate(manifestData: data, signature: signature, config: config(key: key)) }
    }
}

@Test func notesFallBackToEnglish() {
    #expect(manifest().notes(for: .russian).contains("Баннер"))
    #expect(manifest().notes(for: .german).contains("Update banner"))
    #expect(UpdateText.headline("### Added\n\n- Update banner\n- More") == "Update banner")
}

@Test func updateErrorsAreTranslated() {
    let errors: [UpdateError] = [.notConfigured, .network, .badResponse, .badSignature, .unsupportedSchema, .damaged,
                                 .requiresSystem("15.0"), .notWritable, .notInApplications, .untrustedBundle,
                                 .sourceBuild, .cleaningInProgress]
    for error in errors {
        #expect(PulseCatalog.entries[error.message.key] != nil, "missing translation: \(error.message.key)")
    }
}

// MARK: - Controller

@MainActor
private func controller(key: Curve25519.Signing.PrivateKey, offered: UpdateManifest? = manifest(),
                        defaults: UserDefaults = freshDefaults(), failing: Bool = false,
                        clock: @escaping () -> Date = Date.init, bundle: URL = URL(fileURLWithPath: "/Applications/DiskPulse.app"),
                        archive: Data = Data(), trust: BundleTrust? = AcceptAll()) throws -> UpdateController {
    var responses: [URL: Data] = [:]
    if let offered {
        let (data, signature) = try signed(offered, key: key)
        responses[feed] = data
        responses[URL(string: feed.absoluteString + ".sig")!] = signature
    }
    return UpdateController(config: config(key: key), defaults: defaults,
                            fetcher: StubFetcher(responses: responses, archive: archive, failing: failing),
                            trust: trust, bundleURL: bundle, now: clock)
}

@MainActor @Test func checkShowsBannerAndSkipHidesIt() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let defaults = freshDefaults()
    let updates = try controller(key: key, defaults: defaults)
    #expect(updates.banner == .consent)
    updates.checkNow(userInitiated: true)
    await updates.waitForWork()
    #expect(updates.phase == .available)
    #expect(updates.banner == .available(manifest()))
    #expect(updates.lastChecked != nil)
    updates.skipOfferedVersion()
    #expect(defaults.string(forKey: "updates.skippedVersion") == "1.3.0")
    updates.checkNow(userInitiated: false)
    await updates.waitForWork()
    #expect(updates.banner == .consent)   // skipped version no longer advertised; consent not answered yet
    updates.deferConsent()
    #expect(updates.banner == nil)
}

@MainActor @Test func criticalUpdateIgnoresSkip() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let defaults = freshDefaults()
    defaults.set("1.3.0", forKey: "updates.skippedVersion")
    defaults.set(true, forKey: "updates.autoCheck")
    let updates = try controller(key: key, offered: manifest(critical: true), defaults: defaults)
    updates.checkNow(userInitiated: false)
    await updates.waitForWork()
    #expect(updates.banner == .available(manifest(critical: true)))
}

@MainActor @Test func automaticCheckRunsDailyAndNotifiesOncePerVersion() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let defaults = freshDefaults()
    var now = Date(timeIntervalSince1970: 1_800_000_000)
    let updates = try controller(key: key, defaults: defaults, clock: { now })
    var notified: [String] = []
    updates.notify = { _, body in notified.append(body) }

    updates.checkIfDue()                       // consent not given: nothing happens
    await updates.waitForWork()
    #expect(updates.lastChecked == nil)

    updates.setAutoCheck(true)                 // enabling runs the first check
    await updates.waitForWork()
    #expect(updates.lastChecked == now)
    #expect(notified.count == 1)

    now += 3600
    updates.checkIfDue()                       // not due yet
    await updates.waitForWork()
    #expect(updates.lastChecked == now - 3600)

    now += UpdateController.checkInterval
    updates.checkIfDue()
    await updates.waitForWork()
    #expect(updates.lastChecked == now)
    #expect(notified.count == 1)               // same version: no second notification
}

@MainActor @Test func backgroundFailuresStaySilentManualOnesAreShown() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let updates = try controller(key: key, failing: true)
    updates.checkNow(userInitiated: false)
    await updates.waitForWork()
    #expect(updates.phase == .idle)
    updates.checkNow(userInitiated: true)
    await updates.waitForWork()
    #expect(updates.phase == .failed(.network))
}

@MainActor @Test func launchAfterUpdateRecordsHistoryAndWhatsNew() throws {
    let key = Curve25519.Signing.PrivateKey()
    let defaults = freshDefaults()
    defaults.set("1.1.0", forKey: "updates.lastLaunchedVersion")
    defaults.set(["version": "1.2.0", "notes": "- Fresh"], forKey: "updates.pendingNotes")
    let updates = try controller(key: key, defaults: defaults)
    updates.recordLaunch()
    #expect(updates.history.map(\.to) == ["1.2.0"])
    #expect(updates.history.first?.from == "1.1.0")
    #expect(updates.justUpdated?.notes == "- Fresh")
    #expect(updates.banner == .updated(updates.history[0]))

    // Next launch of the same version still shows it until dismissed; history is not duplicated.
    let again = try controller(key: key, defaults: defaults)
    again.recordLaunch()
    #expect(again.history.count == 1)
    #expect(again.justUpdated != nil)
    again.dismissUpdatedBanner()
    let third = try controller(key: key, defaults: defaults)
    third.recordLaunch()
    #expect(third.justUpdated == nil)
}

@MainActor @Test func sourceBuildsAreSentToTheReleasePage() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let updates = try controller(key: key, trust: nil)
    #expect(updates.installBlocker == .sourceBuild)
    updates.checkNow(userInitiated: true)
    await updates.waitForWork()
    updates.install()
    #expect(updates.phase == .failed(.sourceBuild))
    #expect(updates.releasePage.absoluteString.hasSuffix("/releases/tag/v1.3.0"))
}

@MainActor @Test func installVerifiesSwapsAndRelaunches() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let installed = try fakeApp(at: root.appendingPathComponent("Applications"), version: "1.2.0", build: 80)
    let next = try fakeApp(at: root.appendingPathComponent("next"), version: "1.3.0", build: 90)
    let archive = root.appendingPathComponent("DiskPulse.zip")
    try zip(next, to: archive)
    let bytes = try Data(contentsOf: archive)
    let offer = manifest(size: Int64(bytes.count), sha: try UpdateSignature.sha256(fileAt: archive))

    let defaults = freshDefaults()
    let updates = try controller(key: key, offered: offer, defaults: defaults, bundle: installed, archive: bytes)
    var relaunched: URL?
    var terminated = false
    updates.relaunch = { bundle, staging in
        relaunched = bundle
        UpdateInstaller().discard(staging)
    }
    updates.terminate = { terminated = true }
    updates.checkNow(userInitiated: true)
    await updates.waitForWork()
    updates.install()
    await updates.waitForWork()

    #expect(terminated)
    #expect(relaunched == installed)
    let info = NSDictionary(contentsOf: installed.appendingPathComponent("Contents/Info.plist"))
    #expect(info?["CFBundleShortVersionString"] as? String == "1.3.0")
    #expect((defaults.dictionary(forKey: "updates.pendingNotes") as? [String: String])?["version"] == "1.3.0")
}

@MainActor @Test func damagedOrMismatchedArchiveLeavesAppUntouched() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let installed = try fakeApp(at: root.appendingPathComponent("Applications"), version: "1.2.0", build: 80)
    // The archive contains 1.2.5, the signed manifest promises 1.3.0.
    let wrong = try fakeApp(at: root.appendingPathComponent("wrong"), version: "1.2.5", build: 85)
    let archive = root.appendingPathComponent("DiskPulse.zip")
    try zip(wrong, to: archive)
    let bytes = try Data(contentsOf: archive)

    for (offer, expected) in [
        (manifest(size: Int64(bytes.count), sha: String(repeating: "0", count: 64)), UpdateError.damaged),
        (manifest(size: Int64(bytes.count), sha: try UpdateSignature.sha256(fileAt: archive)), UpdateError.untrustedBundle),
    ] {
        let updates = try controller(key: key, offered: offer, bundle: installed, archive: bytes)
        var terminated = false
        updates.terminate = { terminated = true }
        updates.relaunch = { _, _ in Issue.record("must not relaunch") }
        updates.checkNow(userInitiated: true)
        await updates.waitForWork()
        updates.install()
        await updates.waitForWork()
        #expect(updates.phase == .failed(expected))
        #expect(!terminated)
        let info = NSDictionary(contentsOf: installed.appendingPathComponent("Contents/Info.plist"))
        #expect(info?["CFBundleShortVersionString"] as? String == "1.2.0")
    }
}

@MainActor @Test func runningCleanupPostponesInstall() async throws {
    let key = Curve25519.Signing.PrivateKey()
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let installed = try fakeApp(at: root, version: "1.2.0", build: 80)
    let updates = try controller(key: key, bundle: installed)
    updates.isBusyElsewhere = { true }
    updates.checkNow(userInitiated: true)
    await updates.waitForWork()
    updates.install()
    #expect(updates.phase == .failed(.cleaningInProgress))
}

// MARK: - Installer and trust

@Test func extractAcceptsOnlyASingleDiskPulseApp() throws {
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let installer = UpdateInstaller()

    let good = try fakeApp(at: root.appendingPathComponent("good"), version: "1.3.0", build: 90)
    try zip(good, to: root.appendingPathComponent("good.zip"))
    try FileManager.default.createDirectory(at: root.appendingPathComponent("out1"), withIntermediateDirectories: false)
    let app = try installer.extract(archive: root.appendingPathComponent("good.zip"), into: root.appendingPathComponent("out1"))
    #expect(app.lastPathComponent == "DiskPulse.app")
    try installer.checkInfo(of: app, manifest: manifest(), bundleIdentifier: "com.sverkaus.diskpulse")
    #expect(throws: UpdateError.untrustedBundle) {
        try installer.checkInfo(of: app, manifest: manifest(), bundleIdentifier: "com.other.app")
    }

    let other = root.appendingPathComponent("other/Evil.app")
    try FileManager.default.createDirectory(at: other, withIntermediateDirectories: true)
    try zip(other, to: root.appendingPathComponent("other.zip"))
    try FileManager.default.createDirectory(at: root.appendingPathComponent("out2"), withIntermediateDirectories: false)
    #expect(throws: UpdateError.damaged) {
        try installer.extract(archive: root.appendingPathComponent("other.zip"), into: root.appendingPathComponent("out2"))
    }
    try Data("not a zip".utf8).write(to: root.appendingPathComponent("junk.zip"))
    try FileManager.default.createDirectory(at: root.appendingPathComponent("out3"), withIntermediateDirectories: false)
    #expect(throws: UpdateError.damaged) {
        try installer.extract(archive: root.appendingPathComponent("junk.zip"), into: root.appendingPathComponent("out3"))
    }
}

@Test func swapExchangesBundlesAtomically() throws {
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let current = try fakeApp(at: root.appendingPathComponent("a"), version: "1.2.0", build: 80)
    let candidate = try fakeApp(at: root.appendingPathComponent("b"), version: "1.3.0", build: 90)
    try UpdateInstaller().swap(current: current, candidate: candidate)
    #expect(NSDictionary(contentsOf: current.appendingPathComponent("Contents/Info.plist"))?["CFBundleVersion"] as? String == "90")
    #expect(NSDictionary(contentsOf: candidate.appendingPathComponent("Contents/Info.plist"))?["CFBundleVersion"] as? String == "80")
}

@Test func appsOnDiskImagesOrTranslocatedCannotUpdateInPlace() {
    let installer = UpdateInstaller()
    #expect(installer.blocker(for: URL(fileURLWithPath: "/Volumes/DiskPulse/DiskPulse.app")) == .notInApplications)
    #expect(installer.blocker(for: URL(fileURLWithPath: "/private/var/folders/x/AppTranslocation/y/d/DiskPulse.app")) == .notInApplications)
    #expect(installer.blocker(for: URL(fileURLWithPath: "/System/Applications/DiskPulse.app")) == .notWritable)
}

@Test func adHocSignedBundleIsNotTrusted() throws {
    let root = try temporaryDirectory()
    defer { try? FileManager.default.removeItem(at: root) }
    let app = try fakeApp(at: root, version: "1.3.0", build: 90)
    let binary = app.appendingPathComponent("Contents/MacOS/DiskPulse")
    try FileManager.default.copyItem(atPath: "/usr/bin/true", toPath: binary.path)
    let info = NSMutableDictionary(contentsOf: app.appendingPathComponent("Contents/Info.plist"))!
    info["CFBundleExecutable"] = "DiskPulse"
    info.write(to: app.appendingPathComponent("Contents/Info.plist"), atomically: true)
    let sign = Process()
    sign.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
    sign.arguments = ["--force", "-s", "-", app.path]
    sign.standardError = FileHandle.nullDevice
    try sign.run(); sign.waitUntilExit()
    #expect(sign.terminationStatus == 0)
    #expect(throws: UpdateError.untrustedBundle) {
        try CodeSignatureTrust(teamIdentifier: "ABCDE12345").check(candidate: app, bundleIdentifier: "com.sverkaus.diskpulse")
    }
    #expect(throws: UpdateError.untrustedBundle) {
        try CodeSignatureTrust(teamIdentifier: "bad\" or 1").check(candidate: app, bundleIdentifier: "com.sverkaus.diskpulse")
    }
}

@Test func legacyPanelSettingsAreCopiedOnce() {
    let defaults = freshDefaults()
    let legacy = freshDefaults()
    legacy.set(true, forKey: "showInDock")
    legacy.set("de", forKey: "interfaceLanguage")
    defaults.set("fr", forKey: "interfaceLanguage")   // a choice made in the new app wins
    LegacyDefaultsMigration.run(defaults: defaults, legacy: legacy, bundleIdentifier: "com.sverkaus.diskpulse")
    #expect(defaults.bool(forKey: "showInDock"))
    #expect(defaults.string(forKey: "interfaceLanguage") == "fr")
    legacy.set(false, forKey: "showInDock")
    defaults.removeObject(forKey: "showInDock")
    LegacyDefaultsMigration.run(defaults: defaults, legacy: legacy, bundleIdentifier: "com.sverkaus.diskpulse")
    #expect(defaults.object(forKey: "showInDock") == nil)   // ran once only
}

@Test func legacyBundleCachesAreReclaimedOnce() throws {
    let fm = FileManager.default
    let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    defer { try? fm.removeItem(at: root) }

    let legacyCache = root.appendingPathComponent("Caches/com.local.diskpulse", isDirectory: true)
    let legacyHttp = root.appendingPathComponent("HTTPStorages/com.local.diskpulse", isDirectory: true)
    let activeCache = root.appendingPathComponent("Caches/com.sverkaus.diskpulse", isDirectory: true)
    for dir in [legacyCache, legacyHttp, activeCache] {
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        try Data("x".utf8).write(to: dir.appendingPathComponent("payload"))
    }

    let defaults = freshDefaults()
    // Must never delete when still running under the legacy bundle ID.
    LegacyDefaultsMigration.cleanupLegacyCaches(defaults: defaults, libraryURL: root,
                                                bundleIdentifier: LegacyDefaultsMigration.legacyDomain, fileManager: fm)
    #expect(fm.fileExists(atPath: legacyCache.path))
    #expect(fm.fileExists(atPath: legacyHttp.path))

    // Migrated bundle cleans legacy Caches + HTTPStorages once without touching active caches.
    LegacyDefaultsMigration.run(defaults: defaults, legacy: nil, bundleIdentifier: "com.sverkaus.diskpulse",
                                libraryURL: root, fileManager: fm)
    #expect(!fm.fileExists(atPath: legacyCache.path))
    #expect(!fm.fileExists(atPath: legacyHttp.path))
    #expect(fm.fileExists(atPath: activeCache.path))

    // Marker prevents repeating filesystem work on subsequent launches.
    try fm.createDirectory(at: legacyCache, withIntermediateDirectories: true)
    LegacyDefaultsMigration.run(defaults: defaults, legacy: nil, bundleIdentifier: "com.sverkaus.diskpulse",
                                libraryURL: root, fileManager: fm)
    #expect(fm.fileExists(atPath: legacyCache.path))
}
