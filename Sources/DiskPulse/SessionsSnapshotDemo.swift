import Foundation

/// Образцы сессий для снимков вида (DISKPULSE_SNAPSHOT) и тестов: без настоящих путей и имён.
enum SessionsSnapshotDemo {
    static let json = """
    {"scan_id": "demo", "updated_epoch": 0, "idle_hours": 24, "offered_bytes": 2400000000,
     "backups": {"bytes": 52000000, "count": 2, "days": 14},
     "sessions": [
      {"id": "xw-1", "kind": "codex_worktree", "agent": "Codex", "name": "export-setup", "title": "Add a setup button",
       "project": "app", "root": "/Users/me/.codex/worktrees/export-setup/app", "size": 1350000000, "idle_s": 259200,
       "parts": [{"path": "/Users/me/.codex/worktrees/export-setup/app/node_modules", "cat": "cache", "bytes": 1300000000, "copy": "rebuild"},
                 {"path": "/Users/me/.codex/worktrees/export-setup/app", "cat": "worktree", "bytes": 1350000000, "copy": "git"}],
       "checks": {"procs": "ok", "clean": "bad", "pushed": "ok"},
       "blockers": [{"code": "dirty", "n": 7, "text": "7 незакоммиченных файлов"}], "git": {"github": true},
       "context": {"title": "Setup button in settings", "task": "Add a button in settings that opens the export setup and remembers the last folder",
                   "last": "Make the button smaller and move it under the list", "commits": ["Add export setup button"],
                   "own_commits": 1, "changed": ["SettingsView.swift", "Export.swift"], "started": 1792000000},
       "cache_bytes": 1300000000, "whole_bytes": 1350000000, "can_cache": true, "can_whole": false, "offered": true,
       "inactive": true, "freeable": 1300000000, "fingerprint": "f1", "whole_reason": "7 незакоммиченных файлов"},
      {"id": "xa-2", "kind": "codex_artifacts", "agent": "Codex", "name": "Check the performance test audio",
       "project": "app", "root": "/Users/me/.codex/visualizations/2026/10/22/t", "size": 1100000000, "idle_s": 345600,
       "parts": [{"path": "/Users/me/.codex/visualizations/2026/10/22/t", "cat": "data", "bytes": 1100000000, "copy": "partial"}],
       "checks": {"procs": "ok", "clean": "na", "pushed": "na"}, "blockers": [],
       "cache_bytes": 0, "whole_bytes": 1100000000, "can_cache": false, "can_whole": true, "offered": true,
       "inactive": true, "freeable": 1100000000, "fingerprint": "f2"}
     ]}
    """

    static func report() -> SessionsReport {
        (try? JSONDecoder().decode(SessionsReport.self, from: Data(json.utf8)))
            ?? SessionsReport(updated_epoch: 0, idle_hours: 24, sessions: [], offered_bytes: 0)
    }
}
