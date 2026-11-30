import SwiftUI
import AppKit

/// Монохромная тема DiskPulse: серое окно, плиты светлее, акцент — почти белый
/// (в светлой теме — почти чёрный). Цвет один — приглушённый тёплый `dpSignal`,
/// и только точкой у статуса, который требует внимания.
extension Color {
    static let dpWindow  = dynamic(light: 0xF2F2F5, dark: 0x1A1A1C)
    static let dpSurface = dynamic(light: 0xFFFFFF, dark: 0x262629)
    /// Лист панели: один светлый слой вместо серого окна с плитами.
    static let dpSheet   = dynamic(light: 0xFCFCFD, dark: 0x1E1E20)
    static let dpRaised  = dynamic(light: 0xEAEAEF, dark: 0x343438)
    static let dpInk     = dynamic(light: 0x1A1A1C, dark: 0xF4F4F6)
    static let dpOnInk   = dynamic(light: 0xFFFFFF, dark: 0x1A1A1C)
    static let dpSignal  = dynamic(light: 0xC95232, dark: 0xE57E60)
    static let dpBorder  = Color.clear

    private static func dynamic(light: UInt32, dark: UInt32, lightAlpha: Double = 1.0, darkAlpha: Double = 1.0) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let hex = isDark ? dark : light
            let a = isDark ? darkAlpha : lightAlpha
            return NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
                           green: CGFloat((hex >> 8) & 0xFF) / 255,
                           blue: CGFloat(hex & 0xFF) / 255,
                           alpha: CGFloat(a))
        })
    }
}

/// Матовая безрамочная система: без Liquid Glass и стеклянных бликов.
enum PulseGlass {
    static let enabled = false
}

enum PulseMotion {
    static func snappy(reduceMotion: Bool) -> Animation? {
        reduceMotion ? .easeOut(duration: 0.12) : .spring(response: 0.28, dampingFraction: 0.88)
    }

    static func spring(reduceMotion: Bool) -> Animation? {
        reduceMotion ? nil : .spring(response: 0.32, dampingFraction: 0.88)
    }

    static func page(reduceMotion: Bool) -> Animation? {
        reduceMotion ? .easeOut(duration: 0.2) : .spring(response: 0.34, dampingFraction: 0.90)
    }

    static func smooth(reduceMotion: Bool) -> Animation? {
        reduceMotion ? nil : .easeOut(duration: 0.18)
    }

    static func hover(reduceMotion: Bool) -> Animation? {
        reduceMotion ? nil : .easeOut(duration: 0.12)
    }

    /// Плашка выбора скользит к нажатому: пружина с лёгким отскоком; при «Уменьшить движение» —
    /// короткий плавный сдвиг без отскока (маленький элемент внутри контрола, не весь экран).
    static func slide(reduceMotion: Bool) -> Animation {
        reduceMotion ? .easeInOut(duration: 0.22) : .spring(response: 0.38, dampingFraction: 0.78)
    }

    /// Смена содержимого раздела: подъём с проявлением; при «Уменьшить движение» — только проявление.
    static func reveal(reduceMotion: Bool) -> Animation {
        reduceMotion ? .easeOut(duration: 0.2) : .spring(response: 0.36, dampingFraction: 0.9)
    }
}

/// Однородный матовый фон окна без системного стекла.
struct PulseWindowGlass: View {
    var body: some View {
        Color.dpWindow
    }
}

struct VisualEffectView: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    let blendingMode: NSVisualEffectView.BlendingMode

    func makeNSView(context: Context) -> NSVisualEffectView {
        let visualEffectView = NSVisualEffectView()
        visualEffectView.material = material
        visualEffectView.blendingMode = blendingMode
        visualEffectView.state = .active
        return visualEffectView
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
    }
}

/// Мягкий округлый матовый блок без рамки, обводки и Liquid Glass.
extension View {
    func pulseSurface(radius: CGFloat = 14) -> some View {
        background(Color.dpSurface)
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
    }

    /// Блик, бегущий по элементу, пока идёт работа (кнопка «Чищу…», строка «Проверяю…»).
    /// При «Уменьшить движение» блик не бежит — элемент мягко дышит.
    func pulseShimmer(_ active: Bool, tint: Color = .primary) -> some View {
        modifier(PulseShimmer(active: active, tint: tint))
    }

    /// Мягкое затухание под закреплённой шапкой списка (macOS 26+).
    @ViewBuilder
    func pulseSoftTopEdge() -> some View {
        if #available(macOS 26.0, *) {
            scrollEdgeEffectStyle(.soft, for: .top)
        } else {
            self
        }
    }
}

