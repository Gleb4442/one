import Foundation
import Testing
@testable import DiskPulse

/// The panel shows one disk state, a plain-language reason and honest cleanup results.
private func status(level: String, headline: String, rate: Int64? = nil, eta: Double? = nil,
                    updated: Double = Date().timeIntervalSince1970, history: String = "[]") throws -> DiskCareStatus {
    let json = """
    {"level":"\(level)","headline":"\(headline)","activity":{"builds":0,"booted_sims":0,"live_jobs":0,"orphans":[]},
     "advice":[],"auto":{"installed":true,"notify":true},"updated_epoch":\(updated),
     "rate_bytes_per_hour":\(rate.map(String.init) ?? "null"),"eta_hours_to_critical":\(eta.map { String($0) } ?? "null"),
     "history":\(history)}
    """
    return try JSONDecoder().decode(DiskCareStatus.self, from: Data(json.utf8))
}

private func clean(_ freed: Int64, completed: Int = 1) -> String {
    #"{"ts":"2026-11-02T12:00:00","trigger":"watch","tier":"safe","free_before":1,"free_after":2,"freed_estimate":\#(freed),"by_sweep":{},"killed":[],"completed_items":\#(completed)}"#
}

@Test func freshEngineLevelWinsOverAppThreshold() throws {
    // 12 GB free is "critical" by the app's own 15 GB threshold, but the engine knows better.
    let s = try status(level: "refilling", headline: "Свободно 11.3 ГБ — мусора нет, место ест живая работа")
    let state = EnginePresentation.diskState(s, freeGB: 12)
    #expect(state.title == L("Не успевает", language: .current))
    #expect(state.tone == .attention)
    #expect(EnginePresentation.diskState(try status(level: "ok", headline: "h"), freeGB: 12).tone == .calm)
}

@Test func staleOrMissingStatusFallsBackToFreeSpace() throws {
    let old = try status(level: "ok", headline: "h", updated: Date().timeIntervalSince1970 - 3600)
    #expect(EnginePresentation.diskState(old, freeGB: 10).title == L("Критически мало места"))
    #expect(EnginePresentation.diskState(nil, freeGB: 40).title == L("Места достаточно"))
    #expect(EnginePresentation.reason(old) == nil)
}

@Test func reasonDropsTheStaleFreeNumber() throws {
    let s = try status(level: "refilling", headline: "Свободно 11.3 ГБ — мусора нет, место ест живая работа (сессий Claude 7)")
    #expect(EnginePresentation.reason(s, language: .russian) == "Мусора нет, место ест живая работа (сессий Claude 7)")
    #expect(EnginePresentation.reason(s, language: .english) == "No junk left — current work is using the space.")
}

@Test func trendSaysWhichWayFreeSpaceMoves() throws {
    #expect(EnginePresentation.trend(try status(level: "ok", headline: "h", rate: 50_000_000)) == nil)
    let falling = try #require(EnginePresentation.trend(try status(level: "low", headline: "h", rate: -2_000_000_000, eta: 3.2)))
    #expect(falling.contains("−"))
    #expect(falling.contains(L("до аварии ~\(3) ч")))
    let rising = try #require(EnginePresentation.trend(try status(level: "ok", headline: "h", rate: 8_000_000_000)))
    #expect(rising.contains("+"))
}

@Test func cleanResultIsHumanAndNeverZeroKB() throws {
    let empty = try JSONDecoder().decode(DiskCareStatus.Clean.self, from: Data(clean(0, completed: 0).utf8))
    #expect(EnginePresentation.cleanResult(empty) == L("ничего не найдено"))
    let real = try JSONDecoder().decode(DiskCareStatus.Clean.self, from: Data(clean(2_000_000_000).utf8))
    #expect(EnginePresentation.cleanResult(real).contains("≈"))
    #expect(!DiskCareBridge.bytes(0).contains("Zero"))
}

@Test func emptyStreakCountsOnlyTheTail() throws {
    let s = try status(level: "refilling", headline: "h",
                       history: "[\(clean(5_000_000_000)),\(clean(0, completed: 0)),\(clean(0, completed: 0))]")
    #expect(EnginePresentation.emptyCleanStreak(s) == 2)
    #expect(EnginePresentation.emptyCleanStreak(nil) == 0)
}
