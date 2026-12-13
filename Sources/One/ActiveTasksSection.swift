import SwiftUI
import AppKit

/// «Сейчас пишут на диск»: до трёх задач, которые больше всех занимают диск прямо сейчас
/// (сборки, тесты, рендеры, сессии агентов). Строка — значок вида, кто это, что это,
/// сколько занимает и живая отметка справа. Наведение — одна круглая кнопка паузы/продолжения,
/// контекстное меню — то, что движок разрешает сейчас. Задач нет — раздела нет.
/// Все действия идут через DiskCareBridge.taskAction → `arm.py task … --by human`.
struct ActiveTasksSection: View {
    @ObservedObject var care: DiskCareBridge
    /// Только для снимков вида: строка с этим id нарисована как под курсором.
    var previewHoverID: String? = nil
    /// Только для снимков вида: ImageRenderer не рисует содержимое ScrollView,
    /// поэтому развёрнутый список в снимке выкладывается целиком, без прокрутки.
    var previewUnclipped = false
    @State private var expanded: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    static let rowHeight: CGFloat = 40
    static let rowSpacing: CGFloat = 2
    /// Высота списка не больше трёх строк: развёрнутый список прокручивается в ней же,
    /// и панель не растёт.
    static var listHeight: CGFloat {
        CGFloat(ActiveTasksLayout.visibleLimit) * rowHeight
            + CGFloat(ActiveTasksLayout.visibleLimit - 1) * rowSpacing
    }

    init(care: DiskCareBridge, initiallyExpanded: Bool = false, previewHoverID: String? = nil,
         previewUnclipped: Bool = false) {
        self.care = care
        self.previewHoverID = previewHoverID
        self.previewUnclipped = previewUnclipped
        self._expanded = State(initialValue: initiallyExpanded)
    }

    var body: some View {
        if let snapshot = care.activeTasks, ActiveTasksLayout.shows(snapshot) {
            let rows = ActiveTasksLayout.visible(snapshot, expanded: expanded)
            VStack(alignment: .leading, spacing: 5) {
                header(snapshot)
                Group {
                    if previewUnclipped {
                        rowList(rows)
                    } else {
                        PulseCappedScroll(height: Self.listHeight) { rowList(rows) }
                            .scrollIndicators(.never)
                            .pulseSoftTopEdge()
                    }
                }
                .padding(3)
                .pulseSurface(radius: 16)
                footer(snapshot)
            }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: rows.map(\.id))
            .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: expanded)
            .accessibilityElement(children: .contain)
            .accessibilityLabel(L("Сейчас пишут на диск"))
        }
    }

    private func rowList(_ rows: [ActiveTask]) -> some View {
        VStack(spacing: Self.rowSpacing) {
            ForEach(rows) { task in
                ActiveTaskRow(task: task,
                              busy: care.activeTaskBusy.contains(task.id),
                              forceHover: previewHoverID == task.id,
                              onAction: { care.taskAction($0, id: task.id) })
                    .transition(.opacity)
            }
        }
    }

    private func header(_ snapshot: ActiveSnapshot) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(L("Сейчас пишут на диск"))
                .font(.system(size: 11, weight: .semibold))
                .foregroundColor(.secondary)
            Spacer(minLength: 8)
            if let bps = snapshot.disk_write_bps, bps >= 1_000_000, bps < 1e15 {
                Text(L("\(DiskCareBridge.bytes(Int64(bps)))/с"))
                    .font(.system(size: 10.5, weight: .medium, design: .rounded))
                    .monospacedDigit()
                    .foregroundColor(.secondary)
                    .contentTransition(.numericText())
                    .help(L("Запись на диск всего Mac сейчас"))
            }
        }
        .padding(.horizontal, 8)
    }

    /// «ещё N» ↔ «Свернуть» на одном месте: высота раздела от этого не меняется.
    @ViewBuilder
    private func footer(_ snapshot: ActiveSnapshot) -> some View {
        let more = ActiveTasksLayout.moreCount(snapshot, expanded: expanded)
        if ActiveTasksLayout.canExpand(snapshot) {
            Button {
                expanded.toggle()
            } label: {
                HStack(spacing: 4) {
                    Text(expanded ? L("Свернуть") : L("ещё \(more)"))
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8, weight: .semibold))
                        .rotationEffect(.degrees(expanded ? 180 : 0))
                }
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(.secondary)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .padding(.horizontal, 8)
        } else if more > 0 {
            Text(L("ещё \(more)"))
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(.secondary)
                .padding(.horizontal, 8)
        }
    }
}

