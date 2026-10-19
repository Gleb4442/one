// Draws the DMG window background at release time (no image is committed: the privacy check keeps
// binaries out of the repository). Output: <dir>/dmg-background.png (660×420) and @2x.
//
//   swift scripts/make_dmg_background.swift <output-dir>
//
// Layout contract with Packaging/dmg_settings.py: window 660×420, app icon centred at (170, 215),
// Applications at (490, 215), icon size 112.
import AppKit

let width: CGFloat = 660, height: CGFloat = 420
let appX: CGFloat = 170, appsX: CGFloat = 490, iconsY: CGFloat = 215   // top-left origin (Finder)

func color(_ hex: UInt32, _ alpha: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
}

func text(_ string: String, size: CGFloat, weight: NSFont.Weight, color: NSColor, centerY: CGFloat, kern: CGFloat = 0) {
    let style = NSMutableParagraphStyle()
    style.alignment = .center
    let attributes: [NSAttributedString.Key: Any] = [
        .font: NSFont.systemFont(ofSize: size, weight: weight), .foregroundColor: color,
        .paragraphStyle: style, .kern: kern,
    ]
    let line = NSAttributedString(string: string, attributes: attributes)
    let box = line.boundingRect(with: NSSize(width: width - 60, height: 200), options: [.usesLineFragmentOrigin])
    // Flip: centerY is measured from the top like Finder icon positions.
    line.draw(in: NSRect(x: 30, y: height - centerY - box.height / 2, width: width - 60, height: box.height))
}

func render(scale: CGFloat) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(width * scale), pixelsHigh: Int(height * scale),
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: width, height: height)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

    // Canvas: the app's light window colour with a soft top light.
    NSGradient(colors: [color(0xFBFBFD), color(0xF2F2F5), color(0xE9E9EE)])!
        .draw(in: NSRect(x: 0, y: 0, width: width, height: height), angle: -90)
    // Radial light with no visible edge: fades to fully transparent well inside its circle.
    NSGradient(colorsAndLocations: (color(0xFFFFFF, 0.85), 0), (color(0xFFFFFF, 0.35), 0.45), (color(0xFFFFFF, 0), 1))!
        .draw(fromCenter: NSPoint(x: width / 2, y: height - 40), radius: 0,
              toCenter: NSPoint(x: width / 2, y: height - 40), radius: 340, options: [])

    // Soft plates under both icons, so the drop target reads as a target.
    for x in [appX, appsX] {
        let plate = NSBezierPath(roundedRect: NSRect(x: x - 78, y: height - iconsY - 78, width: 156, height: 156),
                                 xRadius: 36, yRadius: 36)
        color(0xFFFFFF, 0.75).setFill()
        plate.fill()
    }

    // Arrow: a calm curve from the app to Applications.
    let arrow = NSBezierPath()
    let startX = appX + 92, endX = appsX - 96, y = height - iconsY
    arrow.move(to: NSPoint(x: startX, y: y))
    arrow.curve(to: NSPoint(x: endX, y: y), controlPoint1: NSPoint(x: startX + 40, y: y + 34),
                controlPoint2: NSPoint(x: endX - 40, y: y + 34))
    arrow.lineWidth = 3.2
    arrow.lineCapStyle = .round
    let dash: [CGFloat] = [0.5, 9]
    arrow.setLineDash(dash, count: 2, phase: 0)
    color(0x1A1A1C, 0.55).setStroke()
    arrow.stroke()
    let head = NSBezierPath()
    head.move(to: NSPoint(x: endX - 13, y: y + 10))
    head.line(to: NSPoint(x: endX + 1, y: y))
    head.line(to: NSPoint(x: endX - 13, y: y - 9))
    head.lineWidth = 3.2
    head.lineCapStyle = .round
    head.lineJoinStyle = .round
    color(0x1A1A1C, 0.7).setStroke()
    head.stroke()

    text("Drag DiskPulse to Applications", size: 21, weight: .semibold, color: color(0x1A1A1C), centerY: 62, kern: -0.2)
    text("Перетащите DiskPulse в папку «Программы»", size: 13, weight: .regular, color: color(0x1A1A1C, 0.55), centerY: 92)
    text("Then open it from Applications or Launchpad — DiskPulse lives in the menu bar.",
         size: 11.5, weight: .regular, color: color(0x1A1A1C, 0.5), centerY: 352)
    text("Затем откройте его из «Программ» — DiskPulse живёт в строке меню.",
         size: 11.5, weight: .regular, color: color(0x1A1A1C, 0.42), centerY: 372)

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write(Data("usage: make_dmg_background.swift <output-dir>\n".utf8)); exit(2)
}
let out = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
try render(scale: 1).write(to: out.appendingPathComponent("dmg-background.png"))
try render(scale: 2).write(to: out.appendingPathComponent("dmg-background-2x.png"))
print(out.appendingPathComponent("dmg-background.png").path)