private struct PulseAnimationsPausedKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    /// Приостанавливает TimelineView-анимации в скрытых вкладках и закрытых окнах,
    /// чтобы в простое утилита не тратила CPU.
    var pulseAnimationsPaused: Bool {
        get { self[PulseAnimationsPausedKey.self] }
        set { self[PulseAnimationsPausedKey.self] = newValue }
    }
}

struct PulseShimmer: ViewModifier {
    var active: Bool
    var tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pulseAnimationsPaused) private var animationsPaused

    func body(content: Content) -> some View {
        content.overlay {
            if active && !animationsPaused {
                TimelineView(.animation(minimumInterval: 1.0 / 60, paused: animationsPaused)) { context in
                    let t = context.date.timeIntervalSinceReferenceDate
                    if reduceMotion {
                        tint.opacity(0.06 + 0.12 * (1 + sin(t * 2 * .pi / 2.4)) / 2)
                    } else {
                        GeometryReader { geo in
                            let period = 1.5
                            let p = t.truncatingRemainder(dividingBy: period) / period
                            // Плавный разгон и торможение: блик проходит и уходит, пауза на краю.
                            let e = p < 0.8 ? 0.5 - cos(p / 0.8 * .pi) / 2 : 1
                            let w = max(24, geo.size.width * 0.5)
                            LinearGradient(colors: [tint.opacity(0), tint.opacity(0.42), tint.opacity(0)],
                                           startPoint: .leading, endPoint: .trailing)
                                .frame(width: w, height: geo.size.height)
                                .offset(x: -w + (geo.size.width + w) * e)
                        }
                    }
                }
                .mask(content)
                .allowsHitTesting(false)
                .transition(.opacity)
                .accessibilityHidden(true)
            }
        }
    }
}

/// Выбранный сегмент: мягкая округлая матовая плашка без стекла и теней.
struct PulseGlassPill: View {
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        Capsule(style: .continuous)
            .fill(scheme == .dark ? Color.white.opacity(0.11) : Color.dpSurface)
    }
}

/// Переключатель разделов: дорожка-капсула и одна плашка, которая скользит к выбранному.
/// Пункты равной ширины, поэтому плашка — один вид со сдвигом, а не перескок между пунктами.
struct PulseSegmented: View {
    struct Item: Identifiable {
        let id: Int
        let title: String
        var count: Int? = nil
        var help: String? = nil
    }

    let items: [Item]
    @Binding var selection: Int
    var height: CGFloat = 28
    var fontSize: CGFloat = 12
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var scheme

    private var selectedIndex: Int { items.firstIndex { $0.id == selection } ?? 0 }

    var body: some View {
        HStack(spacing: 0) {
            ForEach(items) { item in
                let on = item.id == selection
                Button {
                    withAnimation(PulseMotion.slide(reduceMotion: reduceMotion)) { selection = item.id }
                } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 4) {
                        Text(item.title)
                            .font(.system(size: fontSize, weight: .semibold))
                            .foregroundColor(on ? .primary : .secondary)
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                        if let count = item.count, count > 0 {
                            Text("\(count)")
                                .font(.system(size: fontSize - 1.5, weight: .medium, design: .rounded))
                                .monospacedDigit()
                                .foregroundColor(.secondary.opacity(on ? 1 : 0.75))
                                .fixedSize()
                                .accessibilityHidden(true)
                        }
                    }
                    .padding(.horizontal, 8)
                    .frame(maxWidth: .infinity)
                    .frame(height: height)
                    .contentShape(Capsule(style: .continuous))
                }
                .buttonStyle(.plain)
                .help(item.help ?? "")
                .accessibilityLabel(item.count.map { item.title + ", " + String($0) } ?? item.title)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
        .background(alignment: .leading) {
            GeometryReader { geo in
                let width = geo.size.width / CGFloat(max(items.count, 1))
                PulseGlassPill()
                    .shadow(color: .black.opacity(scheme == .dark ? 0.35 : 0.08), radius: 5, y: 2)
                    .frame(width: width, height: height)
                    .offset(x: CGFloat(selectedIndex) * width)
            }
            .accessibilityHidden(true)
        }
        .padding(3)
        .background(Capsule(style: .continuous).fill(Color.primary.opacity(scheme == .dark ? 0.07 : 0.05)))
        .animation(PulseMotion.slide(reduceMotion: reduceMotion), value: selection)
    }
}

