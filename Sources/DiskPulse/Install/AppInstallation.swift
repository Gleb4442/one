import Foundation
import AppKit
import ServiceManagement

// What happens right after a download: DiskPulse opened straight from the disk image or Downloads
// offers to move itself into Applications, then the welcome window takes over (WelcomeView.swift).

public enum AppLocation {
    /// Gatekeeper runs quarantined apps opened from Downloads or a disk image from a random read-only path
    /// ("App Translocation"). The original location is recovered with the Security framework's own call.
    public static func originalURL(of bundle: URL) -> URL {
        typealias IsTranslocated = @convention(c) (CFURL, UnsafeMutablePointer<Bool>, UnsafeMutablePointer<Unmanaged<CFError>?>?) -> Bool
        typealias OriginalPath = @convention(c) (CFURL, UnsafeMutablePointer<Unmanaged<CFError>?>?) -> Unmanaged<CFURL>?
        guard bundle.path.contains("/AppTranslocation/"),
              let handle = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY) else { return bundle }
        defer { dlclose(handle) }
        guard let isSymbol = dlsym(handle, "SecTranslocateIsTranslocatedURL"),
              let originalSymbol = dlsym(handle, "SecTranslocateCreateOriginalPathForURL") else { return bundle }
        var translocated = false
        guard unsafeBitCast(isSymbol, to: IsTranslocated.self)(bundle as CFURL, &translocated, nil), translocated,
              let original = unsafeBitCast(originalSymbol, to: OriginalPath.self)(bundle as CFURL, nil)
        else { return bundle }
        return original.takeRetainedValue() as URL
    }

    /// Places an app should not stay in: the disk image, Downloads, Desktop, Documents, a translocated copy.
    public static func isTemporary(_ bundle: URL, home: String = NSHomeDirectory()) -> Bool {
        let path = bundle.standardizedFileURL.path
        if path.hasPrefix("/Volumes/") || path.contains("/AppTranslocation/") { return true }
        return ["Downloads", "Desktop", "Documents"].contains { path.hasPrefix(home + "/" + $0 + "/") }
    }

    public static func isInApplications(_ bundle: URL, home: String = NSHomeDirectory()) -> Bool {
        let parent = bundle.standardizedFileURL.deletingLastPathComponent().path
        return parent == "/Applications" || parent == home + "/Applications"
    }

    /// The volume to eject after moving, if the app came from a mounted disk image.
    public static func diskImageVolume(of original: URL) -> URL? {
        let parts = original.standardizedFileURL.pathComponents   // ["/", "Volumes", "DiskPulse", "DiskPulse.app"]
        guard parts.count >= 3, parts[1] == "Volumes" else { return nil }
        return URL(fileURLWithPath: "/Volumes/" + parts[2])
    }
}

public struct AppMover: Sendable {
    public let applications: URL
    public let fallback: URL
    /// What happens to an older DiskPulse already in Applications (the Trash; tests delete instead).
    public let discardExisting: @Sendable (URL) throws -> Void

    public init(applications: URL = URL(fileURLWithPath: "/Applications"),
                fallback: URL = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Applications"),
                discardExisting: @escaping @Sendable (URL) throws -> Void = {
                    try FileManager.default.trashItem(at: $0, resultingItemURL: nil) }) {
        self.applications = applications
        self.fallback = fallback
        self.discardExisting = discardExisting
    }

    /// /Applications when writable, otherwise ~/Applications (no admin rights needed).
    public func destinationFolder() -> URL {
        FileManager.default.isWritableFile(atPath: applications.path) ? applications : fallback
    }

    /// Copies (from a disk image) or moves (from Downloads etc.) the app into Applications.
    /// An existing DiskPulse there goes to the Trash, never deleted outright.
    @discardableResult
    public func install(from source: URL, move: Bool) throws -> URL {
        let fm = FileManager.default
        let folder = destinationFolder()
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        let destination = folder.appendingPathComponent("DiskPulse.app")
        guard destination.standardizedFileURL != source.standardizedFileURL else { return destination }
        if fm.fileExists(atPath: destination.path) {
            try discardExisting(destination)
        }
        if move {
            try fm.moveItem(at: source, to: destination)
        } else {
            try fm.copyItem(at: source, to: destination)
        }
        return destination
    }

