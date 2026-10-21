import Foundation
import Security

// Puts a verified update in place of the running app and relaunches it.
// Nothing here downloads; it only works with a local archive whose SHA-256 already matched
// the signed manifest.

public protocol BundleTrust: Sendable {
    /// Throws unless `candidate` is DiskPulse, signed by the same Developer ID team as the running app.
    func check(candidate: URL, bundleIdentifier: String) throws
}

public struct CodeSignatureTrust: BundleTrust {
    public let teamIdentifier: String

    public init(teamIdentifier: String) { self.teamIdentifier = teamIdentifier }

    /// Team of the running app; nil for ad-hoc / source builds, which therefore never self-update.
    public static func currentTeamIdentifier() -> String? {
        var code: SecCode?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let code else { return nil }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(code, [], &staticCode) == errSecSuccess, let staticCode else { return nil }
        var info: CFDictionary?
        guard SecCodeCopySigningInformation(staticCode, SecCSFlags(rawValue: kSecCSSigningInformation), &info) == errSecSuccess,
              let dict = info as? [String: Any],
              let team = dict[kSecCodeInfoTeamIdentifier as String] as? String,
              let bundleID = Bundle.main.bundleIdentifier else { return nil }
        // Only a Developer ID build is a release. A source build signed with a development
        // certificate (so macOS keeps folder permissions) must stay a source build.
        var release: SecRequirement?
        guard SecRequirementCreateWithString(Self.requirement(bundleIdentifier: bundleID, team: team) as CFString,
                                             [], &release) == errSecSuccess, let release,
              SecStaticCodeCheckValidity(staticCode, [], release) == errSecSuccess else { return nil }
        return team
    }

    public static func requirement(bundleIdentifier: String, team: String) -> String {
        // Apple-anchored Developer ID Application certificate (OID 1.2.840.113635.100.6.1.13) of our team.
        "anchor apple generic and identifier \"\(bundleIdentifier)\" " +
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] and certificate leaf[subject.OU] = \"\(team)\""
    }

    public func check(candidate: URL, bundleIdentifier: String) throws {
        guard teamIdentifier.count == 10, teamIdentifier.allSatisfy({ $0.isASCII && ($0.isUppercase || $0.isNumber) })
        else { throw UpdateError.untrustedBundle }
        var staticCode: SecStaticCode?
        guard SecStaticCodeCreateWithPath(candidate as CFURL, [], &staticCode) == errSecSuccess, let staticCode
        else { throw UpdateError.untrustedBundle }
        var requirement: SecRequirement?
        let text = Self.requirement(bundleIdentifier: bundleIdentifier, team: teamIdentifier)
        guard SecRequirementCreateWithString(text as CFString, [], &requirement) == errSecSuccess, let requirement
        else { throw UpdateError.untrustedBundle }
        let flags = SecCSFlags(rawValue: kSecCSCheckAllArchitectures | kSecCSStrictValidate | kSecCSCheckNestedCode)
        guard SecStaticCodeCheckValidityWithErrors(staticCode, flags, requirement, nil) == errSecSuccess
        else { throw UpdateError.untrustedBundle }
    }
}

public struct UpdateInstaller: Sendable {
    public static let appName = "DiskPulse.app"

    public init() {}

    /// Why the running copy cannot be replaced in place, or nil if it can.
    public func blocker(for bundle: URL) -> UpdateError? {
        let path = bundle.resolvingSymlinksInPath().path
        if path.contains("/AppTranslocation/") || path.hasPrefix("/Volumes/") { return .notInApplications }
        guard bundle.pathExtension == "app" else { return .notInApplications }
        let parent = bundle.deletingLastPathComponent().path
        guard FileManager.default.isWritableFile(atPath: parent),
              FileManager.default.isWritableFile(atPath: bundle.path) else { return .notWritable }
        return nil
    }

    /// A private directory on the same volume as `bundle`, so the final swap is one atomic rename.
    public func stagingDirectory(near bundle: URL) throws -> URL {
        do {
            return try FileManager.default.url(for: .itemReplacementDirectory, in: .userDomainMask,
                                               appropriateFor: bundle, create: true)
        } catch { throw UpdateError.notWritable }
    }

    /// Unpacks the archive with ditto and returns the single DiskPulse.app inside it.
    public func extract(archive: URL, into directory: URL) throws -> URL {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        process.arguments = ["-x", "-k", archive.path, directory.path]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { throw UpdateError.damaged }
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw UpdateError.damaged }
        let entries = (try? FileManager.default.contentsOfDirectory(atPath: directory.path))?
            .filter { !$0.hasPrefix(".") && $0 != "__MACOSX" } ?? []
        let app = directory.appendingPathComponent(Self.appName)
        var isDirectory: ObjCBool = false
        guard entries == [Self.appName],
              let attributes = try? FileManager.default.attributesOfItem(atPath: app.path),
              attributes[.type] as? FileAttributeType == .typeDirectory,
              FileManager.default.fileExists(atPath: app.path, isDirectory: &isDirectory), isDirectory.boolValue
        else { throw UpdateError.damaged }
        return app
    }

    /// The new bundle must declare exactly the version the signed manifest promised.
    public func checkInfo(of candidate: URL, manifest: UpdateManifest, bundleIdentifier: String) throws {
        guard let info = NSDictionary(contentsOf: candidate.appendingPathComponent("Contents/Info.plist")) as? [String: Any],
              info["CFBundleIdentifier"] as? String == bundleIdentifier,
              info["CFBundleShortVersionString"] as? String == manifest.version,
              Int(info["CFBundleVersion"] as? String ?? "") == manifest.build
        else { throw UpdateError.untrustedBundle }
    }

    /// Atomically exchanges the two bundles: afterwards `candidate` holds the old version.
    public func swap(current: URL, candidate: URL) throws {
        let result = current.path.withCString { currentPath in
            candidate.path.withCString { candidatePath in
                renamex_np(candidatePath, currentPath, UInt32(RENAME_SWAP))
            }
        }
        guard result == 0 else { throw UpdateError.notWritable }
    }

    /// Removes only the files this installer created inside the staging directory.
    public func discard(_ staging: URL) {
        let fm = FileManager.default
        try? fm.removeItem(at: staging.appendingPathComponent("unpacked/\(Self.appName)"))
        try? fm.removeItem(at: staging.appendingPathComponent("update.zip"))
        _ = rmdir(staging.appendingPathComponent("unpacked").path)   // only if empty
        _ = rmdir(staging.path)
    }

    /// Waits for this process to exit, opens the new version, then removes the old copy
    /// (after the swap it sits at staging/unpacked/DiskPulse.app).
    public func relaunch(_ bundle: URL, staging: URL, after pid: Int32, environment: [String: String] = [:]) throws {
        let script = """
        pid="$1"; app="$2"; staging="$3"; shift 3
        while /bin/kill -0 "$pid" 2>/dev/null; do /bin/sleep 0.2; done
        /usr/bin/open "$@" "$app"
        /bin/rm -rf "$staging/unpacked/DiskPulse.app" "$staging/update.zip"
        /bin/rmdir "$staging/unpacked" "$staging" 2>/dev/null
        exit 0
        """
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = ["-c", script, "diskpulse-relaunch", String(pid), bundle.path, staging.path]
            + environment.sorted { $0.key < $1.key }.flatMap { ["--env", "\($0.key)=\($0.value)"] }
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
    }
}
