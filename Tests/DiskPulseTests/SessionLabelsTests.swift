import Foundation
import Testing
@testable import DiskPulse

@Test func legacyDecisionReadsCurrentClaudeAgentsName() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let job = root.appendingPathComponent("844becd7")
    try FileManager.default.createDirectory(at: job, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    func write(_ name: String) throws {
        try JSONSerialization.data(withJSONObject: ["name": name]).write(to: job.appendingPathComponent("state.json"))
    }
    let path = job.appendingPathComponent("tmp/packages").path
    let json: [String: Any] = ["id": "legacy", "sweep": "jobs_cache_ask", "path": path,
        "short": "tmp/packages", "bytes": 1, "idle_s": 1, "title": "Delete cache?",
        "explain": "Фоновая задача 844becd7 на паузе", "safe": "safe", "expires": 9999999999]
    let decision = try JSONDecoder().decode(DiskDecision.self, from: JSONSerialization.data(withJSONObject: json))
    #expect(decision.session_title == nil)
    #expect(DecisionCard.sessionTitle(decision, language: .russian) == "Сессия без названия")
    #expect(!DecisionCard.explain(decision, language: .russian).contains("844becd7"))
    try write("Fix search results")
    #expect(SessionLabels.decisionTitle(for: decision, sessions: [], jobsRoot: root) == "Fix search results")
    try write("Review search results")
    #expect(SessionLabels.decisionTitle(for: decision, sessions: [], jobsRoot: root) == "Review search results")
    #expect(SessionLabels.jobTitle(for: root.appendingPathComponent("another/tmp").path, jobsRoot: root) == nil)
    #expect(SessionLabels.jobTitle(for: root.path + "-other/844becd7/tmp", jobsRoot: root) == nil)
    #expect(SessionLabels.jobTitle(for: root.path + "/../844becd7/tmp", jobsRoot: root) == nil)
    try write("844becd7")
    #expect(SessionLabels.jobTitle(for: path, jobsRoot: root) == nil)
}

@Test func sessionLabelsUseSavedTitleAndHideOpaqueIdentifiers() {
    var session = SessionsSnapshotDemo.report().sessions[0]
    session.context = nil
    session.title = "Name from Claude Agents"
    #expect(SessionCardModel(session).title == "Name from Claude Agents")
    #expect(SessionLabels.readable("agent-ae0b71e5a6db45cb2") == nil)
    #expect(SessionLabels.readable("12345678-abcd-1234-abcd-123456789abc") == nil)
    #expect(SessionLabels.readable("Actual session name") == "Actual session name")
}

@Test func worktreeLabelsComeFromOwningJobAndAmbiguityIsNotGuessed() throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let worktree = root.appendingPathComponent("workspace").path
    for (id, name) in [("job-one", "Search task"), ("job-two", "Other task")] {
        let dir = root.appendingPathComponent(id)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try JSONSerialization.data(withJSONObject: ["name": name, "worktreePath": worktree])
            .write(to: dir.appendingPathComponent("state.json"))
        if id == "job-one" {
            #expect(SessionLabels.jobTitle(for: worktree + "/cache", jobsRoot: root) == "Search task")
        }
    }
    #expect(SessionLabels.jobTitle(for: worktree, jobsRoot: root) == nil)
}
