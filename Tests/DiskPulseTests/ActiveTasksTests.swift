import Foundation
import Testing
@testable import DiskPulse

// «Сейчас пишут на диск»: контракт `arm.py active --json` v1 и `arm.py task … --json`
// (docs/ACTIVE_TASKS.md), порядок показа, действия, опрос.

private let fixtureURL = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().appendingPathComponent("Fixtures/active-v1.json")

private func fixture() throws -> ActiveSnapshot {
    let data = try Data(contentsOf: fixtureURL)
    return try JSONDecoder().decode(ActiveSnapshot.self, from: data)
}

private func snapshot(_ json: String) throws -> ActiveSnapshot {
    try JSONDecoder().decode(ActiveSnapshot.self, from: Data(json.utf8))
}

private func task(_ id: String, state: String = "running", actions: [String] = [], extra: String = "") -> String {
    let list = actions.map { "\"\($0)\"" }.joined(separator: ",")
    return #"{"id":"\#(id)","kind":"build","title":"T \#(id)","subtitle":"S","state":"\#(state)","bytes":1,"actions":[\#(list)]\#(extra)}"#
}

// MARK: - Разбор

@Test func activeFixtureDecodesEveryTask() throws {
    let s = try fixture()
    #expect(s.v == 1)
    #expect(s.ts == 1763300000.4)
    #expect(s.free_bytes == 7_200_000_000)
    #expect(s.disk_write_bps == 48_000_000)
    #expect(s.hidden == 0)
    #expect(s.errors.isEmpty)
    #expect(s.tasks.map(\.kind) == ["build", "render", "build", "test", "session", "build"])
    #expect(Set(s.tasks.map(\.id)).count == 6)

    let render = s.tasks[1]
    #expect(render.id == "proc:52133-1763299100")
    #expect(render.progress == 0.42)
    #expect(render.agent == nil && render.session_id == nil)
    #expect(render.isRunning)

    let paused = s.tasks[2]
    #expect(paused.isPaused)
    #expect(paused.paused_by == "agent:sess-42")
    #expect(paused.priority_for == "lease:c3d9")
    #expect(paused.pause_reason?.isEmpty == false)
    #expect(paused.resumes?.isEmpty == false)
    #expect(paused.actions == ["resume"])

    let session = s.tasks[4]
    #expect(session.id == "session:claude:sess-42")
    #expect(session.actions.isEmpty)

    let queued = s.tasks[5]
    #expect(queued.isQueued)
    #expect(queued.bytes_known == false)
    #expect(queued.shownBytes == nil)
    #expect(queued.write_bps == nil)
}

/// Образец, который пишет сам движок (Engine/tests/fixtures/active-v1.json): тот же контракт.
@Test func engineFixtureDecodes() throws {
    let url = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Engine/tests/fixtures/active-v1.json")
    let raw = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any]
    let s = try JSONDecoder().decode(ActiveSnapshot.self, from: Data(contentsOf: url))
    #expect(s.v == 1)
    #expect(s.tasks.count == (raw?["tasks"] as? [Any])?.count)
    #expect(s.tasks.allSatisfy { !$0.id.isEmpty && !ActiveTasksLayout.titleLine($0).isEmpty })
    #expect(s.tasks.allSatisfy { ["running", "paused", "queued"].contains($0.state) })
    #expect(s.tasks.allSatisfy { $0.start != nil && $0.pid != nil })
    let paused = s.tasks.filter(\.isPaused)
    #expect(!paused.isEmpty)
    #expect(paused.allSatisfy { ActiveTasksLayout.primaryAction($0) == .resume })
    #expect(s.tasks.filter { $0.kind == "session" }.allSatisfy { ActiveTasksLayout.menuActions($0).isEmpty })
    // В очереди: bytes 0 при bytes_known — размер не показывается.
    #expect(s.tasks.filter(\.isQueued).allSatisfy { $0.shownBytes == nil })
}

