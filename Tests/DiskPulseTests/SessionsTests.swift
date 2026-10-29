import Foundation
import Testing
@testable import DiskPulse

@Test func sessionsReportDecodesEngineJSON() throws {
    let report = SessionsSnapshotDemo.report()
    #expect(report.sessions.count == 5)
    #expect(report.offered.count == 5)   // + открытый разговор Antigravity: показан, удалить нельзя
    #expect(report.shown.count == 5)
    #expect(report.backups?.days == 14)
    #expect(report.scan_id == "demo")
}

@Test func dirtyWorktreeCardOffersOnlyCacheWithReason() throws {
    let s = SessionsSnapshotDemo.report().sessions[0]
    let m = SessionCardModel(s, language: .russian)
    #expect(m.title == "Setup button in settings")
    #expect(m.subtitle == "Codex · app · export-setup · нет активности 3 дн.")
    #expect(m.task?.hasPrefix("Add a button in settings") == true)
    #expect(m.last == "Make the button smaller and move it under the list")
    #expect(m.commits == ["Add export setup button"])
    #expect(m.facts.map(\.label) == ["Задача", "Последнее", "Коммиты", "Изменения", "Начата"])
    #expect(m.facts[3].text == "SettingsView.swift, Export.swift")
    #expect(m.canCache && !m.canWhole)
    #expect(m.wholeReason == "7 незакоммиченных файлов")
    #expect(m.checks == [.init(label: "процессов нет", state: .ok), .init(label: "чисто", state: .bad),
                         .init(label: "на GitHub", state: .ok)])
    #expect(m.lines.map(\.label) == ["Кэш сборки — пересоберётся", "Воркtree целиком"])
    #expect(m.lines.first?.isCache == true)
    #expect(m.cacheBytes == 1_300_000_000)
}

@Test func artifactsCardSaysWhatHasNoCopy() throws {
    let s = SessionsSnapshotDemo.report().sessions[1]
    let m = SessionCardModel(s, language: .russian)
    #expect(m.canWhole && !m.canCache)
    #expect(m.wholeReason == nil)
    #expect(m.checks.count == 1)
    #expect(m.lines.map(\.label) == ["Данные — текст в бэкап, медиа без копии"])
    #expect(m.subtitle.hasSuffix("нет активности 4 дн."))
    #expect(m.title == "Check the performance test audio")   // без контекста — прежнее имя
    #expect(m.task == nil && m.commits.isEmpty)
}

@Test func sessionCardTranslatesReasonsByCode() throws {
    let s = SessionsSnapshotDemo.report().sessions[0]
    let m = SessionCardModel(s, language: .english)
    #expect(m.wholeReason == "uncommitted files: 7")
    #expect(m.subtitle == "Codex · app · export-setup · idle for 3 d")
    let unpushed = AgentSession.Blocker(code: "unpushed", text: "коммит не на GitHub", github: false)
    #expect(SessionCardModel.reason(unpushed, language: .german) == "Commit nicht gepusht")
    #expect(SessionCardModel.idle(nil, language: .russian) == "активность неизвестна")
    #expect(SessionCardModel.idle(5 * 3600, language: .russian) == "нет активности 5 ч")
}

@Test func unownedTmpSessionHasNoAgent() throws {
    let json = """
    {"id": "tm-1", "kind": "tmp", "agent": "", "name": "build-x", "project": "—", "root": "/private/tmp/build-x",
     "size": 10, "idle_s": 90000, "parts": [], "checks": {"procs": "unknown", "clean": "na", "pushed": "na"},
     "blockers": [{"code": "unchecked", "text": "не удалось проверить процессы"}]}
    """
    let s = try JSONDecoder().decode(AgentSession.self, from: Data(json.utf8))
    let m = SessionCardModel(s, language: .russian)
    #expect(m.subtitle == "ничья · нет активности 1 дн.".replacingOccurrences(of: "1 дн.", with: "25 ч"))
    #expect(m.checks.first?.state == .unknown)
    #expect(m.wholeReason == nil)   // «не проверено» — не причина, а отказ показать
    #expect(!m.canCache && !m.canWhole)
    #expect(!s.isOffered)
}

@Test func worktreeWithoutOwnSessionSaysWhereItCameFrom() throws {
    let json = """
    {"id": "cw-1", "kind": "claude_worktree", "agent": "Claude", "name": "hub-press", "project": "app",
     "root": "/r/.claude/worktrees/hub-press", "size": 10, "idle_s": 90000, "parts": [],
     "checks": {"procs": "ok", "clean": "ok", "pushed": "ok"}, "blockers": [],
     "context": {"title": "", "task": "", "last": "", "commits": [], "own_commits": 0, "parent": "Launch check"}}
    """
    let s = try JSONDecoder().decode(AgentSession.self, from: Data(json.utf8))
    let m = SessionCardModel(s, language: .russian)
    #expect(m.title == "hub-press")
    #expect(m.subtitle == "Claude Code · app · нет активности 25 ч")   // как в переключателе агентов
    #expect(m.facts == [.init(label: "Из сессии", text: "«Launch check»", lines: 1),
                        .init(label: "Коммиты", text: "своих нет — всё уже в main", lines: 1)])
}


