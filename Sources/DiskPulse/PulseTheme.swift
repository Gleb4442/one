import SwiftUI
import AppKit

/// Монохромная тема DiskPulse: серое окно, плиты светлее, акцент — почти белый
/// (в светлой теме — почти чёрный). Цвет один — приглушённый тёплый `dpSignal`,
/// и только точкой у статуса, который требует внимания.
extension Color {
    static let dpWindow  = dynamic(light: 0xF2F2F4, dark: 0x1C1C1E)
    static let dpSurface = dynamic(light: 0xFFFFFF, dark: 0x2A2A2D)
    static let dpRaised  = dynamic(light: 0xEBEBEE, dark: 0x3A3A3E)
    static let dpInk     = dynamic(light: 0x1C1C1E, dark: 0xF2F2F4)
    static let dpOnInk   = dynamic(light: 0xFFFFFF, dark: 0x1C1C1E)
    static let dpSignal  = dynamic(light: 0xC0603F, dark: 0xE08A6A)

    private static func dynamic(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let hex = isDark ? dark : light
            return NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
                           green: CGFloat((hex >> 8) & 0xFF) / 255,
                           blue: CGFloat(hex & 0xFF) / 255,
                           alpha: 1)
        })
    }
}

/// Плита без рамки — чуть светлее окна.
extension View {
    func pulseSurface(radius: CGFloat = 12) -> some View {
        background(Color.dpSurface)
            .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
    }
}

/// Значок как у иконки приложения: белый знак на чёрном квадрате.
struct PulseBadge: View {
    let systemName: String
    var size: CGFloat = 38

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
            .fill(Color.black)
            .frame(width: size, height: size)
            .overlay(
                Image(systemName: systemName)
                    .font(.system(size: size * 0.42, weight: .semibold))
                    .foregroundColor(.white)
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
                .fill(attention ? Color.dpSignal : Color.secondary.opacity(0.5))
                .frame(width: 5, height: 5)
            Text(text)
                .font(.system(size: 10, weight: .medium))
                .foregroundColor(attention ? .primary : .secondary)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(Capsule().fill(Color.dpRaised))
    }
}

/// Плоская кнопка без рамки: главная — цветом акцента, второстепенная — на подложке.
struct PulseButtonStyle: ButtonStyle {
    var prominent: Bool
    var height: CGFloat = 32

    func makeBody(configuration: Configuration) -> some View {
        PulseButtonBody(configuration: configuration, prominent: prominent, height: height)
    }

    private struct PulseButtonBody: View {
        let configuration: Configuration
        let prominent: Bool
        let height: CGFloat
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            configuration.label
                .font(.system(size: 12, weight: .semibold))
                .foregroundColor(prominent ? .dpOnInk : .primary.opacity(0.85))
                .frame(maxWidth: .infinity)
                .frame(height: height)
                .background(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .fill(prominent ? Color.dpInk : Color.dpRaised)
                )
                .opacity(!isEnabled ? 0.45 : configuration.isPressed ? 0.75 : 1)
                .scaleEffect(configuration.isPressed ? 0.98 : 1)
                .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
                .contentShape(Rectangle())
        }
    }
}

/// Круглая кнопка-значок на подложке.
struct PulseIconButtonStyle: ButtonStyle {
    var size: CGFloat = 26

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: size * 0.42, weight: .semibold))
            .foregroundColor(.secondary)
            .frame(width: size, height: size)
            .background(Circle().fill(Color.dpRaised))
            .opacity(configuration.isPressed ? 0.6 : 1)
            .contentShape(Circle())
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
