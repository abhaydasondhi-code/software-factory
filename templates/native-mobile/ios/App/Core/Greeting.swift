import Foundation

/// Pure logic lives in App/Core (Foundation only, no SwiftUI/UIKit) so `swift test` covers it on the Mac, fast.
public enum Greeting {
    public static func forName(_ name: String) -> String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "Hello!" : "Hello, \(trimmed)!"
    }
}