/// Подсказка при наведении и то же имя для VoiceOver: у кнопок-значков нет текста.
extension View {
    func pulseHelp(_ text: String) -> some View {
        help(text).accessibilityLabel(text)
    }
}

/// Значок как у иконки приложения: белый знак на тёмной подложке.
struct PulseBadge: View {
    let systemName: String
    var size: CGFloat = 38

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
            .fill(Color.dpInk)
            .frame(width: size, height: size)
            .overlay(
                Group {
                    if systemName == "sparkles" {
                        PulseSparkles(size: size * 0.48)
                            .foregroundColor(.dpOnInk)
                    } else {
                        Image(systemName: systemName)
                            .font(.system(size: size * 0.48, weight: .semibold))
                            .foregroundColor(.dpOnInk)
                    }
                }
            )
    }
}

/// Статус без радуги и без плашки: точка и слово. Внимание — тёплая точка.
struct StatusChip: View {
    let text: String
    var attention = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(attention ? Color.dpSignal : Color.secondary.opacity(0.4))
                .frame(width: 6, height: 6)
            Text(text)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundColor(attention ? .primary : .secondary)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
        }
        .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: attention)
    }
}

/// Капсульная кнопка без рамки: главная — цветом чернил, второстепенная — лёгкой подложкой.
struct PulseButtonStyle: ButtonStyle {
    var prominent: Bool
    var height: CGFloat = 30
    var expand: Bool = true
    /// Идёт работа, начатая этой кнопкой: по капсуле бежит блик, кнопка не тускнеет.
    var busy: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        PulseButtonBody(configuration: configuration, prominent: prominent, height: height, expand: expand, busy: busy)
    }

    private struct PulseButtonBody: View {
        let configuration: Configuration
        let prominent: Bool
        let height: CGFloat
        let expand: Bool
        let busy: Bool
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        @State private var hover = false

        var body: some View {
            configuration.label
                .font(.system(size: height < 26 ? 11 : 12, weight: .medium))
                .lineLimit(1)
                .minimumScaleFactor(0.82)
                .foregroundColor(prominent ? .dpOnInk : .primary.opacity(0.85))
                .padding(.horizontal, height < 26 ? 10 : 14)
                .frame(maxWidth: expand ? .infinity : nil)
                .frame(height: height)
                .background(
                    Capsule(style: .continuous)
                        .fill(prominent ? Color.dpInk : Color.primary.opacity(hover ? 0.11 : 0.07))
                )
                .pulseShimmer(busy, tint: prominent ? .dpOnInk : .primary)
                .opacity(busy ? 1 : !isEnabled ? 0.4 : configuration.isPressed ? 0.78 : (prominent && hover ? 0.9 : 1))
                .scaleEffect(!reduceMotion && configuration.isPressed && isEnabled && !busy ? 0.985 : 1)
                .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
                .animation(reduceMotion ? nil : .spring(response: 0.18, dampingFraction: 0.8), value: configuration.isPressed)
                .contentShape(Capsule())
                .onHover { hover = $0 && isEnabled }
        }
    }
}

/// Кнопка-значок: без подложки, лёгкий круг только при наведении.
struct PulseIconButtonStyle: ButtonStyle {
    var size: CGFloat = 26

    func makeBody(configuration: Configuration) -> some View {
        IconBody(configuration: configuration, size: size)
    }

    private struct IconBody: View {
        let configuration: Configuration
        let size: CGFloat
        @Environment(\.isEnabled) private var isEnabled
        @Environment(\.accessibilityReduceMotion) private var reduceMotion
        @State private var hover = false

        var body: some View {
            configuration.label
                .font(.system(size: min(13, size * 0.48), weight: .medium))
                .foregroundColor(hover ? .primary : .secondary)
                .frame(width: size, height: size)
                .background(Circle().fill(Color.primary.opacity(hover || configuration.isPressed ? 0.08 : 0)))
                .opacity(!isEnabled ? 0.4 : configuration.isPressed ? 0.65 : 1)
                .scaleEffect(!reduceMotion && configuration.isPressed && isEnabled ? 0.92 : 1)
                .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
                .animation(reduceMotion ? nil : .spring(response: 0.16, dampingFraction: 0.8), value: configuration.isPressed)
                .contentShape(Circle())
                .onHover { hover = $0 && isEnabled }
        }
    }
}

/// Строка списка без плиты: воздух вокруг, мягкая подсветка при наведении.
struct PulseRowModifier: ViewModifier {
    var selected = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var hover = false

