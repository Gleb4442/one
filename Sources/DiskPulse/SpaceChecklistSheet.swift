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

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        Group {
            if care.isApplyingSpace {
                applyingView
            } else if care.isLoadingSpace && care.spaceOptions == nil && care.spaceError == nil {
                searchingView
            } else if let report = care.spaceReport {
                reportView(report)
            } else if let options = care.spaceOptions {
                if options.items.isEmpty {
                    emptyOptionsView(options)
                } else {
                    optionsView(options)
                }
            } else if let error = care.spaceError {
                errorView(error)
            } else {
                searchingView
            }
        }
        .padding(16)
        .frame(width: sheetWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(framed ? Color.dpSheet : Color.dpSurface)
        )
        .shadow(color: Color.black.opacity(framed ? (scheme == .dark ? 0.35 : 0.12) : 0), radius: 14, y: 4)
        .onAppear { picked = []; care.loadSpaceOptions() }   // список живёт 10 мин — всегда свежий
        .onChange(of: care.spaceOptions) { _, _ in picked = [] }
    }

    private var sheetWidth: CGFloat {
        if care.isApplyingSpace || (care.isLoadingSpace && care.spaceOptions == nil)
            || care.spaceOptions?.items.isEmpty == true || (care.spaceError != nil && care.spaceOptions == nil) {
            return 360
        }
        return 400
    }

    private var searchingView: some View {
        HStack(spacing: 10) {
            PulseActivityIndicator(size: 20)
            Text(L("Ищу, что можно освободить…"))
                .font(.system(size: 12.5, weight: .semibold))
                .pulseShimmer(true)
            Spacer(minLength: 6)
            Button(L("Отмена"), action: onClose)
                .buttonStyle(PulseButtonStyle(prominent: false, height: 28, expand: false))
                .keyboardShortcut(.cancelAction)
        }
    }

    private var applyingView: some View {
        HStack(spacing: 10) {
            PulseActivityIndicator(size: 20)
            VStack(alignment: .leading, spacing: 2) {
                Text(L("Проверяю ещё раз и освобождаю…"))
                    .font(.system(size: 12.5, weight: .semibold))
                    .pulseShimmer(true)
                if pickedBytes > 0 {
                    Text(DecisionCard.size(pickedBytes))
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .monospacedDigit()
                }
            }
            Spacer(minLength: 0)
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
            PulseCappedScroll(height: 300) { results(report) }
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
                ProgressView().controlSize(.mini)
            }
        }
    }

    private func list(_ options: SpaceOptions) -> some View {
        PulseCappedScroll(height: 320) {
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
        return Button {
            if on { picked.remove(item.id) } else { picked.insert(item.id) }
        } label: {
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: on ? "checkmark.square.fill" : "square")
                    .font(.system(size: 14))
                    .foregroundColor(on ? .primary : .secondary)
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
            .background(Color.dpRaised.opacity(on ? 0.85 : 0.5))
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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
            Button(pickedBytes > 0
                   ? L("Освободить выбранное (\(DecisionCard.size(pickedBytes)))")
                   : L("Освободить выбранное")) {
                care.applySpace(ids: (care.spaceOptions?.items ?? []).map(\.id).filter { picked.contains($0) })
            }
            .buttonStyle(PulseButtonStyle(prominent: true, height: 30, expand: true))
            .keyboardShortcut(.defaultAction)
            .disabled(picked.isEmpty || care.isLoadingSpace)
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
