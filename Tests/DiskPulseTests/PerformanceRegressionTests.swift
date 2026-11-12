import Foundation
import Testing
@testable import DiskPulse

@Test func cancelledMeasurementDoesNotPolluteTheCache() throws {
    let scanner = DiskScanner()
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    try Data(repeating: 42, count: 4096).write(to: root.appendingPathComponent("file"))
    let stopped = scanner.measureFolder(at: root.path, isCancelled: { true })
    #expect(!stopped.complete)
    let complete = scanner.measureFolder(at: root.path)
    #expect(complete.complete && complete.logicalBytes == 4096)
}

@Test func invalidationDuringMeasurementCannotResurrectOldCache() throws {
    let scanner = DiskScanner()
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let file = root.appendingPathComponent("file")
    try Data(repeating: 42, count: 4096).write(to: file)
    var invalidated = false
    let old = scanner.measureFolder(at: root.path, isCancelled: {
        if !invalidated { invalidated = true; scanner.invalidateFolderMeasurements() }
        return false
    })
    #expect(old.logicalBytes == 4096)
    try Data(repeating: 42, count: 8192).write(to: file)
    #expect(scanner.measureFolder(at: root.path).logicalBytes == 8192)
}

@Test func stateCacheSeesReplacementsRenamesExpiryAndInvalidJSON() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let jobs = root.appendingPathComponent("jobs")
    let job = jobs.appendingPathComponent("job-one")
    try FileManager.default.createDirectory(at: job, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    func write(_ object: Any, _ url: URL) throws {
        try JSONSerialization.data(withJSONObject: object).write(to: url, options: .atomic)
    }
    let report: [String: Any] = ["updated_epoch": 1, "idle_hours": 24, "offered_bytes": 0,
        "sessions": [["id": "s", "kind": "claude_job", "agent": "Claude", "name": "saved",
                      "root": job.path, "size": 0, "parts": [], "blockers": [],
                      "checks": ["procs": "ok", "clean": "na", "pushed": "na"]]]]
    try write(report, root.appendingPathComponent("sessions.json"))
    try write(["name": "First title"], job.appendingPathComponent("state.json"))
    let decision: [String: Any] = ["id": "d", "sweep": "jobs_tmp", "path": job.path,
        "short": "tmp", "bytes": 1, "idle_s": 1, "title": "Confirm", "explain": "Cache", "safe": "Safe",
        "expires": Date().timeIntervalSince1970 + 0.2]
    try write(["pending": [decision]], root.appendingPathComponent("decisions.json"))
    var snapshot = EngineStateSnapshot()
    snapshot.read(directory: root.path, jobsRoot: jobs)
    #expect(snapshot.sessions?.sessions.first?.title == "First title")
    #expect(snapshot.decisions.first?.session_title == "First title")
    try write(["name": "Other title"], job.appendingPathComponent("state.json"))
    snapshot.read(directory: root.path, jobsRoot: jobs)
    #expect(snapshot.sessions?.sessions.first?.title == "Other title")
    #expect(snapshot.decisions.first?.session_title == "Other title")
    try write(["name": "Cached title"], job.appendingPathComponent("state.json"))
    snapshot.read(directory: root.path, jobsRoot: jobs, titleRefreshInterval: 60)
    #expect(snapshot.sessions?.sessions.first?.title == "Other title")
    var changedReport = report
    changedReport["updated_epoch"] = 2
    try write(changedReport, root.appendingPathComponent("sessions.json"))
    snapshot.read(directory: root.path, jobsRoot: jobs, titleRefreshInterval: 60)
    #expect(snapshot.sessions?.sessions.first?.title == "Cached title")
    // An interrupted writer must not discard the last readable session inventory.
    try Data("{".utf8).write(to: root.appendingPathComponent("sessions.json"))
    Thread.sleep(forTimeInterval: 0.25)
    snapshot.read(directory: root.path, jobsRoot: jobs)
    #expect(snapshot.sessions?.sessions.count == 1)
    #expect(snapshot.decisions.isEmpty)
    try FileManager.default.removeItem(at: job)
    snapshot.read(directory: root.path, jobsRoot: jobs)
    #expect(snapshot.sessions?.sessions.first?.title == nil)
}