    func body(content: Content) -> some View {
        content
            .padding(.horizontal, 8)
            .padding(.vertical, 5.5)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(Color.primary.opacity(selected ? 0.045 : hover ? 0.045 : 0))
            )
            .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
            .animation(PulseMotion.smooth(reduceMotion: reduceMotion), value: selected)
            .contentShape(Rectangle())
            .onHover { hover = $0 }
    }
}

extension View {
    func pulseRow(selected: Bool = false) -> some View { modifier(PulseRowModifier(selected: selected)) }
}

/// Текстовая ссылка-действие: «Что занимает ›», «Включить».
struct PulseLinkStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 11.5, weight: .medium))
            .foregroundColor(.primary)
            .underline(configuration.isPressed)
            .opacity(configuration.isPressed ? 0.6 : 1)
            .contentShape(Rectangle())
    }
}

/// Переключатель без системной рамки. compact — для строки внизу панели.
struct PulseSwitchStyle: ToggleStyle {
    var compact = false

    func makeBody(configuration: Configuration) -> some View {
        let w: CGFloat = compact ? 26 : 34
        let h: CGFloat = compact ? 15 : 20
        return HStack(spacing: compact ? 6 : 10) {
            configuration.label
            if !compact { Spacer(minLength: 8) }
            PulseSwitchTrack(isOn: configuration.isOn, width: w, height: h, inset: compact ? 1.5 : 2)
        }
        .contentShape(Rectangle())
        .onTapGesture { configuration.isOn.toggle() }
    }
}

/// Дорожка тумблера: кружок едет сдвигом (а не сменой выравнивания), цвет дорожки перетекает.
private struct PulseSwitchTrack: View {
    let isOn: Bool
    let width: CGFloat
    let height: CGFloat
    let inset: CGFloat
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let knob = height - inset * 2
        Capsule()
            .fill(isOn ? Color.dpInk : Color.dpRaised)
            .frame(width: width, height: height)
            .overlay(alignment: .leading) {
                Circle()
                    .fill(isOn ? Color.dpOnInk : Color.white)
                    .shadow(color: .black.opacity(0.22), radius: 1.5, y: 1)
                    .frame(width: knob, height: knob)
                    .offset(x: inset + (isOn ? width - knob - inset * 2 : 0))
            }
            .animation(PulseMotion.slide(reduceMotion: reduceMotion), value: isOn)
    }
}

// MARK: - Минималистичные безрамочные звездочки (2 звезды с заливкой)

public enum SparkleVariant: String, CaseIterable, Sendable {
    case astroid  // Вариант 1: Плавная астроида (Apple Intelligence style)
    case diamond  // Вариант 2: Геометричный ромб (Faceted Diamond)
    case rounded  // Вариант 3: Скругленный минимализм (Rounded Tips)
    case kinetic  // Вариант 4: Динамичная вытянутая (Tall / Dynamic Flare)
}

public struct PulseSparklesShape: Shape, Sendable {
    public var variant: SparkleVariant
    
    public init(variant: SparkleVariant = .astroid) {
        self.variant = variant
    }
    
