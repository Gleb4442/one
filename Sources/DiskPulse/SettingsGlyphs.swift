import SwiftUI

/// Собственные значки разделов настроек (вместо стандартных SF Symbols).
/// Каждый значок — тонкий контур и одна «искра»: у выбранного раздела она окрашивается в `dpSignal`
/// и прорисовывается заново (линия бежит, точка распускается). При «Уменьшить движение» — только смена цвета.
/// Рисуются в сетке 20×20 и масштабируются под рамку.
struct SettingsGlyph: View {
    enum Kind: Sendable { case cleanup, notifications, agents, panel, updates }

    let kind: Kind
    let active: Bool
    var size: CGFloat = 20

    @State private var drawn: CGFloat = 1
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let base = active ? Color.primary : Color.secondary
        let accent = active ? Color.dpSignal : Color.secondary
        ZStack {
            GlyphShape(kind: kind, part: .stroke)
                .stroke(base, style: StrokeStyle(lineWidth: 1.4, lineCap: .round, lineJoin: .round))
            GlyphShape(kind: kind, part: .fill)
                .fill(base)
            GlyphShape(kind: kind, part: .accentStroke)
                .trim(from: 0, to: drawn)
                .stroke(accent, style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
            GlyphShape(kind: kind, part: .accentFill)
                .fill(accent)
                .scaleEffect(0.35 + 0.65 * drawn)
        }
        .frame(width: size, height: size)
        .animation(PulseMotion.slide(reduceMotion: reduceMotion), value: active)
        .onChange(of: active) { _, isActive in
            guard isActive, !reduceMotion else { return }
            var instant = Transaction()
            instant.disablesAnimations = true
            withTransaction(instant) { drawn = 0 }
            withAnimation(.easeOut(duration: 0.45).delay(0.05)) { drawn = 1 }
        }
    }
}

private struct GlyphShape: Shape {
    enum Part: Sendable { case stroke, fill, accentStroke, accentFill }

    let kind: SettingsGlyph.Kind
    let part: Part

    func path(in rect: CGRect) -> Path {
        var p = Path()
        switch (kind, part) {

        // Автоуборка: диск с разрывом, внутри — дорожка уборки; в разрыве вспыхивает искра.
        case (.cleanup, .stroke):
            p.addArc(center: c(9.4, 10.6), radius: 7, startAngle: .degrees(-12), endAngle: .degrees(258), clockwise: false)
            p.addArc(center: c(9.4, 10.6), radius: 3.6, startAngle: .degrees(110), endAngle: .degrees(250), clockwise: false)
        case (.cleanup, .fill):
            p.addEllipse(in: CGRect(x: 8.2, y: 9.4, width: 2.4, height: 2.4))
        case (.cleanup, .accentFill):
            p.addPath(sparkle(center: c(15.6, 4.4), radius: 3.3))

        // Уведомления: карточка-сообщение, по ней проходит пульс.
        case (.notifications, .stroke):
            p.addRoundedRect(in: CGRect(x: 2.3, y: 4, width: 15.4, height: 11.2), cornerSize: CGSize(width: 3.6, height: 3.6))
            p.move(to: c(6.2, 15.2)); p.addLine(to: c(5.4, 17.6)); p.addLine(to: c(8.8, 15.2))
        case (.notifications, .accentStroke):
            p.move(to: c(4.9, 9.8)); p.addLine(to: c(7.2, 9.8)); p.addLine(to: c(8.6, 7.1))
            p.addLine(to: c(10.9, 12.6)); p.addLine(to: c(12.4, 9.8)); p.addLine(to: c(15.1, 9.8))

        // Агенты: три узла, связанные в треугольник; ведущий узел — искра.
        case (.agents, .stroke):
            p.addEllipse(in: circle(4.6, 14.6, 2.3))
            p.addEllipse(in: circle(15.4, 14.6, 2.3))
            p.move(to: c(6.9, 14.6)); p.addLine(to: c(13.1, 14.6))
            p.move(to: c(5.8, 12.6)); p.addLine(to: c(8.6, 7.6))
            p.move(to: c(14.2, 12.6)); p.addLine(to: c(11.4, 7.6))
        case (.agents, .fill):
            break
        case (.agents, .accentFill):
            p.addEllipse(in: circle(10, 5.3, 2.6))

        // Панель: полоска меню-бара и выпадающая из неё панель со строками.
        case (.panel, .stroke):
            p.addRoundedRect(in: CGRect(x: 1.8, y: 2.4, width: 16.4, height: 3.4), cornerSize: CGSize(width: 1.7, height: 1.7))
            p.addRoundedRect(in: CGRect(x: 7.8, y: 7.8, width: 10.2, height: 10), cornerSize: CGSize(width: 2.6, height: 2.6))
        case (.panel, .accentStroke):
            p.move(to: c(10.4, 11.4)); p.addLine(to: c(15.4, 11.4))
            p.move(to: c(10.4, 14.4)); p.addLine(to: c(13.4, 14.4))

        // Обновления: круговая стрелка, в центре — новая версия.
        case (.updates, .stroke):
            let center = c(10, 10.4), r: CGFloat = 6.9
            let end = Angle.degrees(232)
            p.addArc(center: center, radius: r, startAngle: .degrees(-38), endAngle: end, clockwise: false)
            let tip = CGPoint(x: center.x + r * CGFloat(cos(end.radians)), y: center.y + r * CGFloat(sin(end.radians)))
            // Касательная по ходу дуги и два пера стрелки назад от острия.
            let dir = CGFloat(end.radians) + .pi / 2
            for spread in [CGFloat(2.55), CGFloat(-2.55)] {
                let a = dir + spread
                p.move(to: tip)
                p.addLine(to: CGPoint(x: tip.x + 3.2 * cos(a), y: tip.y + 3.2 * sin(a)))
            }
        case (.updates, .accentFill):
            p.addEllipse(in: circle(10, 10.4, 2))

        default:
            break
        }
        let scale = min(rect.width, rect.height) / 20
        return p.applying(CGAffineTransform(scaleX: scale, y: scale)
            .concatenating(CGAffineTransform(translationX: rect.minX, y: rect.minY)))
    }

    private func c(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }

    private func circle(_ x: CGFloat, _ y: CGFloat, _ r: CGFloat) -> CGRect {
        CGRect(x: x - r, y: y - r, width: r * 2, height: r * 2)
    }

    /// Четырёхлучевая искра с вогнутыми сторонами.
    private func sparkle(center: CGPoint, radius r: CGFloat) -> Path {
        var p = Path()
        let k = r * 0.22
        p.move(to: CGPoint(x: center.x, y: center.y - r))
        p.addQuadCurve(to: CGPoint(x: center.x + r, y: center.y), control: CGPoint(x: center.x + k, y: center.y - k))
        p.addQuadCurve(to: CGPoint(x: center.x, y: center.y + r), control: CGPoint(x: center.x + k, y: center.y + k))
        p.addQuadCurve(to: CGPoint(x: center.x - r, y: center.y), control: CGPoint(x: center.x - k, y: center.y + k))
        p.addQuadCurve(to: CGPoint(x: center.x, y: center.y - r), control: CGPoint(x: center.x - k, y: center.y - k))
        p.closeSubpath()
        return p
    }
}
