import Foundation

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
        if a.builds >= 2 { return L("Параллельных сборок: \(a.builds). Остановите ненужные.") }
        if a.booted_sims > 0 { return L("Запущенных симуляторов: \(a.booted_sims). Закройте ненужные.") }
        let sessions = max(a.live_jobs, a.claude_sessions ?? 0)
        if sessions >= 3 { return L("Сессий Claude: \(sessions). Дождитесь завершения или закройте часть.") }
        if let m = status.memory, m.level == "pressure" {
            return Self.memoryAdvice(m)
        }
        if let swap = a.swap_used_bytes, swap > 6 * 1_073_741_824 {
            return L("Своп: \(DiskCareBridge.bytes(swap)). Закройте тяжёлые приложения.")
        }
        if !a.orphans.isEmpty { return L("Проверьте фоновые процессы перед завершением.") }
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

    private static func memoryAdvice(_ m: MemoryStatus) -> String {
        L("Память под давлением, своп: \(DiskCareBridge.bytes(m.swap_used_bytes ?? 0)). Закройте ненужное, рабочие сессии не трогайте.")
    }
}
