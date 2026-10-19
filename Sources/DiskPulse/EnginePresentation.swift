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
        if a.builds >= 2 { return L("Параллельных сборок: \(a.builds). Остановите ненужные.") }
        if a.booted_sims > 0 { return L("Запущенных симуляторов: \(a.booted_sims). Закройте ненужные.") }
        let sessions = max(a.live_jobs, a.claude_sessions ?? 0)
        if sessions >= 3 { return L("Сессий Claude: \(sessions). Дождитесь завершения или закройте часть.") }
        if let m = status.memory, m.level == "warn" {
            return Self.memoryAdvice(m)
        }
        if let swap = a.swap_used_bytes, swap > 6 * 1_073_741_824 {
            return L("Своп: \(DiskCareBridge.bytes(swap)). Закройте тяжёлые приложения.")
        }
        if !a.orphans.isEmpty { return L("Проверьте фоновые процессы перед завершением.") }
        return L("Проверьте отчёт диска и текущие задачи.")
    }

    private static func memoryAdvice(_ m: DiskCareStatus.Memory) -> String {
        L("Память под давлением, своп: \(DiskCareBridge.bytes(m.swap_used_bytes ?? 0)). Закройте ненужное, рабочие сессии не трогайте.")
    }
}
