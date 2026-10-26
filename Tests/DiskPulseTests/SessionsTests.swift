import Foundation
import Testing
@testable import DiskPulse

@Test func sessionsReportDecodesEngineJSON() throws {
    let report = SessionsSnapshotDemo.report()
    #expect(report.sessions.count == 2)
    #expect(report.offered.count == 2)
    #expect(report.backups?.days == 14)
    #expect(report.scan_id == "demo")
}

@Test func dirtyWorktreeCardOffersOnlyCacheWithReason() throws {
    let s = SessionsSnapshotDemo.report().sessions[0]
    let m = SessionCardModel(s, language: .russian)
    #expect(m.title == "export-setup")
    #expect(m.subtitle == "Codex · app · нет активности 3 дн.")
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
}

@Test func sessionCardTranslatesReasonsByCode() throws {
    let s = SessionsSnapshotDemo.report().sessions[0]
    let m = SessionCardModel(s, language: .english)
    #expect(m.wholeReason == "uncommitted files: 7")
    #expect(m.subtitle == "Codex · app · idle for 3 d")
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