    /// The user already opened this exact, verified build: drop the download flag on the copy so
    /// Gatekeeper does not ask a second time. Only after the copy passed the Developer ID check.
    public func clearQuarantine(_ app: URL) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/xattr")
        process.arguments = ["-d", "-r", "com.apple.quarantine", app.path]
        process.standardError = FileHandle.nullDevice
        try? process.run()
        process.waitUntilExit()
    }

    /// Opens the installed copy once this process exits and ejects the disk image it came from.
    public func relaunch(_ app: URL, ejecting volume: URL?, after pid: Int32) throws {
        let script = """
        pid="$1"; app="$2"; volume="$3"
        while /bin/kill -0 "$pid" 2>/dev/null; do /bin/sleep 0.2; done
        /usr/bin/open "$app"
        if [ -n "$volume" ]; then /bin/sleep 1; /usr/bin/hdiutil detach "$volume" -quiet 2>/dev/null; fi
        exit 0
        """
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = ["-c", script, "diskpulse-move", String(pid), app.path, volume?.path ?? ""]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
    }
}

/// «Open at login» for the app itself (System Settings → General → Login Items shows «DiskPulse»).
@MainActor
public enum LoginItem {
    public static var isEnabled: Bool { SMAppService.mainApp.status == .enabled }
    public static var needsApproval: Bool { SMAppService.mainApp.status == .requiresApproval }

    public static func set(_ enabled: Bool) {
        do {
            if enabled { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch {
            if enabled { SMAppService.openSystemSettingsLoginItems() }
        }
    }
}

/// The cleanup engine runs on Apple's Python from the Command Line Tools (or Xcode).
public enum SystemReadiness {
    /// Never runs /usr/bin/python3 itself: without the tools that stub opens Apple's install dialog.
    public static func pythonAvailable(developerDirectory: String? = currentDeveloperDirectory()) -> Bool {
        guard let directory = developerDirectory, !directory.isEmpty else { return false }
        return FileManager.default.isExecutableFile(atPath: directory + "/usr/bin/python3")
    }

    public static func currentDeveloperDirectory() -> String? {
        if let dir = ProcessInfo.processInfo.environment["DEVELOPER_DIR"], !dir.isEmpty {
            return dir
        }
        if FileManager.default.isExecutableFile(atPath: "/Library/Developer/CommandLineTools/usr/bin/python3") {
            return "/Library/Developer/CommandLineTools"
        }
        if FileManager.default.isExecutableFile(atPath: "/Applications/Xcode.app/Contents/Developer/usr/bin/python3") {
            return "/Applications/Xcode.app/Contents/Developer"
        }
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
        process.arguments = ["-p"]
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { return nil }
        return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Opens Apple's own installer for the Command Line Tools (a system dialog; nothing is downloaded by DiskPulse).
    public static func installCommandLineTools() {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
        process.arguments = ["--install"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try? process.run()
    }
}

/// First-launch decisions, kept out of the views so they can be tested.
public enum FirstRun {
    public static let welcomeKey = "welcome.completedVersion"
    public static let currentWelcome = 1
    public static let moveDeclinedKey = "install.moveDeclinedPath"

    public static func shouldShowWelcome(_ defaults: UserDefaults = .standard) -> Bool {
        defaults.integer(forKey: welcomeKey) < currentWelcome
    }

    public static func completeWelcome(_ defaults: UserDefaults = .standard) {
        defaults.set(currentWelcome, forKey: welcomeKey)
    }

    /// Offer the move once per location; «Not now» is remembered for that path only.
    public static func shouldOfferMove(bundle: URL, original: URL, defaults: UserDefaults = .standard,
                                       home: String = NSHomeDirectory()) -> Bool {
        guard AppLocation.isTemporary(bundle, home: home) || AppLocation.isTemporary(original, home: home),
              !AppLocation.isInApplications(original, home: home) else { return false }
        return defaults.string(forKey: moveDeclinedKey) != original.standardizedFileURL.path
    }
}