/// Одна задача. Ширина правой части постоянна: кнопка при наведении встаёт на место отметки,
/// и строка не сдвигается.
struct ActiveTaskRow: View {
    let task: ActiveTask
    var busy: Bool
    var forceHover = false
    var onAction: (ActiveTaskAction) -> Void
    @State private var hover = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let hovered = hover || forceHover
        let primary = ActiveTasksLayout.primaryAction(task)
        let menu = ActiveTasksLayout.menuActions(task)
        let secondary = ActiveTasksLayout.secondaryLine(task)
        HStack(spacing: 10) {
            kindIcon
            VStack(alignment: .leading, spacing: 1) {
                Text(ActiveTasksLayout.titleLine(task))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundColor(task.isPaused ? .primary.opacity(0.62) : .primary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(secondary)
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .help([ActiveTasksLayout.titleLine(task), secondary].filter { !$0.isEmpty }.joined(separator: "\n"))
            Spacer(minLength: 6)
            if let bytes = task.shownBytes {
                Text(DiskCareBridge.bytes(bytes))
                    .font(.system(size: 11.5, weight: .medium, design: .rounded))
                    .monospacedDigit()
                    .foregroundColor(task.isPaused ? .secondary : .primary.opacity(0.85))
                    .contentTransition(.numericText())
                    .fixedSize()
            }
            ZStack {
                if hovered, !busy, let primary {
                    Button { onAction(primary) } label: { Image(systemName: primary.symbol) }
                        .buttonStyle(ActiveRoundButtonStyle())
                        .pulseHelp(primary.title)
                        .transition(.opacity)
                } else {
                    ActiveTaskMark(task: task)
                        .transition(.opacity)
                }
            }
            .frame(width: 22, height: 22)
        }
        .padding(.horizontal, 5)
        .frame(height: ActiveTasksSection.rowHeight)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.primary.opacity(hovered ? 0.05 : 0))
        )
        .pulseShimmer(busy)
        .contentShape(Rectangle())
        .onHover { hover = $0 }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: hover)
        .contextMenu {
            ForEach(menu, id: \.self) { action in
                Button { onAction(action) } label: { Label(action.title, systemImage: action.symbol) }
            }
        }
        .disabled(busy)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(ActiveTasksLayout.accessibilityLabel(task))
        .accessibilityActions {
            ForEach(menu, id: \.self) { action in
                Button(action.title) { onAction(action) }
            }
        }
    }

    /// Мягкая скруглённая плитка со знаком вида задачи.
    private var kindIcon: some View {
        RoundedRectangle(cornerRadius: 8, style: .continuous)
            .fill(Color.primary.opacity(0.06))
            .frame(width: 26, height: 26)
            .overlay {
                if task.kind == "session" {
                    PulseSparkles(size: 12)
                } else {
                    Image(systemName: ActiveTasksLayout.symbol(task.kind))
                        .font(.system(size: 11.5, weight: .medium))
                }
            }
            .foregroundColor(.primary.opacity(task.isPaused ? 0.4 : 0.72))
            .accessibilityHidden(true)
    }
}

/// Живая отметка справа: три точки, пока идёт; кольцо, когда движок знает ход;
/// неподвижная пауза (тёплым — человеку стоит знать) и песочные часы в очереди.
/// «Уменьшить движение»: точки только мягко дышат, ничего не крутится.
struct ActiveTaskMark: View {
    let task: ActiveTask

    var body: some View {
        Group {
            if task.isPaused {
                Image(systemName: "pause.fill")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundColor(.dpSignal)
            } else if task.isQueued {
                Image(systemName: "hourglass")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundColor(.secondary)
            } else if let progress = task.progress {
                ActiveProgressRing(progress: progress)
                    .frame(width: 14, height: 14)
                    .help("\(Int((progress * 100).rounded())) %")
            } else {
                PulseActivityIndicator(size: 16)
            }
        }
        .accessibilityHidden(true)
    }
}

/// Определённый ход: тонкое кольцо чернилами по бледной дорожке, не вращается.
struct ActiveProgressRing: View {
    let progress: Double
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            Circle().stroke(Color.primary.opacity(0.12), lineWidth: 2)
            Circle()
                .trim(from: 0, to: max(0.02, min(1, progress)))
                .stroke(Color.dpInk, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                .rotationEffect(.degrees(-90))
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.4), value: progress)
    }
}

/// Круглая кнопка без рамки: лёгкий круг, знак чернилами.
struct ActiveRoundButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        RoundBody(configuration: configuration)
    }

    private struct RoundBody: View {
        let configuration: Configuration
        @State private var hover = false

        var body: some View {
            configuration.label
                .font(.system(size: 8.5, weight: .bold))
                .foregroundColor(.primary.opacity(0.85))
                .frame(width: 22, height: 22)
                .background(Circle().fill(Color.primary.opacity(configuration.isPressed ? 0.18 : hover ? 0.13 : 0.09)))
                .contentShape(Circle())
                .onHover { hover = $0 }
        }
    }
}
