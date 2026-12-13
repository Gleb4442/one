import SwiftUI

/// «Обзор диска»: куда ушло место (пять слоёв по цене удаления), сборки агентов,
/// сколько ещё сборок потянет Mac и своп. Ответ на «куда делось место и что с этим сделать».
struct OverviewView: View {
    @ObservedObject var monitor: DiskMonitor
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var scheme

    private var care: DiskCareBridge { monitor.care }
    private var layers: DiskLayers? { care.status?.layers?.value }
    private var capacity: BuildCapacity? { care.status?.build_capacity?.value }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            whereCard
            if let builds = layers?.layers.first(where: { $0.id == "agent_builds" }),
               let places = builds.places, !places.isEmpty {
                buildsCard(builds, places: places)
            }
            HStack(alignment: .top, spacing: 14) {
                capacityCard.frame(minWidth: 0, maxWidth: .infinity, alignment: .topLeading)
                memoryCard.frame(minWidth: 0, maxWidth: .infinity, alignment: .topLeading)
            }
            .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.bottom, 4)
    }

    // MARK: - Куда ушло место

    private var freeBytes: Int64 {
        layers?.free_bytes ?? care.status?.free_bytes ?? monitor.diskInfo.freeBytes
    }

    private var totalBytes: Int64 {
        layers?.total_bytes ?? care.status?.total_bytes ?? monitor.diskInfo.totalBytes
    }

    private var whereCard: some View {
        HStack(alignment: .center, spacing: 26) {
            OverviewDonut(segments: donutSegments, total: totalBytes, free: freeBytes)
                .frame(width: 168, height: 168)

            VStack(alignment: .leading, spacing: 2) {
                Text(L("Куда ушло место"))
                    .font(.system(size: 20, weight: .bold))
                    .padding(.bottom, 8)
                if let layers {
                    ForEach(layers.layers) { layer in
                        layerRow(layer)
                    }
                } else {
                    Text(L("Считаю, где лежит место — это займёт около минуты."))
                        .font(.system(size: 12.5))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(20)
        .pulseSurface(radius: 20)
    }

    private var donutSegments: [OverviewDonut.Segment] {
        (layers?.layers ?? []).map { .init(id: $0.id, bytes: $0.bytes, color: Self.color(for: $0.id, scheme: scheme)) }
    }

    private func layerRow(_ layer: DiskLayers.Layer) -> some View {
        let actionable = layer.id == "agent_builds"
        return HStack(spacing: 12) {
            RoundedRectangle(cornerRadius: 3.5, style: .continuous)
                .fill(Self.color(for: layer.id, scheme: scheme))
                .frame(width: 11, height: 11)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text(Self.title(for: layer))
                    .font(.system(size: 13, weight: .semibold))
                Text(Self.hint(for: layer.id))
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 8)
            Text(DiskCareBridge.bytes(layer.bytes))
                .font(.system(size: 13.5, weight: .bold))
                .monospacedDigit()
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(actionable ? Color.dpSignal.opacity(0.10) : Color.clear)
        )
        .accessibilityElement(children: .combine)
    }

    // MARK: - Сборки агентов

    private func buildsCard(_ layer: DiskLayers.Layer, places: [DiskLayers.Place]) -> some View {
        let shown = Array(places.prefix(5))
        let largest = max(shown.map(\.bytes).max() ?? 1, 1)
        let idle = places.filter { $0.state == "idle" }.reduce(Int64(0)) { $0 + $1.bytes }
        return VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline) {
                Text(L("Сборки агентов"))
                    .font(.system(size: 16, weight: .bold))
                Spacer(minLength: 8)
                Text(L("\(DiskCareBridge.bytes(layer.bytes)) в \(places.count) местах"))
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
            }
            VStack(alignment: .leading, spacing: 12) {
                ForEach(shown) { place in
                    placeRow(place, largest: largest)
                }
            }
            HStack {
                Spacer(minLength: 0)
                if idle > 0 {
                    Button(L("Освободить \(DiskCareBridge.bytes(idle))")) {
                        care.spaceChecklistOpen = true
                    }
                    .buttonStyle(PulseButtonStyle(prominent: true, height: 32, expand: false))
                    .help(L("Покажем список. Удаляются только сборки, где никто не работает; код остаётся."))
                } else {
                    Text(L("Простаивающих сборок нет"))
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .padding(20)
        .pulseSurface(radius: 20)
    }

    private func placeRow(_ place: DiskLayers.Place, largest: Int64) -> some View {
        let idle = place.state == "idle"
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Text(place.label)
                    .font(.system(size: 13, weight: .semibold))
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 8)
                if let chip = Self.stateChip(place) {
                    Text(chip)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(place.state == "building" ? .dpOnInk : (idle ? .dpSignal : .primary))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 3)
                        .background(Capsule(style: .continuous).fill(
                            place.state == "building" ? Color.dpInk
                                : (idle ? Color.dpSignal.opacity(0.14) : Color.primary.opacity(0.07))))
                }
                Text(DiskCareBridge.bytes(place.bytes))
                    .font(.system(size: 13, weight: .bold))
                    .monospacedDigit()
                    .frame(minWidth: 60, alignment: .trailing)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.06))
                    Capsule()
                        .fill(idle ? Color.dpSignal : Color.primary.opacity(place.state == "building" ? 0.75 : 0.4))
                        .frame(width: max(6, geo.size.width * CGFloat(place.bytes) / CGFloat(largest)))
                }
            }
            .frame(height: 6)
            .accessibilityHidden(true)
            if idle {
                Text(place.unpushed.map { $0 > 0 ? L("\($0) коммитов не выгружено · код останется") : L("Код останется") }
                     ?? L("Код останется"))
                    .font(.system(size: 11.5))
                    .foregroundColor(.dpSignal)
            }
        }
        .padding(idle ? 12 : 0)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(idle ? Color.dpSignal.opacity(0.07) : Color.clear)
        )
        .padding(.horizontal, idle ? -12 : 0)
        .accessibilityElement(children: .combine)
    }

    // MARK: - Что потянет Mac

    private var capacityCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("Что потянет Mac"))
                .font(.system(size: 16, weight: .bold))
            if let capacity {
                let above = max(0, capacity.free_bytes - capacity.floor_bytes)
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("\(capacity.fits)")
                        .font(.system(size: 40, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .contentTransition(.numericText())
                        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: capacity.fits)
                    Text(L("ещё сборок Xcode поместится"))
                        .font(.system(size: 12.5, weight: .medium))
                        .fixedSize(horizontal: false, vertical: true)
                }
                GeometryReader { geo in
                    let total = max(capacity.free_bytes, 1)
                    let floorWidth = geo.size.width * CGFloat(min(capacity.floor_bytes, total)) / CGFloat(total)
                    HStack(spacing: 3) {
                        Capsule().fill(Color.primary.opacity(0.12)).frame(width: max(4, floorWidth - 3))
                        Capsule().fill(Color.dpInk)
                    }
                }
                .frame(height: 9)
                .accessibilityHidden(true)
                HStack {
                    Text(L("запас \(DiskCareBridge.bytes(capacity.floor_bytes))"))
                    Spacer(minLength: 6)
                    Text(L("сверх \(DiskCareBridge.bytes(above))"))
                }
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
                .monospacedDigit()
                Text(capacityNote(capacity))
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text(L("Появится, когда движок обновит статус."))
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
            }
        }
        .padding(18)
        .frame(maxHeight: .infinity, alignment: .topLeading)
        .pulseSurface(radius: 20)
    }

    private func capacityNote(_ capacity: BuildCapacity) -> String {
        let need = L("Сборке нужно ~\(DiskCareBridge.bytes(capacity.need_bytes)).")
        guard let queued = capacity.queued, queued > 0 else { return need }
        return need + " " + L("В очереди: \(queued).")
    }

    // MARK: - Память

    private var memoryCard: some View {
        let memory = care.status?.memory
        let used = memory?.swap_used_bytes ?? care.status?.activity.swap_used_bytes ?? 0
        let total = max(memory?.swap_total_bytes ?? used, 1)
        let top = memory?.top?.first
        return VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text(L("Память"))
                    .font(.system(size: 16, weight: .bold))
                Spacer(minLength: 6)
                if let ram = memory?.total_bytes {
                    Text(DiskCareBridge.bytes(ram))
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
            }
            HStack {
                Text(L("Своп на диске"))
                    .font(.system(size: 12.5))
                Spacer(minLength: 6)
                Text(DiskCareBridge.bytes(used) + " / " + DiskCareBridge.bytes(total))
                    .font(.system(size: 12.5, weight: .bold))
                    .foregroundColor(memory?.needsAttention == true ? .dpSignal : .primary)
                    .monospacedDigit()
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.06))
                    Capsule()
                        .fill(memory?.needsAttention == true ? Color.dpSignal : Color.primary.opacity(0.55))
                        .frame(width: max(6, geo.size.width * min(1, CGFloat(used) / CGFloat(total))))
                }
            }
            .frame(height: 9)
            .accessibilityHidden(true)
            if let top {
                Text(L("Больше всех: \(top.name) \(DiskCareBridge.bytes(top.bytes))"))
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
        .padding(18)
        .frame(maxHeight: .infinity, alignment: .topLeading)
        .pulseSurface(radius: 20)
    }

    // MARK: - Подписи и цвета слоёв

    static func title(for layer: DiskLayers.Layer) -> String {
        switch layer.id {
        case "agent_builds": return L("Сборки агентов")
        case "shared_caches": return L("Общие кэши пакетов")
        case "worktrees":
            if let count = layer.count { return L("Рабочие копии · \(count)") }
            return L("Рабочие копии")
        case "data": return L("Данные агентов и программ")
        case "environment": return L("Окружение")
        default: return layer.id
        }
    }

    static func hint(for id: String) -> String {
        switch id {
        case "agent_builds": return L("Пересоберутся сами")
        case "shared_caches": return L("Не чистить")
        case "worktrees": return L("Решаешь ты")
        case "data": return L("Только ты")
        case "environment": return L("Система и программы")
        default: return ""
        }
    }

    static func color(for id: String, scheme: ColorScheme) -> Color {
        let dark = scheme == .dark
        switch id {
        case "agent_builds": return .dpSignal
        case "shared_caches": return Color.primary.opacity(dark ? 0.85 : 0.78)
        case "worktrees": return Color.primary.opacity(dark ? 0.6 : 0.55)
        case "data": return Color.primary.opacity(dark ? 0.4 : 0.34)
        default: return Color.primary.opacity(dark ? 0.22 : 0.16)
        }
    }

    static func stateChip(_ place: DiskLayers.Place) -> String? {
        switch place.state {
        case "building": return L("Собирается")
        case "queued": return L("В очереди")
        case "live": return L("Работает")
        case "idle":
            guard let s = place.idle_s, s >= 3600 else { return L("Простаивает") }
            let hours = Int(s / 3600)
            return hours >= 48 ? L("Простаивает \(hours / 24) дн.") : L("Простаивает \(hours) ч")
        default: return nil
        }
    }
}