@Test func cancellingPreviewStopsItsChildProcesses() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let ready = root.appendingPathComponent("ready")
    let script = root.appendingPathComponent("preview.py")
    try """
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    with open(sys.argv[1], 'w') as f: f.write(str(child.pid))
    time.sleep(30)
    """.write(to: script, atomically: true, encoding: .utf8)
    let cancellation = ReadOnlyProcessCancellation()
    let task = Task.detached {
        try DiskCareBridge.run("/usr/bin/python3", [script.path, ready.path], timeout: 10, cancellation: cancellation)
    }
    for _ in 0..<200 {
        if FileManager.default.fileExists(atPath: ready.path) { break }
        try await Task.sleep(for: .milliseconds(10))
    }
    let child = try #require(Int32(String(contentsOf: ready, encoding: .utf8)))
    let start = ProcessInfo.processInfo.systemUptime
    cancellation.cancel()
    do { _ = try await task.value; Issue.record("cancelled preview succeeded") } catch {}
    for _ in 0..<200 {
        if kill(child, 0) != 0 { break }
        try await Task.sleep(for: .milliseconds(10))
    }
    #expect(kill(child, 0) != 0)
    #expect(ProcessInfo.processInfo.systemUptime - start < 3)
    print("PERF cancel_preview_ms=\((ProcessInfo.processInfo.systemUptime - start) * 1000)")
}

@Test func previewCancelledBeforeLaunchDoesNotStart() throws {
    let cancellation = ReadOnlyProcessCancellation()
    cancellation.cancel()
    #expect(throws: CancellationError.self) {
        try DiskCareBridge.run("/usr/bin/python3", ["-c", "raise Exception('must not start')"], cancellation: cancellation)
    }
}

@Test func cancellingPreviewEscalatesForChildThatIgnoresTermination() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let ready = root.appendingPathComponent("ready")
    let script = root.appendingPathComponent("preview.py")
    try """
    import subprocess, sys, time
    code = "import os,signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(30)"
    subprocess.Popen([sys.executable, '-c', code, sys.argv[1]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(30)
    """.write(to: script, atomically: true, encoding: .utf8)
    let cancellation = ReadOnlyProcessCancellation()
    let task = Task.detached {
        try DiskCareBridge.run("/usr/bin/python3", [script.path, ready.path], timeout: 10, cancellation: cancellation)
    }
    for _ in 0..<200 {
        if FileManager.default.fileExists(atPath: ready.path) { break }
        try await Task.sleep(for: .milliseconds(10))
    }
    let child = try #require(Int32(String(contentsOf: ready, encoding: .utf8)))
    cancellation.cancel()
    _ = try? await task.value
    for _ in 0..<300 {
        if kill(child, 0) != 0 { break }
        try await Task.sleep(for: .milliseconds(10))
    }
    #expect(kill(child, 0) != 0)
}

@Test func readOnlyTimeoutDoesNotCancelTheNextBrowser() throws {
    let cancellation = ReadOnlyProcessCancellation()
    #expect(throws: (any Error).self) {
        try DiskCareBridge.run("/usr/bin/python3", ["-c", "import time; time.sleep(30)"],
                               timeout: 0.1, cancellation: cancellation)
    }
    let data = try DiskCareBridge.run("/usr/bin/python3", ["-c", "print(42)"],
                                      timeout: 5, cancellation: cancellation)
    #expect(String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) == "42")
}

@Test @MainActor func olderPollCannotOverwriteACommandResult() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    func status(_ headline: String) throws -> Data {
        try JSONSerialization.data(withJSONObject: ["level": "ok", "headline": headline,
            "activity": ["builds": 0, "booted_sims": 0, "live_jobs": 0, "orphans": []],
            "advice": [], "auto": ["installed": false, "notify": false], "updated_epoch": 1])
    }
    let bridge = DiskCareBridge()
    let beforeCommand = bridge.diskReadGeneration
    try status("Older poll").write(to: root.appendingPathComponent("status.json"))
    var snapshot = EngineStateSnapshot()
    snapshot.read(directory: root.path, jobsRoot: root.appendingPathComponent("no-jobs"))
    bridge.apply(try status("Latest command"))
    bridge.applyPolledSnapshot(snapshot, generation: beforeCommand)
    #expect(bridge.status?.headline == "Latest command")
    bridge.applyPolledSnapshot(snapshot, generation: bridge.diskReadGeneration)
    #expect(bridge.status?.headline == "Older poll") // a genuinely fresh poll is still accepted
}
