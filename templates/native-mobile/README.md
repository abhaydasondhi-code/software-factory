# Native mobile app (Android + iOS)

- `android/`: Kotlin + Jetpack Compose (Gradle). Open in Android Studio.
- `ios/`: Swift + SwiftUI. Open `ios/App.xcodeproj` in Xcode.

```bash
bash scripts/test.sh     # unit tests: Android (JVM) + iOS logic (swift test)
bash scripts/build.sh    # build the Android APK and the iOS simulator app
bash scripts/run.sh      # open both in the iPhone simulator and the Android emulator
```
Needs: Xcode, Android SDK (`~/Library/Android/sdk`, or set ANDROID_HOME), an Android emulator, Java 17+.
