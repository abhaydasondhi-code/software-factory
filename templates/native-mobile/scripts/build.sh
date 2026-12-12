#!/usr/bin/env bash
# Compile both apps (catches UI code the unit tests don't reach): Android debug APK, iOS simulator app.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
echo "== Android build"
(cd android && ./gradlew assembleDebug -q --console=plain)
echo "== iOS build"
bash scripts/build-ios.sh