    public func path(in rect: CGRect) -> Path {
        let sx = rect.width / 24.0
        let sy = rect.height / 24.0
        var p = Path()
        
        switch variant {
        case .astroid:
            // Большая звезда снизу-слева
            p.move(to: CGPoint(x: 9.5 * sx, y: 5.5 * sy))
            p.addQuadCurve(to: CGPoint(x: 18.0 * sx, y: 14.0 * sy), control: CGPoint(x: 11.3 * sx, y: 12.2 * sy))
            p.addQuadCurve(to: CGPoint(x: 9.5 * sx, y: 22.5 * sy), control: CGPoint(x: 11.3 * sx, y: 15.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 1.0 * sx, y: 14.0 * sy), control: CGPoint(x: 7.7 * sx, y: 15.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 9.5 * sx, y: 5.5 * sy), control: CGPoint(x: 7.7 * sx, y: 12.2 * sy))
            p.closeSubpath()
            
            // Малая звезда-спутник сверху-справа
            p.move(to: CGPoint(x: 18.0 * sx, y: 1.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 22.2 * sx, y: 6.0 * sy), control: CGPoint(x: 18.9 * sx, y: 5.1 * sy))
            p.addQuadCurve(to: CGPoint(x: 18.0 * sx, y: 10.2 * sy), control: CGPoint(x: 18.9 * sx, y: 6.9 * sy))
            p.addQuadCurve(to: CGPoint(x: 13.8 * sx, y: 6.0 * sy), control: CGPoint(x: 17.1 * sx, y: 6.9 * sy))
            p.addQuadCurve(to: CGPoint(x: 18.0 * sx, y: 1.8 * sy), control: CGPoint(x: 17.1 * sx, y: 5.1 * sy))
            p.closeSubpath()

        case .diamond:
            // Большая звезда снизу-слева
            p.move(to: CGPoint(x: 9.5 * sx, y: 5.5 * sy))
            p.addLine(to: CGPoint(x: 11.5 * sx, y: 12.0 * sy))
            p.addLine(to: CGPoint(x: 18.0 * sx, y: 14.0 * sy))
            p.addLine(to: CGPoint(x: 11.5 * sx, y: 16.0 * sy))
            p.addLine(to: CGPoint(x: 9.5 * sx, y: 22.5 * sy))
            p.addLine(to: CGPoint(x: 7.5 * sx, y: 16.0 * sy))
            p.addLine(to: CGPoint(x: 1.0 * sx, y: 14.0 * sy))
            p.addLine(to: CGPoint(x: 7.5 * sx, y: 12.0 * sy))
            p.closeSubpath()
            
            // Малая звезда-спутник сверху-справа
            p.move(to: CGPoint(x: 18.0 * sx, y: 1.8 * sy))
            p.addLine(to: CGPoint(x: 19.0 * sx, y: 5.1 * sy))
            p.addLine(to: CGPoint(x: 22.2 * sx, y: 6.0 * sy))
            p.addLine(to: CGPoint(x: 19.0 * sx, y: 6.9 * sy))
            p.addLine(to: CGPoint(x: 18.0 * sx, y: 10.2 * sy))
            p.addLine(to: CGPoint(x: 17.0 * sx, y: 6.9 * sy))
            p.addLine(to: CGPoint(x: 13.8 * sx, y: 6.0 * sy))
            p.addLine(to: CGPoint(x: 17.0 * sx, y: 5.1 * sy))
            p.closeSubpath()

        case .rounded:
            // Большая звезда снизу-слева
            p.move(to: CGPoint(x: 9.0 * sx, y: 5.8 * sy))
            p.addCurve(to: CGPoint(x: 10.0 * sx, y: 5.8 * sy), control1: CGPoint(x: 9.3 * sx, y: 5.3 * sy), control2: CGPoint(x: 9.7 * sx, y: 5.3 * sy))
            p.addCurve(to: CGPoint(x: 17.2 * sx, y: 13.0 * sy), control1: CGPoint(x: 10.8 * sx, y: 9.5 * sy), control2: CGPoint(x: 13.5 * sx, y: 12.2 * sy))
            p.addCurve(to: CGPoint(x: 17.2 * sx, y: 14.0 * sy), control1: CGPoint(x: 17.7 * sx, y: 13.3 * sy), control2: CGPoint(x: 17.7 * sx, y: 13.7 * sy))
            p.addCurve(to: CGPoint(x: 10.0 * sx, y: 21.2 * sy), control1: CGPoint(x: 13.5 * sx, y: 14.8 * sy), control2: CGPoint(x: 10.8 * sx, y: 17.5 * sy))
            p.addCurve(to: CGPoint(x: 9.0 * sx, y: 21.2 * sy), control1: CGPoint(x: 9.7 * sx, y: 21.7 * sy), control2: CGPoint(x: 9.3 * sx, y: 21.7 * sy))
            p.addCurve(to: CGPoint(x: 1.8 * sx, y: 14.0 * sy), control1: CGPoint(x: 8.2 * sx, y: 17.5 * sy), control2: CGPoint(x: 5.5 * sx, y: 14.8 * sy))
            p.addCurve(to: CGPoint(x: 1.8 * sx, y: 13.0 * sy), control1: CGPoint(x: 1.3 * sx, y: 13.7 * sy), control2: CGPoint(x: 1.3 * sx, y: 13.3 * sy))
            p.addCurve(to: CGPoint(x: 9.0 * sx, y: 5.8 * sy), control1: CGPoint(x: 5.5 * sx, y: 12.2 * sy), control2: CGPoint(x: 8.2 * sx, y: 9.5 * sy))
            p.closeSubpath()
            
            // Малая звезда-спутник сверху-справа
            p.move(to: CGPoint(x: 17.7 * sx, y: 2.0 * sy))
            p.addCurve(to: CGPoint(x: 18.3 * sx, y: 2.0 * sy), control1: CGPoint(x: 17.9 * sx, y: 1.6 * sy), control2: CGPoint(x: 18.1 * sx, y: 1.6 * sy))
            p.addCurve(to: CGPoint(x: 21.8 * sx, y: 5.7 * sy), control1: CGPoint(x: 18.8 * sx, y: 4.0 * sy), control2: CGPoint(x: 19.8 * sx, y: 5.0 * sy))
            p.addCurve(to: CGPoint(x: 21.8 * sx, y: 6.3 * sy), control1: CGPoint(x: 22.2 * sx, y: 5.9 * sy), control2: CGPoint(x: 22.2 * sx, y: 6.1 * sy))
            p.addCurve(to: CGPoint(x: 18.3 * sx, y: 10.0 * sy), control1: CGPoint(x: 19.8 * sx, y: 7.0 * sy), control2: CGPoint(x: 18.8 * sx, y: 8.0 * sy))
            p.addCurve(to: CGPoint(x: 17.7 * sx, y: 10.0 * sy), control1: CGPoint(x: 18.1 * sx, y: 10.4 * sy), control2: CGPoint(x: 17.9 * sx, y: 10.4 * sy))
            p.addCurve(to: CGPoint(x: 14.2 * sx, y: 6.3 * sy), control1: CGPoint(x: 17.2 * sx, y: 8.0 * sy), control2: CGPoint(x: 16.2 * sx, y: 7.0 * sy))
            p.addCurve(to: CGPoint(x: 14.2 * sx, y: 5.7 * sy), control1: CGPoint(x: 13.8 * sx, y: 6.1 * sy), control2: CGPoint(x: 13.8 * sx, y: 5.9 * sy))
            p.addCurve(to: CGPoint(x: 17.7 * sx, y: 2.0 * sy), control1: CGPoint(x: 16.2 * sx, y: 5.0 * sy), control2: CGPoint(x: 17.2 * sx, y: 4.0 * sy))
            p.closeSubpath()

        case .kinetic:
            // Большая звезда снизу-слева
            p.move(to: CGPoint(x: 9.5 * sx, y: 4.5 * sy))
            p.addQuadCurve(to: CGPoint(x: 17.5 * sx, y: 14.0 * sy), control: CGPoint(x: 11.3 * sx, y: 12.2 * sy))
            p.addQuadCurve(to: CGPoint(x: 9.5 * sx, y: 23.5 * sy), control: CGPoint(x: 11.3 * sx, y: 15.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 1.5 * sx, y: 14.0 * sy), control: CGPoint(x: 7.7 * sx, y: 15.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 9.5 * sx, y: 4.5 * sy), control: CGPoint(x: 7.7 * sx, y: 12.2 * sy))
            p.closeSubpath()
            
            // Малая звезда-спутник сверху-справа
            p.move(to: CGPoint(x: 18.2 * sx, y: 1.5 * sy))
            p.addQuadCurve(to: CGPoint(x: 22.5 * sx, y: 5.6 * sy), control: CGPoint(x: 19.0 * sx, y: 4.8 * sy))
            p.addQuadCurve(to: CGPoint(x: 18.2 * sx, y: 9.7 * sy), control: CGPoint(x: 19.0 * sx, y: 6.4 * sy))
            p.addQuadCurve(to: CGPoint(x: 13.9 * sx, y: 5.6 * sy), control: CGPoint(x: 17.4 * sx, y: 6.4 * sy))
            p.addQuadCurve(to: CGPoint(x: 18.2 * sx, y: 1.5 * sy), control: CGPoint(x: 17.4 * sx, y: 4.8 * sy))
            p.closeSubpath()
        }
        
        return p
    }
}

