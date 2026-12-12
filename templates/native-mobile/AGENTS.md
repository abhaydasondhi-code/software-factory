# Project conventions (read before changing code)

Native mobile app: **Android in Kotlin (Jetpack Compose)** under `android/`, **iOS in Swift (SwiftUI)** under `ios/`.
Every feature is built in BOTH apps, with the same screens, texts, rules and error messages.

## Layout
- Android screens and UI: `android/app/src/main/java/com/factory/app/` (`MainActivity.kt` hosts the screens; add one Kotlin file per screen, e.g. `ui/ForecastScreen.kt`).
- Android logic (no `android.*` imports, so JVM tests can run it): `android/app/src/main/java/com/factory/app/core/`.
- Android tests (JUnit 4): `android/app/src/test/java/com/factory/app/core/*Test.kt`.
- iOS screens and UI: `ios/App/` (`AppMain.swift`, `ContentView.swift`; add one Swift file per screen). Every `.swift` file under `ios/App/` is compiled automatically: never edit `App.xcodeproj`.
- iOS logic (Foundation only: no SwiftUI or UIKit, mark API `public`): `ios/App/Core/`.
- iOS tests (Swift Testing: `import Testing`, `@testable import AppCore`, `@Test`, `#expect`): `ios/Tests/AppCoreTests/*Tests.swift`.
- Put every rule, validation, calculation and API-response parsing in `core/` (Android) and `App/Core` (iOS), with tests. Keep screens thin.

## Rules
- No new libraries or dependencies on either platform. Android: Compose Material 3 and the Kotlin/Java standard library. iOS: SwiftUI and Foundation.
- Android JSON: use `org.json` (JSONObject/JSONArray). It is part of Android, and the real library is already on the unit-test classpath, so it works in `src/test` too. Don't add Gson, Moshi or kotlinx.serialization.
- Networking: Android `java.net.HttpURLConnection` on a background thread (`kotlinx` is not available; use `Thread` or `Executors` and post results back with `runOnUiThread`); iOS `URLSession` with `async/await`. 10 s timeouts. Show a clear message when the network fails. Free APIs that need no key are preferred (weather: Open-Meteo).
- Tests must NEVER use the network: test the parsing and rules in `core/` with sample JSON strings.
- Same user-visible text on both platforms. Support empty, loading and error states on every screen.
- Android min SDK 26; iOS 17. Don't change `applicationId` / bundle id, `compileSdk`, or the Gradle and plugin versions.

## Commands
- Tests (both platforms): `bash scripts/test.sh`
- Build both apps: `bash scripts/build.sh`
- Run in the simulators: `bash scripts/run.sh` (`ios` or `android` to launch one)
