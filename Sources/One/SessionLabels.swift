import Foundation

/// Read-only labels shared by saved decisions and the session list.
/// The job name is the name shown in Claude Agents; transcript titles can differ.
enum SessionLabels {
    static var jobsRoot: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".claude/jobs")
    }

    static func readable(_ value: String?) -> String? {
        guard let value else { return nil }
        let text = value.components(separatedBy: .newlines).joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty,
              text.range(of: "^(?:agent-)?[a-fA-F0-9-]{8,}$", options: .regularExpression) == nil else { return nil }
        return String(text.prefix(160))
    }

    static func jobTitles(jobsRoot: URL = jobsRoot) -> [String: String] {
        var titles: [String: String] = [:]
        let entries = (try? FileManager.default.contentsOfDirectory(at: jobsRoot, includingPropertiesForKeys: nil)) ?? []
        for entry in entries {
            guard let data = try? Data(contentsOf: entry.appendingPathComponent("state.json")),
                  let job = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let title = readable(job["name"] as? String) else { continue }
            titles[entry.standardizedFileURL.path] = title
            if let path = job["worktreePath"] as? String, path.hasPrefix("/") {
                let path = URL(fileURLWithPath: path).standardizedFileURL.path
                // A workspace shared by several jobs has no single reliable title.
                if let previous = titles[path], previous != title { titles[path] = "" }
                else { titles[path] = title }
            }
        }
        return titles
    }

    static func pathTitle(_ path: String, titles: [String: String]) -> String? {
        let path = URL(fileURLWithPath: path).standardizedFileURL.path
        let root = titles.keys.filter { path == $0 || path.hasPrefix($0 + "/") }
            .max { $0.count < $1.count }
        return root.flatMap { readable(titles[$0]) }
    }

    static func jobTitle(for path: String, jobsRoot: URL = jobsRoot) -> String? {
        pathTitle(path, titles: jobTitles(jobsRoot: jobsRoot))
    }

    static func decisionTitle(for decision: DiskDecision, sessions: [AgentSession], jobsRoot: URL = jobsRoot, titles: [String: String]? = nil) -> String? {
        if let title = pathTitle(decision.path, titles: titles ?? jobTitles(jobsRoot: jobsRoot)) { return title }
        let path = URL(fileURLWithPath: decision.path).standardizedFileURL.path
        let matched = sessions.filter { session in
            ([session.root] + session.parts.map(\.path)).contains { root in
                let root = URL(fileURLWithPath: root).standardizedFileURL.path
                return path == root || path.hasPrefix(root + "/")
            }
        }.max { $0.root.count < $1.root.count }
        if let matched,
           let title = readable(matched.title) ?? readable(matched.context?.title) ?? readable(matched.name) {
            return title
        }
        return readable(decision.session_title)
    }
}
