import SwiftUI

public enum InterfaceLanguage: String, CaseIterable, Identifiable, Sendable {
    case english = "en", russian = "ru", spanish = "es", french = "fr"
    case german = "de", chinese = "zh-Hans", hindi = "hi", arabic = "ar"
    public var id: String { rawValue }
    var nativeName: String {
        switch self {
        case .english: "English"
        case .russian: "Русский"
        case .spanish: "Español"
        case .french: "Français"
        case .german: "Deutsch"
        case .chinese: "简体中文"
        case .hindi: "हिन्दी"
        case .arabic: "العربية"
        }
    }
    public static func resolve(_ selection: String, preferred: [String] = Locale.preferredLanguages) -> Self {
        if let explicit = Self(rawValue: selection) { return explicit }
        for locale in preferred {
            if locale.hasPrefix("zh") { return .chinese }
            if let match = allCases.first(where: { locale == $0.rawValue || locale.hasPrefix($0.rawValue + "-") }) {
                return match
            }
        }
        return .english
    }
    public static var current: Self {
        if let override = ProcessInfo.processInfo.environment["DISKPULSE_LANGUAGE"] { return resolve(override) }
        return resolve(UserDefaults.standard.string(forKey: "interfaceLanguage") ?? "system")
    }
}

/// Keep substitutions separate, so names, paths and numeric values are never translated.
public struct PulseString: ExpressibleByStringLiteral, ExpressibleByStringInterpolation {
    public let key: String
    public let arguments: [String]
    public init(key: String, arguments: [String] = []) { self.key = key; self.arguments = arguments }
    public init(stringLiteral value: String) { key = value; arguments = [] }
    public init(stringInterpolation: StringInterpolation) {
        key = stringInterpolation.key; arguments = stringInterpolation.arguments
    }
    public struct StringInterpolation: StringInterpolationProtocol {
        var key = ""
        var arguments: [String] = []
        public init(literalCapacity: Int, interpolationCount: Int) {}
        public mutating func appendLiteral(_ literal: String) { key += literal }
        public mutating func appendInterpolation<T>(_ value: T) {
            key += "{\(arguments.count)}"
            arguments.append(String(describing: value))
        }
    }
}

public func L(_ value: PulseString, language: InterfaceLanguage = .current) -> String {
    let template = language == .russian ? value.key :
        (PulseCatalog.entries[value.key]?[language.rawValue] ?? PulseCatalog.entries[value.key]?["en"] ?? value.key)
    // One pass prevents argument text containing placeholders from being reinterpreted.
    guard let regex = try? NSRegularExpression(pattern: #"\{(\d+)\}"#) else { return template }
    let source = template as NSString
    var result = template
    for match in regex.matches(in: template, range: NSRange(location: 0, length: source.length)).reversed() {
        guard let index = Int(source.substring(with: match.range(at: 1))), value.arguments.indices.contains(index),
              let range = Range(match.range, in: result) else { continue }
        result.replaceSubrange(range, with: value.arguments[index])
    }
    return result
}

struct LocalizedRoot<Content: View>: View {
    @AppStorage("interfaceLanguage") private var selection = "system"
    @ViewBuilder let content: () -> Content
    var body: some View {
        let language = InterfaceLanguage.current
        content()
            .environment(\.locale, Locale(identifier: language.rawValue))
            .environment(\.layoutDirection, language == .arabic ? .rightToLeft : .leftToRight)
            .id(selection)
    }
}

func localizedDiagnostic(_ text: String) -> String {
    L(PulseString(key: text))
}
