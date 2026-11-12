import Foundation

/// A value snapshot: the polling worker owns its copy, so it never locks the UI.
/// Compare file contents rather than mtimes (atomic replacements can share a timestamp).
struct EngineStateSnapshot: Sendable {
    private(set) var statusData: Data?
    private(set) var status: DiskCareStatus?
    private var sessionsData: Data?
    private var rawSessions: SessionsReport?
    private(set) var sessions: SessionsReport?
    private var decisionsData: Data?
    private var rawDecisions: [DiskDecision] = []
    private var titles: [String: String] = [:]
    private var lastTitleScan: TimeInterval?
    private(set) var decisions: [DiskDecision] = []

    mutating func read(directory: String, jobsRoot: URL = SessionLabels.jobsRoot,
                       titleRefreshInterval: TimeInterval = 0) {
        let fm = FileManager.default
        if let data = fm.contents(atPath: directory + "/status.json"), data != statusData,
           let decoded = try? JSONDecoder().decode(DiskCareStatus.self, from: data) {
            statusData = data; status = decoded
        }
        var relabel = false
        if let data = fm.contents(atPath: directory + "/sessions.json"), data != sessionsData,
           let decoded = try? JSONDecoder().decode(SessionsReport.self, from: data) {
            sessionsData = data; rawSessions = decoded; relabel = true
        }
        let decisionBytes = fm.contents(atPath: directory + "/decisions.json")
        if decisionBytes != decisionsData {
            rawDecisions = decisionBytes.flatMap { try? JSONDecoder().decode(Decisions.self, from: $0).pending } ?? []
            decisionsData = decisionBytes
            relabel = true
        }
        // Refresh immediately on a new report and periodically for job-only changes.
        let now = ProcessInfo.processInfo.systemUptime
        if relabel || lastTitleScan.map({ now - $0 >= titleRefreshInterval }) != false {
            let newTitles = (rawSessions?.sessions.isEmpty == false || !rawDecisions.isEmpty)
                ? SessionLabels.jobTitles(jobsRoot: jobsRoot) : [:]
            if newTitles != titles { titles = newTitles; relabel = true }
            lastTitleScan = now
        }
        if relabel, var report = rawSessions {
            report.sessions = report.sessions.map { original in
                var session = original
                if let title = SessionLabels.pathTitle(session.root, titles: titles) {
                    session.title = title
                    if var context = session.context { context.title = title; session.context = context }
                }
                return session
            }
            sessions = report
        }
        // Expiry is checked even if the JSON has not changed.
        decisions = rawDecisions.filter(\.isFresh).map { original in
            var decision = original
            decision.session_title = SessionLabels.decisionTitle(for: decision, sessions: sessions?.sessions ?? [], titles: titles)
            return decision
        }
    }

    private struct Decisions: Decodable { let pending: [DiskDecision]? }
}