public struct PulseSparkles: View {
    public var size: CGFloat
    public var variant: SparkleVariant
    
    public init(size: CGFloat = 13, variant: SparkleVariant = .astroid) {
        self.size = size
        self.variant = variant
    }
    
    public var body: some View {
        PulseSparklesShape(variant: variant)
            .frame(width: size, height: size)
    }
}

extension NSImage {
    public static func pulseSparkles(size: CGFloat = 12, variant: SparkleVariant = .astroid) -> NSImage {
        let image = NSImage(size: NSSize(width: size, height: size), flipped: true) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.setFillColor(NSColor.black.cgColor)
            let path = PulseSparklesShape(variant: variant).path(in: rect).cgPath
            context.addPath(path)
            context.fillPath()
            return true
        }
        image.isTemplate = true
        return image
    }
}


/// Фирменный минималистичный индикатор DiskPulse: тонкая вращающаяся дуга
/// и мягко дышащие звёздочки в центре. При «Уменьшить движение» дуга неподвижна.
struct PulseActivityIndicator: View {
    var size: CGFloat = 22
    var tint: Color = .dpInk
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pulseAnimationsPaused) private var animationsPaused

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: animationsPaused)) { context in
            let t = context.date.timeIntervalSinceReferenceDate
            let angle = reduceMotion ? 0.0 : (t.truncatingRemainder(dividingBy: 1.15) / 1.15) * 360.0
            let pulse = (1 + sin(t * 2 * .pi / 1.8)) / 2

            ZStack {
                Circle()
                    .stroke(tint.opacity(0.12), lineWidth: max(1.4, size * 0.08))
                Circle()
                    .trim(from: 0.05, to: 0.68)
                    .stroke(
                        AngularGradient(
                            colors: [tint.opacity(0.05), tint.opacity(0.88)],
                            center: .center,
                            startAngle: .degrees(0),
                            endAngle: .degrees(240)
                        ),
                        style: StrokeStyle(lineWidth: max(1.5, size * 0.085), lineCap: .round)
                    )
                    .rotationEffect(.degrees(angle))

                PulseSparkles(size: size * 0.44, variant: .astroid)
                    .foregroundColor(tint)
                    .opacity(0.68 + 0.32 * pulse)
                    .scaleEffect(reduceMotion ? 1.0 : 0.92 + 0.10 * pulse)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// Лаконичный односторонний луч сканирования без рамок и рывков на краях.
struct PulseSweepBar: View {
    var height: CGFloat = 2
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pulseAnimationsPaused) private var animationsPaused

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: animationsPaused)) { context in
            Self.render(t: context.date.timeIntervalSinceReferenceDate, height: height, reduceMotion: reduceMotion)
        }
        .frame(height: height)
        .accessibilityHidden(true)
    }

    static func render(t: TimeInterval, height: CGFloat, reduceMotion: Bool) -> some View {
        GeometryReader { geo in
            let w = geo.size.width
            ZStack(alignment: .leading) {
                Capsule().fill(Color.primary.opacity(0.06))
                if reduceMotion {
                    let pulse = 0.25 + 0.35 * (1 + sin(t * 2 * .pi / 2.2)) / 2
                    Capsule()
                        .fill(Color.dpInk.opacity(pulse))
                        .frame(width: w)
                } else {
                    let period = 1.45
                    let raw = t.truncatingRemainder(dividingBy: period) / period
                    let ease = 0.5 - cos(raw * .pi) / 2
                    let seg = max(48, w * 0.36)
                    Capsule()
                        .fill(
                            LinearGradient(
                                colors: [.clear, Color.dpInk.opacity(0.28), Color.dpInk.opacity(0.88), Color.dpInk.opacity(0.18), .clear],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                        )
                        .frame(width: seg)
                        .offset(x: -seg + (w + seg) * ease)
                }
            }
            .mask(
                LinearGradient(colors: [.clear, .black, .black, .clear], startPoint: .leading, endPoint: .trailing)
            )
        }
        .frame(height: height)
    }
}

