import SwiftUI

/// «Что удалить» — одно окно всех способов освободить место прямо сейчас (`space-options`).
/// Строки с галочками: что это, размер, что пропадёт и как вернётся. Одна кнопка исполняет
/// отмеченное (`space-apply`); движок перепроверяет каждую строку и отвечает по каждой.
/// Сам вид ничего не удаляет: всё через DiskCareBridge. Тексты строк пишет движок по-русски.
struct SpaceChecklistSheet: View {
    @ObservedObject var care: DiskCareBridge
    var onClose: () -> Void
    var framed = true
    @State private var picked: Set<String> = []
    @State private var hoveredID: String? = nil

    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var phaseKey: String {
        if care.isApplyingSpace { return "applying" }
        if care.isLoadingSpace && care.spaceOptions == nil && care.spaceError == nil { return "searching" }
        if care.spaceReport != nil { return "report" }
        if let options = care.spaceOptions { return options.items.isEmpty ? "empty" : "options" }
        if care.spaceError != nil { return "error" }
        return "searching"
    }

    var body: some View {
        Group {
            if care.isApplyingSpace {
                applyingView
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else if care.isLoadingSpace && care.spaceOptions == nil && care.spaceError == nil {
                searchingView
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else if let report = care.spaceReport {
                reportView(report)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else if let options = care.spaceOptions {
                if options.items.isEmpty {
                    emptyOptionsView(options)
                        .transition(.opacity.combined(with: .scale(scale: 0.98)))
                } else {
                    optionsView(options)
                        .transition(.opacity.combined(with: .scale(scale: 0.98)))
                }
            } else if let error = care.spaceError {
                errorView(error)
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            } else {
                searchingView
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            }
        }
        .padding(16)
        .frame(width: sheetWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(framed ? Color.dpSheet : Color.dpSurface)
        )
        .shadow(color: Color.black.opacity(framed ? (scheme == .dark ? 0.35 : 0.12) : 0), radius: 14, y: 4)
        .animation(PulseMotion.snappy(reduceMotion: reduceMotion), value: phaseKey)
        .onAppear { picked = []; care.loadSpaceOptions() }   // список живёт 10 мин — всегда свежий
        .onChange(of: care.spaceOptions) { _, _ in picked = [] }
    }

    private var sheetWidth: CGFloat { 400 }

    private var searchingView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color.primary.opacity(0.055))
                        .frame(width: 36, height: 36)
                    PulseActivityIndicator(size: 20)
                }
                Text(L("Ищу, что можно освободить…"))
                    .font(.system(size: 13, weight: .semibold))
                Spacer(minLength: 4)
            }
            PulseSweepBar(height: 3)
            HStack {
                Spacer()
                Button(L("Отмена"), action: onClose)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                    .keyboardShortcut(.cancelAction)
            }
        }
    }

    private var applyingView: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color.primary.opacity(0.055))
                        .frame(width: 36, height: 36)
                    PulseActivityIndicator(size: 20)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(L("Проверяю ещё раз и освобождаю…"))
                        .font(.system(size: 13, weight: .semibold))
                    if pickedBytes > 0 {
                        Text(DecisionCard.size(pickedBytes))
                            .font(.system(size: 11.5))
                            .foregroundColor(.secondary)
                            .monospacedDigit()
                    }
                }
                Spacer(minLength: 0)
            }
            PulseSweepBar(height: 3)
        }
    }

    private func errorView(_ error: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 14))
                    .foregroundColor(.dpSignal)
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11.5))
                    .foregroundColor(.primary.opacity(0.9))
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(L("Понятно"), action: onClose)
                .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                .keyboardShortcut(.defaultAction)
        }
    }

    private func emptyOptionsView(_ options: SpaceOptions) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 14))
                    .foregroundColor(.primary)
                    .padding(.top, 1)
                Text(L("Удалять сейчас нечего: всё найденное занято работой или свежее."))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundColor(.primary.opacity(0.9))
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let error = care.spaceError {
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11))
                    .foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(L("Понятно"), action: onClose)
                .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                .keyboardShortcut(.defaultAction)
        }
    }

    private func reportView(_ report: SpaceApplyReport) -> some View {
        VStack(alignment: .leading, spacing: 11) {
            HStack(spacing: 8) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 15))
                    .foregroundColor(.primary)
                Text(L("Очистка"))
                    .font(.system(size: 14.5, weight: .semibold))
                Spacer(minLength: 0)
            }
            PulseCappedScroll(height: 260) { results(report) }
            if let error = care.spaceError {
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11))
                    .foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button(L("Готово"), action: onClose)
                .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
                .keyboardShortcut(.defaultAction)
        }
    }

    private func optionsView(_ options: SpaceOptions) -> some View {
        VStack(alignment: .leading, spacing: 11) {
            header(options)
            if let clean = care.status?.last_clean,
               ["watch", "scheduled", "hook", "crisis"].contains(clean.trigger),
               (clean.freed_df ?? clean.freed_estimate ?? 0) > 0 {
                Label(L("Последняя: \(DiskCareCard.time(clean.ts)), \(DiskCareCard.trigger(clean.trigger))")
                      + " — " + EnginePresentation.cleanResult(clean), systemImage: "checkmark.circle")
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
            }
            list(options)
            if let error = care.spaceError {
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11))
                    .foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            }
            footerButtons
        }
    }

    private func header(_ options: SpaceOptions) -> some View {
        HStack(alignment: .top, spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.dpRaised)
                    .frame(width: 28, height: 28)
                Image(systemName: "checklist")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.primary)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(L("Что удалить"))
                    .font(.system(size: 14.5, weight: .semibold))
                if !options.header.isEmpty {
                    Text(options.header)
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 0)
            if care.isLoadingSpace {
                PulseActivityIndicator(size: 16)
            }
        }
    }

    private func list(_ options: SpaceOptions) -> some View {
        PulseCappedScroll(height: 280) {
            VStack(alignment: .leading, spacing: 6) {
                group(L("Потребуется пересборка или загрузка"), icon: "arrow.clockwise",
                      items: options.items.filter { ["rebuild", "redownload"].contains($0.safety) })
                group(L("Требуется ваше разрешение"), icon: "exclamationmark.shield",
                      items: options.items.filter { !["rebuild", "redownload", "pause"].contains($0.safety) })
                group(L("Пауза сборок"), icon: "pause.circle",
                      items: options.items.filter { $0.safety == "pause" })

                if let footer = options.footer {
                    Label(footer, systemImage: "lock.shield")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .textSelection(.enabled)
                }
                ForEach(Array((options.manual ?? []).enumerated()), id: \.offset) { _, line in
                    Text(line)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private func group(_ title: String, icon: String, items: [SpaceOptions.Item]) -> some View {
        if !items.isEmpty {
            Label(title, systemImage: icon)
                .font(.system(size: 11, weight: .semibold))
                .accessibilityAddTraits(.isHeader)
                .padding(.top, 4)
            ForEach(items) { item in row(item) }
        }
    }

    private func row(_ item: SpaceOptions.Item) -> some View {
        let on = picked.contains(item.id)
        let hovered = hoveredID == item.id
        return Button {
            withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) {
                if on { picked.remove(item.id) } else { picked.insert(item.id) }
            }
        } label: {
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: on ? "checkmark.square.fill" : "square")
                    .font(.system(size: 14))
                    .foregroundColor(on ? .dpInk : .secondary)
                    .padding(.top, 1)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: Self.icon(item.safety))
                            .font(.system(size: 9.5))
                            .foregroundColor(.secondary)
                        Text(item.title)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundColor(.primary)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 4)
                        if item.bytes > 0 {
                            Text(DecisionCard.size(item.bytes))
                                .font(.system(size: 11, weight: .semibold, design: .rounded))
                                .foregroundColor(.primary)
                                .monospacedDigit()
                        }
                    }
                    Text(item.explain)
                        .font(.system(size: 10.5))
                        .foregroundColor(.primary.opacity(0.8))
                        .fixedSize(horizontal: false, vertical: true)
                    Text(item.lost)
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(9)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.dpRaised.opacity(on ? 0.9 : hovered ? 0.68 : 0.48))
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hovered)
            .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: on)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHovered in hoveredID = isHovered ? item.id : (hoveredID == item.id ? nil : hoveredID) }
        .accessibilityAddTraits(on ? .isSelected : [])
        .disabled(care.isApplyingSpace || care.isLoadingSpace)
    }

    private func results(_ report: SpaceApplyReport) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(report.results) { r in
                HStack(alignment: .top, spacing: 7) {
                    Image(systemName: r.ok ? "checkmark.circle.fill" : "xmark.circle")
                        .font(.system(size: 11))
                        .foregroundColor(r.ok ? .primary : .dpSignal)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(r.title + (r.ok && r.freed > 0 ? " — " + L("освобождено \(DecisionCard.size(r.freed))") : ""))
                            .font(.system(size: 11.5, weight: .medium))
                            .fixedSize(horizontal: false, vertical: true)
                        if let why = r.reason {
                            Text(localizedDiagnostic(why))
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
            if let before = report.free_before, let after = report.free_after {
                Text(L("Свободно было \(DecisionCard.size(before)), стало \(DecisionCard.size(after))."))
                    .font(.system(size: 11, weight: .semibold))
                    .padding(.top, 2)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.dpRaised.opacity(0.55))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var pickedBytes: Int64 {
        (care.spaceOptions?.items ?? []).filter { picked.contains($0.id) }.reduce(0) { $0 + $1.bytes }
    }

    private var footerButtons: some View {
        HStack(spacing: 10) {
            Button(L("Отмена"), action: onClose)
                .buttonStyle(PulseButtonStyle(prominent: false, height: 30, expand: false))
                .keyboardShortcut(.cancelAction)
            Button {
                care.applySpace(ids: (care.spaceOptions?.items ?? []).map(\.id).filter { picked.contains($0) })
            } label: {
                Text(pickedBytes > 0
                     ? L("Освободить выбранное (\(DecisionCard.size(pickedBytes)))")
                     : L("Освободить выбранное"))
                    .contentTransition(.numericText())
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
            .keyboardShortcut(.defaultAction)
            .disabled(picked.isEmpty || care.isLoadingSpace)
            .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: pickedBytes)
        }
    }

    static func icon(_ safety: String) -> String {
        switch safety {
        case "pause": return "pause.circle"
        case "redownload": return "arrow.down.circle"
        case "rebuild": return "hammer"
        case "gone": return "trash"
        default: return "questionmark.folder"
        }
    }
}