@Test func activeSnapshotToleratesUnknownMissingAndBrokenFields() throws {
    let s = try snapshot("""
    {"ts": 5, "future": {"x": [1, 2]}, "tasks": [
      {"id": "lease:1", "kind": "teleport", "state": "running", "bytes": 1.5e9, "progress": 1.7,
       "actions": ["pause", 7, null, "warp"], "new_field": true},
      {"id": "", "kind": "build"},
      {"kind": "build", "title": "no id"},
      {"id": 42},
      "not an object",
      {"id": "proc:9-1", "title": null, "subtitle": "Тесты Swift", "pid": 9.0, "bytes": null,
       "pause_reason": "", "actions": null}
    ], "hidden": -3, "errors": ["ps timeout", 5]}
    """)
    #expect(s.v == 1)                       // нет поля — версия 1
    #expect(s.free_bytes == nil && s.disk_write_bps == nil)
    #expect(s.hidden == 0)
    #expect(s.errors == ["ps timeout"])
    #expect(s.tasks.map(\.id) == ["lease:1", "proc:9-1"])

    let a = s.tasks[0]
    #expect(a.kind == "teleport")
    #expect(ActiveTasksLayout.symbol(a.kind) == ActiveTasksLayout.symbol("other"))
    #expect(a.bytes == 1_500_000_000)
    #expect(a.bytes_known)                   // нет поля, но число есть
    #expect(a.progress == 1)                 // за пределами 0…1 — обрезано
    #expect(a.actions == ["pause", "warp"])
    #expect(ActiveTasksLayout.menuActions(a) == [.pause])

    let b = s.tasks[1]
    #expect(b.title == "" && b.subtitle == "Тесты Swift")
    #expect(ActiveTasksLayout.titleLine(b) == "Тесты Swift")
    #expect(b.pid == 9)
    #expect(b.state == "running")
    #expect(b.shownBytes == nil)
    #expect(b.pause_reason == nil)
    #expect(b.actions.isEmpty)
}

@Test func emptyOrMissingTasksHideTheSection() throws {
    #expect(!ActiveTasksLayout.shows(nil))
    #expect(!ActiveTasksLayout.shows(try snapshot(#"{"v":1,"tasks":[]}"#)))
    #expect(!ActiveTasksLayout.shows(try snapshot(#"{"v":1}"#)))
    #expect(ActiveTasksLayout.shows(try fixture()))
    #expect(ActiveSnapshot.decode(Data("not json".utf8)) == nil)
}

// MARK: - Порядок и «ещё N»

@Test func threeRowsVisibleInEngineOrderAndTheRestFold() throws {
    let s = try fixture()
    let collapsed = ActiveTasksLayout.visible(s, expanded: false)
    #expect(collapsed.map(\.id) == ["lease:a1f0", "proc:52133-1763299100", "lease:b7c2"])
    #expect(ActiveTasksLayout.moreCount(s, expanded: false) == 3)
    #expect(ActiveTasksLayout.canExpand(s))

    let expanded = ActiveTasksLayout.visible(s, expanded: true)
    #expect(expanded.map(\.id) == s.tasks.map(\.id))
    #expect(ActiveTasksLayout.moreCount(s, expanded: true) == 0)
}