/// Современный безрамочный индикатор поиска кандидатов:
/// сверхтонкий однонаправленный луч (Precision Comet) + призрачный скелетон будущего списка (Ghost Plan Skeleton).
struct PulsePlanScanner: View {
    var rows: Int = 3
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pulseAnimationsPaused) private var animationsPaused
    @Environment(\.colorScheme) private var scheme

    private let specs: [(title: CGFloat, size: CGFloat, alpha: Double)] = [
        (162, 46, 1.0),
        (124, 38, 0.72),
        (144, 42, 0.44),
        (112, 34, 0.28),
    ]

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: animationsPaused)) { context in
            let t = context.date.timeIntervalSinceReferenceDate
            let period = 1.55
            let raw = t.truncatingRemainder(dividingBy: period) / period
            let ease = 0.5 - cos(raw * .pi) / 2
            let breathe = 0.5 + 0.5 * sin(t * 2 * .pi / 2.2)

            let skeleton = VStack(spacing: 8) {
                ForEach(0..<min(rows, specs.count), id: \.self) { idx in
                    let spec = specs[idx]
                    let a = spec.alpha * (reduceMotion ? (0.65 + 0.35 * breathe) : 1.0)
                    HStack(spacing: 9) {
                        RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .fill(Color.primary.opacity(0.085 * a))
                            .frame(width: 13, height: 13)
                        Capsule()
                            .fill(Color.primary.opacity(0.095 * a))
                            .frame(width: spec.title, height: 8)
                        Spacer(minLength: 8)
                        Capsule()
                            .fill(Color.primary.opacity(0.075 * a))
                            .frame(width: spec.size, height: 8)
                    }
                    .padding(.vertical, 1.5)
                }
            }

            VStack(alignment: .leading, spacing: 11) {
                PulseSweepBar.render(t: t, height: 1.5, reduceMotion: reduceMotion)

                skeleton
                    .overlay {
                        if !reduceMotion {
                            GeometryReader { geo in
                                let w = geo.size.width
                                let beam: CGFloat = 110
                                LinearGradient(
                                    colors: [
                                        .clear,
                                        Color.dpInk.opacity(scheme == .dark ? 0.22 : 0.14),
                                        Color.dpInk.opacity(scheme == .dark ? 0.36 : 0.24),
                                        Color.dpInk.opacity(scheme == .dark ? 0.22 : 0.14),
                                        .clear,
                                    ],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                )
                                .frame(width: beam)
                                .offset(x: -beam + (w + beam) * ease)
                            }
                            .mask(skeleton)
                            .allowsHitTesting(false)
                        }
                    }
            }
        }
        .accessibilityHidden(true)
    }
}