/// Кольцо диска: слои по часовой стрелке от двенадцати, свободное место — бледный хвост.
struct OverviewDonut: View {
    struct Segment: Identifiable {
        let id: String
        let bytes: Int64
        let color: Color
    }

    let segments: [Segment]
    let total: Int64
    let free: Int64
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let sum = Double(max(total, 1))
        let gap = segments.isEmpty ? 0 : 0.006
        var start = 0.0
        let arcs: [(Segment, Double, Double)] = segments.map { seg in
            let len = Double(seg.bytes) / sum
            defer { start += len }
            return (seg, start, start + max(0, len - gap))
        }
        return ZStack {
            Circle()
                .stroke(Color.primary.opacity(0.07), lineWidth: 18)
            ForEach(arcs, id: \.0.id) { seg, from, to in
                Circle()
                    .trim(from: from, to: to)
                    .stroke(seg.color, style: StrokeStyle(lineWidth: 18, lineCap: .butt))
                    .rotationEffect(.degrees(-90))
            }
            VStack(spacing: 2) {
                Text(DiskCareBridge.bytes(free))
                    .font(.system(size: 26, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .contentTransition(.numericText())
                    .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: free)
                Text(L("свободно"))
                    .font(.system(size: 12, weight: .semibold))
                Text(L("из \(DiskCareBridge.bytes(total))"))
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            }
        }
        .padding(9)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(L("Свободно \(DiskCareBridge.bytes(free)) из \(DiskCareBridge.bytes(total))"))
    }
}
