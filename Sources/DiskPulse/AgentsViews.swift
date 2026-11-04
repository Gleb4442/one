import SwiftUI

/// Подсказка в панели: подключить агента к менеджеру ресурсов (ARM) или одобрить
/// хуки в Codex. Показывается каждому пользователю Mac отдельно (его ~/.claude,
/// ~/.codex и его настройки DiskPulse); «Не сейчас» больше не показывает её.
struct AgentsBanner: View {
    @ObservedObject var care: DiskCareBridge
    @AppStorage("agents.dismissed") private var dismissedRaw = ""

    private var dismissed: Set<String> { Set(dismissedRaw.split(separator: ",").map(String.init)) }

    var body: some View {
        if let advice = AgentsAdvice.next(care.agents, dismissed: dismissed) {
            content(advice)
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .pulseSurface()
                .transition(.opacity.combined(with: .move(edge: .top)))
        }
    }

    @ViewBuilder
    private func content(_ advice: AgentsAdvice) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 7) {
                Image(systemName: "cpu").font(.system(size: 12, weight: .semibold))
                Text(title(advice)).font(.system(size: 12, weight: .semibold)).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(detail(advice))
                .font(.system(size: 10.5)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                switch advice {
                case .connect(let name), .reconnect(let name):
                    Button(L("Подключить")) { care.setAgent(name, connected: true) }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 26, expand: false))
                    Button(L("Не сейчас")) { dismiss(advice) }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                case .approveCodex:
                    Button(L("Понятно")) { dismiss(advice) }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 26, expand: false))
                }
            }
        }
    }

    private func title(_ advice: AgentsAdvice) -> String {
        switch advice {
        case .connect(let name): return L("Подключить \(AgentsStatus.displayName(name)) к менеджеру ресурсов?")
        case .reconnect(let name): return L("\(AgentsStatus.displayName(name)): подключите DiskPulse заново")
        case .approveCodex: return L("Codex: осталось одобрить хуки DiskPulse")
        }
    }

    private func detail(_ advice: AgentsAdvice) -> String {
        switch advice {
        case .connect:
            return L("Тяжёлые сборки и тесты агента будут ждать в очереди, когда Mac перегружен, а не тормозить всё. Разрешения агента не меняются; отключить можно в настройках.")
        case .reconnect:
            return L("DiskPulse переехал, и хуки агента указывают на старое место. Без этого агент работает как раньше.")
        case .approveCodex:
            return L("Откройте Codex, введите /hooks и отметьте хуки DiskPulse как доверенные. Пока они не одобрены, Codex работает как раньше.")
        }
    }

    private func dismiss(_ advice: AgentsAdvice) {
        dismissedRaw = (dismissed.union([advice.key])).sorted().joined(separator: ",")
    }
}

/// Группа «Агенты» в настройках: статус и кнопка для каждого агента.
struct AgentsSettingsRows: View {
    @ObservedObject var care: DiskCareBridge

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(L("Балансировка фоновых очередей и сборок"))
                .font(.system(size: 10.5)).foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(AgentsStatus.names, id: \.self) { name in
                row(name)
            }
        }
    }

    @ViewBuilder
    private func row(_ name: String) -> some View {
        let agent = care.agents?.agent(name)
        HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(AgentsStatus.displayName(name)).font(.system(size: 12, weight: .medium))
                StatusChip(text: state(agent), attention: agent?.needs_approval == true || agent?.path_ok == false || agent?.complete == false)
            }
            Spacer()
            if let agent, agent.present {
                if agent.connected && agent.path_ok && agent.complete != false {
                    Button(L("Отключить")) { care.setAgent(name, connected: false) }
                        .buttonStyle(PulseButtonStyle(prominent: false, height: 24, expand: false))
                } else {
                    Button(L("Подключить")) { care.setAgent(name, connected: true) }
                        .buttonStyle(PulseButtonStyle(prominent: true, height: 24, expand: false))
                }
            }
        }
    }

    private func state(_ agent: AgentsStatus.Agent?) -> String {
        guard let agent else { return "…" }
        if agent.error != nil { return L("Не удалось прочитать настройки хуков") }
        if !agent.present { return L("Не установлен") }
        if !agent.connected { return L("Не подключён") }
        if !agent.path_ok { return L("Путь к DiskPulse изменился — подключите заново") }
        if agent.complete == false { return L("Подключены не все хуки") }
        if agent.needs_approval { return L("Ждёт одобрения в Codex (/hooks)") }
        if let lastSeen = agent.last_seen {
            let date = Date(timeIntervalSince1970: lastSeen)
            let relative = date.formatted(.relative(presentation: .named)
                .locale(Locale(identifier: InterfaceLanguage.current.rawValue)))
            return L("Последний вызов хука: \(relative)")
        }
        return L("Подключён, ждёт первой команды")
    }
}
