import SwiftUI

/// Localized presentation of the engine's structured status. The engine contract stays unchanged.
enum EnginePresentation {
    static func headline(_ status: DiskCareStatus) -> String {
        if InterfaceLanguage.current == .russian { return status.headline }
        let free = DiskCareBridge.bytes(status.free_bytes ?? 0)
        let state: String
        switch status.level {
        case "critical": state = L("Критически мало места")
        case "refilling": state = L("Не успевает")
        case "low": state = L("Мало места")
        case "tight": state = L("Запас мал")
        default: state = L("Всё хорошо")
        }
        return L("Свободно") + " " + free + " · " + state
    }

    static func advice(_ status: DiskCareStatus, original: String) -> String {
        let a = status.activity
        if let m = status.memory, m.level == "critical" {
            return Self.memoryAdvice(m)
        }
        if ["low", "refilling", "critical"].contains(status.level),
           let at = status.attribution, let top = at.top.first {
            return L("За \(max(1, at.since_s / 60)) мин сильнее всего выросло: \(top.label) (+\(DiskCareBridge.bytes(top.delta_bytes))).")
        }
        // Открытые программы, сборки, симуляторы и сессии не советуем закрывать:
        // ими пользуются. Советуем то, что человек сам не найдёт.
        if let m = status.memory, m.level == "pressure" {
            return Self.memoryAdvice(m)
        }
        if let swap = a.swap_used_bytes, swap > 6 * 1_073_741_824 {
            return L("Своп: \(DiskCareBridge.bytes(swap)) на диске. Место под него освободит уборка кэшей — программы закрывать не нужно.")
        }
        if !a.orphans.isEmpty { return L("Проверьте фоновые процессы перед завершением.") }
        if ["low", "refilling", "critical"].contains(status.level) {
            return L("«Глубже…» найдёт скрытые кэши программ, старые логи и установщики.")
        }
        return L("Проверьте отчёт диска и текущие задачи.")
    }

    /// Строка памяти: по-русски — заголовок движка, на других языках — из полей секции.
    static func memoryHeadline(_ m: MemoryStatus, language: InterfaceLanguage = .current) -> String {
        if language == .russian { return m.headline }
        let state: String
        switch m.level {
        case "critical": state = L("критично", language: language)
        case "pressure": state = L("не хватает", language: language)
        case "tight": state = L("впритык", language: language)
        default: state = L("в порядке", language: language)
        }
        var text = L("Память: \(state)", language: language)
        if let swap = m.swap_used_bytes, swap > 0 {
            text += " · " + L("своп \(DiskCareBridge.bytes(swap))", language: language)
        }
        if let eta = m.eta_minutes, m.level != "critical" {
            text += " · " + L("до критики ~\(max(1, Int(eta.rounded()))) мин", language: language)
        }
        return text
    }

    // MARK: - Состояние диска для панели (один источник правды)

    /// Состояние диска для панели. Пока статус движка свежий, верим его уровню
    /// (он знает про сборки, сессии и темп); иначе — пороги приложения по свободному месту.
    struct DiskState: Equatable {
        enum Tone { case calm, attention }
        let title: String
        let tone: Tone
    }

    static func isFresh(_ status: DiskCareStatus?, now: Date = Date()) -> Bool {
        guard let status else { return false }
        return now.timeIntervalSince1970 - status.updated_epoch < 15 * 60
    }

    static func diskState(_ status: DiskCareStatus?, freeGB: Double, now: Date = Date()) -> DiskState {
        if isFresh(status, now: now), let level = status?.level {
            switch level {
            case "critical": return DiskState(title: L("Авария"), tone: .attention)
            case "refilling": return DiskState(title: L("Не успевает"), tone: .attention)
            case "low": return DiskState(title: L("Мало места"), tone: .attention)
            case "tight": return DiskState(title: L("Запас мал"), tone: .calm)
            case "ok": return DiskState(title: L("Всё хорошо"), tone: .calm)
            default: break
            }
        }
        if freeGB >= DiskThresholds.okGB { return DiskState(title: L("Места достаточно"), tone: .calm) }
        if freeGB >= DiskThresholds.criticalGB { return DiskState(title: L("Места мало"), tone: .calm) }
        return DiskState(title: L("Критически мало места"), tone: .attention)
    }

    /// Почему так и что поможет — одной фразой, без числа свободного места
    /// (его панель показывает крупно и свежее, чем статус движка).
    static func reason(_ status: DiskCareStatus?, now: Date = Date(), language: InterfaceLanguage = .current) -> String? {
        guard let status, isFresh(status, now: now) else { return nil }
        if language == .russian {
            // «Свободно 11.3 ГБ — мусора нет, …» → «Мусора нет, …»
            guard let dash = status.headline.range(of: " — ") else { return nil }
            let tail = status.headline[dash.upperBound...].trimmingCharacters(in: .whitespaces)
            guard let first = tail.first else { return nil }
            return first.uppercased() + tail.dropFirst()
        }
        switch status.level {
        case "critical": return L("Места почти нет: сборки и команды могут падать.", language: language)
        case "refilling": return L("Мусора нет — место занимает текущая работа.", language: language)
        case "low": return L("Места мало, автоуборка следит за диском.", language: language)
        case "tight": return L("Запас небольшой.", language: language)
        default: return nil
        }
    }

    /// «Свободное место: −1,2 ГБ/ч · до аварии ~3 ч». Мелкие колебания не показываем.
    static func trend(_ status: DiskCareStatus?, now: Date = Date()) -> String? {
        guard let status, isFresh(status, now: now),
              let r = status.rate_bytes_per_hour, abs(r) > 200_000_000 else { return nil }
        let speed = (r < 0 ? "−" : "+") + DiskCareBridge.bytes(abs(r))
        var text = L("Свободное место: \(speed)/ч")
        if r < 0, let eta = status.eta_hours_to_critical, eta < 24 {
            text += " · " + L("до аварии ~\(max(1, Int(eta.rounded()))) ч")
        }
        return text
    }

    /// Итог одной чистки для людей: «ничего не найдено» вместо «≈Zero KB».
    static func cleanResult(_ c: DiskCareStatus.Clean) -> String {
        let freed = c.freed_estimate ?? 0
        if (c.completed_items ?? (c.by_sweep?.isEmpty == false ? 1 : 0)) == 0 || freed <= 0 {
            return c.failed?.isEmpty == false ? L("не завершилась") : L("ничего не найдено")
        }
        return L("освобождено ≈\(DiskCareBridge.bytes(freed))")
    }

    /// Сколько последних чисток подряд ничего не нашли — сигнал, что кнопка сейчас не поможет.
    static func emptyCleanStreak(_ status: DiskCareStatus?) -> Int {
        guard let history = status?.history else { return 0 }
        var n = 0
        for c in history.reversed() {
            if (c.freed_estimate ?? 0) > 0 { break }
            n += 1
        }
        return n
    }

    private static func memoryAdvice(_ m: MemoryStatus) -> String {
        L("Память под давлением, своп: \(DiskCareBridge.bytes(m.swap_used_bytes ?? 0)). Освобождаю под него место на диске — программы закрывать не нужно.")
    }
}