/// Обратная совместимость: прежнее имя указывает на безрамочный сканер.
typealias PulseWaveBar = PulsePlanScanner


/// Монохромный чекбокс без системного синего акцента.
struct PulseCheckboxStyle: ToggleStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.isEnabled) private var isEnabled
    @State private var hover = false

    func makeBody(configuration: Configuration) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: configuration.isOn ? "checkmark.square.fill" : "square")
                .font(.system(size: 13.5, weight: .medium))
                .foregroundColor(configuration.isOn ? .dpInk : .secondary.opacity(hover ? 0.9 : 0.65))
                .scaleEffect(!reduceMotion && configuration.isOn ? 1 : 0.95)
                .padding(.top, 1)
            configuration.label
        }
        .opacity(isEnabled ? 1 : 0.5)
        .contentShape(Rectangle())
        .onHover { hover = $0 && isEnabled }
        .onTapGesture {
            guard isEnabled else { return }
            withAnimation(PulseMotion.snappy(reduceMotion: reduceMotion)) {
                configuration.isOn.toggle()
            }
        }
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: configuration.isOn)
        .animation(PulseMotion.hover(reduceMotion: reduceMotion), value: hover)
    }
}

/// Тонкая капсульная полоса прогресса / занятого места в монохромной палитре.
struct PulseProgressBar: View {
    var value: Double
    var height: CGFloat = 4
    var trackOpacity: Double = 0.08
    var fillOpacity: Double = 0.85
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var clamped: Double { min(1.0, max(0.0, value)) }

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.primary.opacity(trackOpacity))
                Capsule()
                    .fill(Color.dpInk.opacity(fillOpacity))
                    .frame(width: max(height, geo.size.width * CGFloat(clamped)))
            }
        }
        .frame(height: height)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.25), value: clamped)
        .accessibilityHidden(true)
    }
}

/// Иконка обновления: плавное вращение во время сканирования (без блика и скачков ширины).
struct PulseRefreshIcon: View {
    var spinning: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pulseAnimationsPaused) private var animationsPaused

    var body: some View {
        if spinning && !reduceMotion && !animationsPaused {
            TimelineView(.animation(minimumInterval: 1.0 / 30, paused: animationsPaused)) { context in
                let angle = context.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 0.9) / 0.9 * 360
                Image(systemName: "arrow.clockwise")
                    .rotationEffect(.degrees(angle))
            }
        } else {
            Image(systemName: "arrow.clockwise")
                .opacity(spinning ? 0.5 : 1)
        }
    }
}

/// Short content takes its intrinsic height. Longer content scrolls within the limit.
struct PulseCappedScroll<Content: View>: View {
    let height: CGFloat
    @ViewBuilder var content: Content

    var body: some View {
        ViewThatFits(in: .vertical) {
            content.fixedSize(horizontal: false, vertical: true)
            ScrollView { content }
                .frame(height: height)
        }
        .frame(maxHeight: height)
        .fixedSize(horizontal: false, vertical: true)
    }
}
