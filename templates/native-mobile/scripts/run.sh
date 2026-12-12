#!/usr/bin/env bash
# Build both apps and open them: iOS in the iPhone simulator, Android in an emulator (started if none is running).
# After launching, saves a screenshot of each phone to build/screens/ios.png and build/screens/android.png.
# Choose the devices with IOS_DEVICE="iPhone 18 Pro" and ANDROID_AVD="My_Device"; default: the first available.
# Pass "ios" or "android" to launch only one. A failure on one platform does not stop the other.
set -uo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
WHICH="${1:-both}"
SHOTS="build/screens"
mkdir -p "$SHOTS"
rm -f "$SHOTS"/*.png
FAILED=()

run_ios() {
  set -e
  echo "== iOS: building"
  bash scripts/build-ios.sh
  local device="${IOS_DEVICE:-$(xcrun simctl list devices available | grep -m1 -oE 'iPhone[^()]*' | sed 's/ *$//')}"
  [[ -n "$device" ]] || { echo "No iPhone simulator found. Add one in Xcode > Window > Devices and Simulators."; return 1; }
  echo "== iOS: launching on $device"
  xcrun simctl boot "$device" 2>/dev/null || true      # already booted is fine
  if ! open -a Simulator 2>/dev/null; then
    echo "   (Xcode's Simulator app is not installed, so there is no phone window: Xcode > Settings > Components. Running without a window; see the screenshot.)"
  fi
  xcrun simctl bootstatus "$device" -b >/dev/null
  xcrun simctl install "$device" "$IOS_APP"
  xcrun simctl launch --terminate-running-process "$device" "$APP_ID" >/dev/null
  sleep 4
  xcrun simctl io "$device" screenshot "$SHOTS/ios.png" >/dev/null 2>&1 && echo "   screenshot: $SHOTS/ios.png"
}

run_android() {
  set -e
  if ! adb devices | grep -qE 'device$'; then
    local avd="${ANDROID_AVD:-$(emulator -list-avds | head -1)}"
    [[ -n "$avd" ]] || { echo "No Android emulator found. Create one in Android Studio > Device Manager."; return 1; }
    echo "== Android: starting emulator $avd"
    nohup emulator -avd "$avd" -no-snapshot-save >/dev/null 2>&1 &
  fi
  echo "== Android: waiting for the device"
  adb wait-for-device
  until [[ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == "1" ]]; do sleep 2; done
  echo "== Android: installing and launching"
  (cd android && ./gradlew installDebug -q --console=plain)
  adb shell am start -S -n "$APP_ID/.MainActivity" >/dev/null
  sleep 4
  adb exec-out screencap -p > "$SHOTS/android.png" && echo "   screenshot: $SHOTS/android.png"
}

if [[ "$WHICH" != "android" ]]; then (run_ios) || FAILED+=(iOS); fi
if [[ "$WHICH" != "ios" ]]; then (run_android) || FAILED+=(Android); fi

if (( ${#FAILED[@]} )); then
  echo "Failed: ${FAILED[*]} (see the lines above)."
  exit 1
fi
echo "Launched."
