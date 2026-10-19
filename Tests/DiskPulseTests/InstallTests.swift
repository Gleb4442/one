import Foundation
import Testing
@testable import DiskPulse

// After a download: where the app runs from, moving it into Applications, first-launch flags.

private func scratch() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("diskpulse-install-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func testDefaults() -> UserDefaults {
    UserDefaults(suiteName: FileManager.default.temporaryDirectory
        .appendingPathComponent("diskpulse-tests-\(UUID().uuidString)").path)!
}

private func app(in folder: URL, marker: String) throws -> URL {
    let bundle = folder.appendingPathComponent("DiskPulse.app")
    try FileManager.default.createDirectory(at: bundle.appendingPathComponent("Contents"), withIntermediateDirectories: true)
    try Data(marker.utf8).write(to: bundle.appendingPathComponent("Contents/marker"))
    return bundle
}

private func marker(_ bundle: URL) -> String? {
    (try? Data(contentsOf: bundle.appendingPathComponent("Contents/marker"))).map { String(decoding: $0, as: UTF8.self) }
}

@Test func temporaryLocationsAreRecognised() {
    let home = "/Users/me"
    for path in ["/Volumes/DiskPulse/DiskPulse.app", "/Users/me/Downloads/DiskPulse.app",
                 "/Users/me/Desktop/DiskPulse.app", "/Users/me/Documents/x/DiskPulse.app",
                 "/private/var/folders/ab/T/AppTranslocation/1234/d/DiskPulse.app"] {
        #expect(AppLocation.isTemporary(URL(fileURLWithPath: path), home: home), "\(path)")
    }
    for path in ["/Applications/DiskPulse.app", "/Users/me/Applications/DiskPulse.app", "/Users/me/Developer/x/DiskPulse.app"] {
        #expect(!AppLocation.isTemporary(URL(fileURLWithPath: path), home: home), "\(path)")
    }
    #expect(AppLocation.isInApplications(URL(fileURLWithPath: "/Applications/DiskPulse.app"), home: home))
    #expect(AppLocation.isInApplications(URL(fileURLWithPath: "/Users/me/Applications/DiskPulse.app"), home: home))
    #expect(!AppLocation.isInApplications(URL(fileURLWithPath: "/Applications/Tools/DiskPulse.app"), home: home))
    #expect(AppLocation.diskImageVolume(of: URL(fileURLWithPath: "/Volumes/DiskPulse 1/DiskPulse.app"))?.path == "/Volumes/DiskPulse 1")
    #expect(AppLocation.diskImageVolume(of: URL(fileURLWithPath: "/Users/me/Downloads/DiskPulse.app")) == nil)
    // Not translocated: the URL comes back unchanged.
    #expect(AppLocation.originalURL(of: URL(fileURLWithPath: "/Applications/DiskPulse.app")).path == "/Applications/DiskPulse.app")
}

@Test func moveIsOfferedOncePerLocation() {
    let defaults = testDefaults()
    let home = "/Users/me"
    let image = URL(fileURLWithPath: "/Volumes/DiskPulse/DiskPulse.app")
    let translocated = URL(fileURLWithPath: "/private/var/folders/ab/T/AppTranslocation/1/d/DiskPulse.app")
    #expect(FirstRun.shouldOfferMove(bundle: image, original: image, defaults: defaults, home: home))
    #expect(FirstRun.shouldOfferMove(bundle: translocated, original: image, defaults: defaults, home: home))
    defaults.set(image.path, forKey: FirstRun.moveDeclinedKey)
    #expect(!FirstRun.shouldOfferMove(bundle: image, original: image, defaults: defaults, home: home))
    let downloads = URL(fileURLWithPath: "/Users/me/Downloads/DiskPulse.app")
    #expect(FirstRun.shouldOfferMove(bundle: downloads, original: downloads, defaults: defaults, home: home))
    let installed = URL(fileURLWithPath: "/Applications/DiskPulse.app")
    #expect(!FirstRun.shouldOfferMove(bundle: installed, original: installed, defaults: defaults, home: home))
}

@Test func welcomeShowsUntilCompleted() {
    let defaults = testDefaults()
    #expect(FirstRun.shouldShowWelcome(defaults))
    FirstRun.completeWelcome(defaults)
    #expect(!FirstRun.shouldShowWelcome(defaults))
}

private final class Discarded: @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String] = []
    func add(_ value: String) { lock.lock(); values.append(value); lock.unlock() }
    var items: [String] { lock.lock(); defer { lock.unlock() }; return values }
}

@Test func moverCopiesFromDiskImageAndMovesFromDownloads() throws {
    let root = try scratch()
    defer { try? FileManager.default.removeItem(at: root) }
    let applications = root.appendingPathComponent("Applications")
    try FileManager.default.createDirectory(at: applications, withIntermediateDirectories: true)
    let discarded = Discarded()
    let mover = AppMover(applications: applications, fallback: root.appendingPathComponent("home/Applications"),
                         discardExisting: { url in
                             discarded.add(marker(url) ?? "?")
                             try FileManager.default.removeItem(at: url)
                         })

    let image = try app(in: root.appendingPathComponent("Volumes/DiskPulse"), marker: "from-image")
    let copied = try mover.install(from: image, move: false)
    #expect(copied.path == applications.appendingPathComponent("DiskPulse.app").path)
    #expect(marker(copied) == "from-image")
    #expect(FileManager.default.fileExists(atPath: image.path))          // the disk image stays intact

    let download = try app(in: root.appendingPathComponent("Downloads"), marker: "from-downloads")
    let moved = try mover.install(from: download, move: true)
    #expect(marker(moved) == "from-downloads")
    #expect(!FileManager.default.fileExists(atPath: download.path))      // no second copy left in Downloads
    #expect(discarded.items == ["from-image"])                                 // the older copy was handed to discardExisting
}

@Test func moverFallsBackToHomeApplications() throws {
    let root = try scratch()
    defer { try? FileManager.default.removeItem(at: root) }
    let mover = AppMover(applications: URL(fileURLWithPath: "/System"), fallback: root.appendingPathComponent("Applications"),
                         discardExisting: { try FileManager.default.removeItem(at: $0) })
    #expect(mover.destinationFolder() == root.appendingPathComponent("Applications"))
    let source = try app(in: root.appendingPathComponent("Downloads"), marker: "x")
    let installed = try mover.install(from: source, move: true)
    #expect(installed.path == root.appendingPathComponent("Applications/DiskPulse.app").path)
}

@Test func pythonCheckNeverRunsTheStub() throws {
    let root = try scratch()
    defer { try? FileManager.default.removeItem(at: root) }
    #expect(!SystemReadiness.pythonAvailable(developerDirectory: nil))
    #expect(!SystemReadiness.pythonAvailable(developerDirectory: root.path))
    let bin = root.appendingPathComponent("usr/bin")
    try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
    FileManager.default.createFile(atPath: bin.appendingPathComponent("python3").path, contents: Data("#!/bin/sh\n".utf8),
                                   attributes: [.posixPermissions: 0o755])
    #expect(SystemReadiness.pythonAvailable(developerDirectory: root.path))
}
