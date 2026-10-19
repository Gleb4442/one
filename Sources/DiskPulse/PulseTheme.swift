import SwiftUI
import AppKit

/// Монохромная тема DiskPulse: серое окно, плиты светлее, акцент — почти белый
/// (в светлой теме — почти чёрный). Цвет один — приглушённый тёплый `dpSignal`,
/// и только точкой у статуса, который требует внимания.
extension Color {
    static let dpWindow  = dynamic(light: 0xF2F2F5, dark: 0x1A1A1C)
    static let dpSurface = dynamic(light: 0xFFFFFF, dark: 0x262629)
    static let dpRaised  = dynamic(light: 0xEAEAEF, dark: 0x343438)
    static let dpInk     = dynamic(light: 0x1A1A1C, dark: 0xF4F4F6)
    static let dpOnInk   = dynamic(light: 0xFFFFFF, dark: 0x1A1A1C)
    static let dpSignal  = dynamic(light: 0xC95232, dark: 0xE57E60)
    static let dpBorder  = dynamic(light: 0x000000, dark: 0xFFFFFF, lightAlpha: 0.07, darkAlpha: 0.10)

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

/// Плита с тонким контуром — чуть светлее окна.
extension View {
    func pulseSurface(radius: CGFloat = 12) -> some View {
        background(Color.dpSurface)
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .strokeBorder(Color.dpBorder, lineWidth: 0.5)
            )
            .shadow(color: Color.black.opacity(0.04), radius: 3, x: 0, y: 1)
    }
}

/// Значок как у иконки приложения: белый знак на градиентной подложке.
struct PulseBadge: View {
    let systemName: String
    var size: CGFloat = 38

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
            .fill(
                LinearGradient(
                    stops: [
                        .init(color: Color(white: 0.20), location: 0.0),
                        .init(color: Color(white: 0.10), location: 0.45),
                        .init(color: Color(white: 0.02), location: 1.0)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
            )
            .overlay(
                RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
                    .strokeBorder(
                        LinearGradient(
                            colors: [Color.white.opacity(0.12), Color.white.opacity(0.02)],
                            startPoint: .top,
                            endPoint: .bottom
                        ),
                        lineWidth: 1
                    )
            )
            .frame(width: size, height: size)
            .overlay(
                Group {
                    if systemName == "sparkles" {
                        PulseSparkles(size: size * 0.48)
                            .foregroundColor(.white)
                    } else {
                        Image(systemName: systemName)
                            .font(.system(size: size * 0.48, weight: .semibold))
                            .foregroundColor(.white)
                    }
                }
                .shadow(color: Color.black.opacity(0.35), radius: 1.5, x: 0, y: 1)
            )
    }
}

/// Статус без радуги: нейтральная капсула, внимание — только тёплая точка.
struct StatusChip: View {
    let text: String
    var attention = false

    var body: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(attention ? Color.dpSignal : Color.secondary.opacity(0.45))
                .frame(width: 5, height: 5)
            Text(text)
                .font(.system(size: 10, weight: .medium))
                .foregroundColor(attention ? .primary : .secondary)
                .lineLimit(1)
                .minimumScaleFactor(0.85)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3.5)
        .background(Capsule().fill(Color.dpRaised))
        .overlay(Capsule().strokeBorder(Color.dpBorder, lineWidth: 0.5))
    }
}

/// Плоская кнопка: главная — цветом акцента, второстепенная — на подложке.
struct PulseButtonStyle: ButtonStyle {
    var prominent: Bool
    var height: CGFloat = 30
    var expand: Bool = true

    func makeBody(configuration: Configuration) -> some View {
        PulseButtonBody(configuration: configuration, prominent: prominent, height: height, expand: expand)
    }

    private struct PulseButtonBody: View {
        let configuration: Configuration
        let prominent: Bool
        let height: CGFloat
        let expand: Bool
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            configuration.label
                .font(.system(size: 11.5, weight: .semibold))
                .lineLimit(1)
                .minimumScaleFactor(0.82)
                .foregroundColor(prominent ? .dpOnInk : .primary.opacity(0.88))
                .padding(.horizontal, 12)
                .frame(maxWidth: expand ? .infinity : nil)
                .frame(height: height)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(prominent ? Color.dpInk : Color.dpRaised)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(prominent ? Color.clear : Color.dpBorder, lineWidth: 0.5)
                )
                .opacity(!isEnabled ? 0.45 : configuration.isPressed ? 0.78 : 1)
                .scaleEffect(configuration.isPressed ? 0.98 : 1)
                .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
                .contentShape(Rectangle())
        }
    }
}

/// Кнопка-значок на подложке.
struct PulseIconButtonStyle: ButtonStyle {
    var size: CGFloat = 26

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: size * 0.44, weight: .semibold))
            .foregroundColor(.secondary)
            .frame(width: size, height: size)
            .background(
                RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
                    .fill(Color.dpRaised)
            )
            .overlay(
                RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
                    .strokeBorder(Color.dpBorder, lineWidth: 0.5)
            )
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
            Capsule()
                .fill(configuration.isOn ? Color.dpInk : Color.dpRaised)
                .frame(width: w, height: h)
                .overlay(alignment: configuration.isOn ? .trailing : .leading) {
                    Circle()
                        .fill(configuration.isOn ? Color.dpOnInk : Color.white)
                        .shadow(color: .black.opacity(0.18), radius: 1.5, y: 1)
                        .padding(compact ? 1.5 : 2)
                }
                .animation(.easeOut(duration: 0.15), value: configuration.isOn)
        }
        .contentShape(Rectangle())
        .onTapGesture { configuration.isOn.toggle() }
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

