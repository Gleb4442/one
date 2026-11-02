import SwiftUI

/// «Что удалить» — одно окно всех способов освободить место прямо сейчас (`space-options`).
/// Строки с галочками: что это, размер, что пропадёт и как вернётся. Одна кнопка исполняет
/// отмеченное (`space-apply`); движок перепроверяет каждую строку и отвечает по каждой.
/// Сам вид ничего не удаляет: всё через DiskCareBridge. Тексты строк пишет движок по-русски.
struct SpaceChecklistSheet: View {
    @ObservedObject var care: DiskCareBridge
    var onClose: () -> Void
    @State private var picked: Set<String> = []

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if let report = care.spaceReport {
                results(report)
            } else if care.isLoadingSpace && care.spaceOptions == nil {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(L("Ищу, что можно освободить…"))
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                }
                .padding(.vertical, 6)
            } else if let options = care.spaceOptions {
                list(options)
            }
            if let error = care.spaceError {
                Text(localizedDiagnostic(error))
                    .font(.system(size: 11))
                    .foregroundColor(.dpSignal)
                    .fixedSize(horizontal: false, vertical: true)
            }
            footerButtons
        }
        .padding(18)
        .frame(width: 400)
        .background(RoundedRectangle(cornerRadius: 18, style: .continuous).fill(Color.dpSurface))
        .shadow(color: Color.black.opacity(scheme == .dark ? 0.35 : 0.12), radius: 14, y: 4)
        .onAppear { picked = []; care.loadSpaceOptions() }   // список живёт 10 мин — всегда свежий
        .onChange(of: care.spaceOptions) { _, options in
            // Новый список — старые отметки только там, где строка осталась.
            let ids = Set(options?.items.map(\.id) ?? [])
            picked = picked.intersection(ids)
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(Color.dpRaised)
                    .frame(width: 34, height: 34)
                Image(systemName: "checklist")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundColor(.primary)
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(L("Что удалить"))
                    .font(.system(size: 15, weight: .semibold))
                if let header = care.spaceOptions?.header, care.spaceReport == nil {
                    Text(header)
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 0)
            if care.isLoadingSpace && care.spaceOptions != nil {
                ProgressView().controlSize(.mini)
            }
        }
    }

    @ViewBuilder
    private func list(_ options: SpaceOptions) -> some View {
        if options.items.isEmpty {
            Text(L("Удалять сейчас нечего: всё найденное занято работой или свежее."))
                .font(.system(size: 11))
                .foregroundColor(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            ScrollView(.vertical, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(options.items) { item in row(item) }
                }
            }
            .frame(maxHeight: 340)
        }
        let notes = (options.manual ?? []) + (options.footer.map { [$0] } ?? [])
        if !notes.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Array(notes.enumerated()), id: \.offset) { _, line in
                    Text(line)
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .textSelection(.enabled)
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
        .disabled(care.isApplyingSpace)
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
            if care.spaceReport != nil {
                Button(L("Готово"), action: onClose)
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 32, expand: true))
                    .keyboardShortcut(.defaultAction)
            } else {
                Button(L("Отмена"), action: onClose)
                    .buttonStyle(PulseButtonStyle(prominent: false, height: 32, expand: false))
                    .keyboardShortcut(.cancelAction)
                Button {
                    care.applySpace(ids: (care.spaceOptions?.items ?? []).map(\.id).filter { picked.contains($0) })
                } label: {
                    HStack(spacing: 6) {
                        if care.isApplyingSpace { ProgressView().controlSize(.mini) }
                        Text(care.isApplyingSpace ? L("Проверяю ещё раз и освобождаю…")
                             : L("Освободить выбранное (\(DecisionCard.size(pickedBytes)))"))
                    }
                }
                .buttonStyle(PulseButtonStyle(prominent: true, height: 32, expand: true))
                .keyboardShortcut(.defaultAction)
                .disabled(picked.isEmpty || care.isApplyingSpace || care.isLoadingSpace)
            }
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