@Test func sessionsSplitByAgent() throws {
    let report = SessionsSnapshotDemo.report()
    let groups = SessionAgents.groups(report.shown, language: .russian)
    #expect(groups.map(\.id) == ["claude", "codex", "antigravity"])
    #expect(groups.map(\.name) == ["Claude Code", "Codex", "Antigravity"])
    #expect(groups.map(\.count) == [1, 2, 2])
    #expect(SessionAgents.filter(report.shown, by: "codex").map(\.id) == ["xw-1", "xa-2"])
    #expect(SessionAgents.filter(report.shown, by: SessionAgents.all).count == 5)
    // Выбранного агента больше нет — показываем всех.
    #expect(SessionAgents.effective("cursor", in: groups) == SessionAgents.all)
    #expect(SessionAgents.effective("claude", in: groups) == "claude")
}

@Test func agentKeyFallsBackToLabelAndUnownedGoesLast() throws {
    func session(_ agent: String, _ agentID: String?) throws -> AgentSession {
        let id = agentID.map { "\"agent_id\": \"\($0)\"," } ?? ""
        let json = """
        {"id": "x\(agent)\(agentID ?? "-")", "kind": "tmp", "agent": "\(agent)", \(id) "name": "n", "root": "/r", "size": 1,
         "parts": [], "checks": {"procs": "ok", "clean": "na", "pushed": "na"}, "blockers": [], "offered": true}
        """
        return try JSONDecoder().decode(AgentSession.self, from: Data(json.utf8))
    }
    let old = try session("Codex", nil)          // sessions.json до деления по агентам
    let unowned = try session("", "")
    let hermes = try session("", "hermes")       // ничья папка /tmp с «hermes» в имени
    #expect(old.agentKey == "codex" && unowned.agentKey == "" && hermes.agentKey == "hermes")
    let groups = SessionAgents.groups([unowned, hermes, old], language: .english)
    #expect(groups.map(\.id) == ["codex", "hermes", ""])
    #expect(groups.last?.name == "No agent")
    #expect(SessionCardModel(hermes, language: .russian).subtitle.hasPrefix("Hermes · "))
    #expect(SessionCardModel(unowned, language: .russian).subtitle.hasPrefix("ничья · "))
}

@Test func openAntigravityConversationIsNeverDeleted() throws {
    let s = SessionsSnapshotDemo.report().sessions[4]
    let m = SessionCardModel(s, language: .english)
    #expect(!s.isViewOnly && s.isListed && s.isOffered)
    #expect(!m.viewOnly && !m.canCache && !m.canWhole)
    #expect(m.wholeReason == "the conversation is open in Antigravity")
    #expect(m.subtitle == "Antigravity · site · idle for 14 d")
    #expect(m.lines.map(\.label) == ["Session files"])
}


@Test func antigravityCleansTempFilesOrDeletesWholeConversation() throws {
    let report = SessionsSnapshotDemo.report()
    let s = report.sessions[3]
    let m = SessionCardModel(s, language: .english)
    #expect(!s.isViewOnly && s.isOffered && m.canCache && m.canWhole && m.cacheIsTemp)
    #expect(m.lines.map(\.label) == ["Session files", "Temp files — no copy", "Session files"])
    #expect(m.wholeReason == nil)
}

@Test func bulkWholeDeleteFollowsSelectedAgent() throws {
    let shown = SessionsSnapshotDemo.report().shown
    #expect(SessionAgents.wholeTargets(agent: SessionAgents.all, sessions: shown).isEmpty)   // только у одного агента
    #expect(SessionAgents.wholeTargets(agent: "codex", sessions: shown).map(\.id) == ["xa-2"])  // грязный воркtree — нет
    #expect(SessionAgents.wholeTargets(agent: "antigravity", sessions: shown).map(\.id) == ["ag-4"])  // открытый — нет
    #expect(SessionAgents.wholeLabel(agent: "claude", language: .russian) == "Удалить сессии целиком: Claude Code")
    #expect(SessionAgents.wholeLabel(agent: "codex", short: true, language: .english) == "Delete all: Codex")
    #expect(SessionAgents.wholeConfirm(count: 3, language: .russian) == "Точно удалить сессии: 3?")
    #expect(SessionAgents.wholeHelp(agent: "antigravity", count: 1, language: .english)
            .hasPrefix("Permanently delete inactive conversations (1)."))
    #expect(SessionAgents.wholeHelp(agent: "claude", count: 2, language: .russian).contains("Сначала бэкап"))
}

@Test func oneClickCleanLabelFollowsSelectedAgent() throws {
    let shown = SessionsSnapshotDemo.report().shown
    let ag = SessionAgents.filter(shown, by: "antigravity")
    let codex = SessionAgents.filter(shown, by: "codex")
    #expect(SessionAgents.cleanLabel(agent: "antigravity", sessions: ag, language: .russian) == "Почистить временные файлы: Antigravity")
    #expect(SessionAgents.cleanLabel(agent: "codex", sessions: codex, language: .russian) == "Почистить кэш: Codex")
    #expect(SessionAgents.cleanLabel(agent: SessionAgents.all, sessions: shown, language: .english) == "Clear cache for all")
    #expect(SessionAgents.cleanLabel(agent: "antigravity", sessions: ag, short: true, language: .russian) == "Почистить: Antigravity")
    #expect(SessionAgents.cleanHelp(agent: "antigravity", sessions: ag, language: .english)
            == "Delete temp files of inactive sessions (1) right away. The conversations stay.")
}