@Test func hiddenTasksCountButCannotExpand() throws {
    let two = try snapshot(#"{"tasks":[\#(task("a")),\#(task("b"))],"hidden":4}"#)
    #expect(ActiveTasksLayout.visible(two, expanded: false).count == 2)
    #expect(ActiveTasksLayout.moreCount(two, expanded: false) == 4)
    #expect(!ActiveTasksLayout.canExpand(two))

    let five = try snapshot(#"{"tasks":[\#((1...5).map { task("t\($0)") }.joined(separator: ","))],"hidden":2}"#)
    #expect(ActiveTasksLayout.moreCount(five, expanded: false) == 4)
    #expect(ActiveTasksLayout.moreCount(five, expanded: true) == 2)

    let three = try snapshot(#"{"tasks":[\#((1...3).map { task("t\($0)") }.joined(separator: ","))]}"#)
    #expect(ActiveTasksLayout.moreCount(three, expanded: false) == 0)
    #expect(!ActiveTasksLayout.canExpand(three))
}

@Test func expandedListScrollsWithinThreeRowHeight() {
    #expect(ActiveTasksSection.listHeight
            == 3 * ActiveTasksSection.rowHeight + 2 * ActiveTasksSection.rowSpacing)
}

// MARK: - Действия

@Test func actionsFollowTheEngineList() throws {
    let s = try fixture()
    let byID = Dictionary(uniqueKeysWithValues: s.tasks.map { ($0.id, $0) })

    let build = try #require(byID["lease:a1f0"])
    #expect(ActiveTasksLayout.primaryAction(build) == .pause)
    #expect(ActiveTasksLayout.menuActions(build) == [.pause, .prioritize])

    let paused = try #require(byID["lease:b7c2"])
    #expect(ActiveTasksLayout.primaryAction(paused) == .resume)
    #expect(ActiveTasksLayout.menuActions(paused) == [.resume])

    let session = try #require(byID["session:claude:sess-42"])
    #expect(ActiveTasksLayout.primaryAction(session) == nil)
    #expect(ActiveTasksLayout.menuActions(session).isEmpty)

    let queued = try #require(byID["lease:q-5e10"])
    #expect(ActiveTasksLayout.primaryAction(queued) == nil)
    #expect(ActiveTasksLayout.menuActions(queued) == [.prioritize])

    // Пауза, которую движок не разрешил, не предлагается, даже если задача идёт.
    let test = try #require(byID["lease:c3d9"])
    #expect(ActiveTasksLayout.menuActions(test) == [.pause])

    // На паузе без resume — кнопки нет: «Приостановить» на паузе бессмысленна.
    let stuck = try snapshot(#"{"tasks":[\#(task("x", state: "paused", actions: ["pause"]))]}"#).tasks[0]
    #expect(ActiveTasksLayout.primaryAction(stuck) == nil)
}

@Test func pausedRowExplainsWhyAndWhen() throws {
    let s = try fixture()
    #expect(ActiveTasksLayout.secondaryLine(s.tasks[2])
            == "Пропускает вперёд тесты агента «Тесты оплаты» · после «Shop · checkout-tests»")
    #expect(ActiveTasksLayout.secondaryLine(s.tasks[0]) == "Сборка Xcode · Экран оплаты")

    let onlyWhen = try snapshot(#"{"tasks":[\#(task("p", state: "paused", extra: #","resumes":"вручную""#))]}"#)
    #expect(ActiveTasksLayout.secondaryLine(onlyWhen.tasks[0]) == "вручную")
    let nothing = try snapshot(#"{"tasks":[\#(task("p", state: "paused"))]}"#)
    #expect(ActiveTasksLayout.secondaryLine(nothing.tasks[0]) == "S")
}

@Test func kindsHaveTheirSymbols() {
    #expect(ActiveTasksLayout.symbol("build") == "hammer")
    #expect(ActiveTasksLayout.symbol("test") == "checkmark.seal")
    #expect(ActiveTasksLayout.symbol("render") == "film")
    #expect(ActiveTasksLayout.symbol("install") == "shippingbox")
    #expect(ActiveTasksLayout.symbol("sim") == "iphone")
    #expect(ActiveTasksLayout.symbol("session") == "sparkles")
}

@Test func accessibilityLabelSaysWhatTheRowShows() throws {
    let s = try fixture()
    let render = ActiveTasksLayout.accessibilityLabel(s.tasks[1])
    #expect(render.contains("promo-video · launch"))
    #expect(render.contains("Рендер видео (Remotion)"))
    #expect(render.contains("42 %"))
    #expect(ActiveTasksLayout.accessibilityLabel(s.tasks[2]).contains(L("На паузе")))
}

// MARK: - Ответ на действие

@Test func actionResultTextIsShownAsIs() {
    let ok = ActiveTaskActionResult.parse(Data(#"""
    {"ok": true, "id": "lease:b7c2", "action": "resume", "text": "Сборка «Shop · search-field» продолжается.",
     "affected": ["lease:b7c2"], "extra": 1}
    """#.utf8))
    #expect(ok.ok && ok.action == "resume" && ok.affected == ["lease:b7c2"])
    #expect(ok.message == "Сборка «Shop · search-field» продолжается.")

    let refused = ActiveTaskActionResult.parse(Data(#"{"ok": false, "id": "x", "action": "pause", "text": "Задача уже завершилась."}"#.utf8))
    #expect(!refused.ok)
    #expect(refused.message == "Задача уже завершилась.")

    #expect(ActiveTaskActionResult.parse(Data(#"{"ok": true, "text": "  "}"#.utf8)).message == L("Готово"))
    #expect(ActiveTaskActionResult.parse(Data(#"{"ok": false}"#.utf8)).message == L("Не удалось выполнить действие"))
    let garbage = ActiveTaskActionResult.parse(Data("Traceback …".utf8))
    #expect(!garbage.ok && garbage.message == L("Движок ответил непонятно"))
}

/// Мост зовёт ровно `arm.py task <action> <id> --by human --json` и читает ответ-отказ,
/// даже если команда вышла с ненулевым кодом.
@Test func taskActionRunsTheEngineCommandAndReadsRefusals() throws {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("dp-active-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: dir) }
    let arm = dir.appendingPathComponent("arm.py")
    try """
    import json, sys
    args = sys.argv[1:]
    if args[:1] == ["active"]:
        print(open(sys.argv[0].replace("arm.py", "snap.json")).read())
        sys.exit(0)
    ok = args[1] != "pause"
    print(json.dumps({"ok": ok, "id": args[2], "action": args[1], "text": " ".join(args), "affected": [args[2]] if ok else []}))
    sys.exit(0 if ok else 3)
    """.write(to: arm, atomically: true, encoding: .utf8)
    try FileManager.default.copyItem(at: fixtureURL, to: dir.appendingPathComponent("snap.json"))

    let resumed = DiskCareBridge.runTaskAction(.resume, id: "lease:b7c2", arm: arm.path, fixture: nil)
    #expect(resumed.ok)
    #expect(resumed.text == "task resume lease:b7c2 --by human --json")
    #expect(resumed.affected == ["lease:b7c2"])

    let refused = DiskCareBridge.runTaskAction(.pause, id: "lease:a1f0", arm: arm.path, fixture: nil)
    #expect(!refused.ok)
    #expect(refused.text == "task pause lease:a1f0 --by human --json")

    let snap = DiskCareBridge.readActive(arm: arm.path, fixture: nil)
    #expect(snap?.tasks.count == 6)

    let missing = DiskCareBridge.runTaskAction(.pause, id: "x", arm: dir.appendingPathComponent("none.py").path, fixture: nil)
    #expect(!missing.ok && missing.message == L("Движок не найден"))
    #expect(DiskCareBridge.readActive(arm: dir.appendingPathComponent("none.py").path, fixture: nil) == nil)
}

@Test func fixtureModeNeverRunsTheEngine() throws {
    let snap = DiskCareBridge.readActive(arm: "/nonexistent/arm.py", fixture: fixtureURL.path)
    #expect(snap?.tasks.count == 6)
    let reply = DiskCareBridge.runTaskAction(.pause, id: "lease:a1f0", arm: "/nonexistent/arm.py", fixture: fixtureURL.path)
    #expect(!reply.ok && reply.message == L("Образец: команда не отправлена"))

    #expect(ActiveTasksFixture.path(environment: [:]) == nil)
    #expect(ActiveTasksFixture.path(environment: ["DISKPULSE_ACTIVE_FIXTURE": ""]) == nil)
    #expect(ActiveTasksFixture.path(environment: ["DISKPULSE_ACTIVE_FIXTURE": "/x.json", "DISKPULSE_SNAPSHOT": "/y.png"]) == "/x.json")
}

@Test func newStringsAreTranslated() {
    for key in ["Сейчас пишут на диск", "Приостановить", "Продолжить", "Пропустить вперёд", "Свернуть",
                "ещё {0}", "{0}/с", "Идёт", "На паузе", "В очереди", "Образец: команда не отправлена",
                "Запись на диск всего Mac сейчас", "Готово", "Не удалось выполнить действие",
                "Движок ответил непонятно", "Движок не найден"] {
        #expect(PulseCatalog.entries[key] != nil, "missing translation: \(key)")
    }
    #expect(L("Пропустить вперёд", language: .english) == "Let it go first")
    #expect(L("\("48 MB")/с", language: .english) == "48 MB/s")
}

// MARK: - Опрос

private actor Probe {
    var calls = 0
    var running = 0
    var maxRunning = 0
    func enter() { calls += 1; running += 1; maxRunning = max(maxRunning, running) }
    func leave() { running -= 1 }
}

@MainActor @Test func pollingRunsOnlyWhileVisible() async throws {
    let probe = Probe()
    let snap = try fixture()
    var applied = 0
    let poller = ActiveTasksPoller(interval: 0.02, fetch: {
        await probe.enter(); await probe.leave(); return snap
    }, apply: { _ in applied += 1 })

    #expect(!poller.isRunning)
    try await Task.sleep(nanoseconds: 80_000_000)
    let beforeOpen = await probe.calls
    #expect(beforeOpen == 0)                  // закрыта — ни одного опроса

    poller.setVisible(true)
    poller.setVisible(true)                   // повторное открытие не запускает второй цикл
    #expect(poller.isRunning)
    try await Task.sleep(nanoseconds: 200_000_000)
    let whileOpen = await probe.calls
    #expect(whileOpen >= 2)
    #expect(applied >= 2)

    poller.setVisible(false)
    #expect(!poller.isRunning)
    try await Task.sleep(nanoseconds: 60_000_000)
    let afterClose = await probe.calls
    try await Task.sleep(nanoseconds: 200_000_000)
    let later = await probe.calls
    #expect(later == afterClose)              // закрыта — опрос стоит
}

@MainActor @Test func pollsNeverOverlap() async throws {
    let probe = Probe()
    let snap = try fixture()
    let poller = ActiveTasksPoller(interval: 0.005, fetch: {
        await probe.enter()
        try? await Task.sleep(nanoseconds: 60_000_000)
        await probe.leave()
        return snap
    }, apply: { _ in })
    poller.start()
    async let a: Void = poller.refreshNow()
    async let b: Void = poller.refreshNow()
    _ = await (a, b)
    try await Task.sleep(nanoseconds: 250_000_000)
    poller.stop()
    let maxRunning = await probe.maxRunning
    #expect(maxRunning == 1)
}

@MainActor private final class Answers {
    var queue: [ActiveSnapshot?]
    init(_ queue: [ActiveSnapshot?]) { self.queue = queue }
    func next() -> ActiveSnapshot? { queue.isEmpty ? nil : queue.removeFirst() }
}

@MainActor @Test func failedPollKeepsTheLastGoodSnapshotAndSlowsDown() async throws {
    let snap = try fixture()
    // Успешный ответ, потом сплошные ошибки движка.
    let answers = Answers([snap, nil, nil, nil, nil])
    var shown: ActiveSnapshot?
    let poller = ActiveTasksPoller(interval: 10, fetch: { await answers.next() }, apply: { shown = $0 })
    await poller.refreshNow()
    #expect(shown == snap)
    for _ in 0..<4 { await poller.refreshNow() }
    #expect(shown == snap)                    // ошибки не стирают последний хороший снимок
    #expect(poller.failures == 4)
    #expect(poller.failures >= ActiveTasksPoller.slowAfterFailures)
    #expect(poller.fetchCount == 5)
}

@MainActor @Test func bridgePollsOnlyWhilePanelIsVisible() {
    let bridge = DiskCareBridge()
    #expect(!bridge.isPollingActiveTasks)
    bridge.setActiveTasksVisible(true)
    #expect(bridge.isPollingActiveTasks)
    bridge.setActiveTasksVisible(false)
    #expect(!bridge.isPollingActiveTasks)
}
