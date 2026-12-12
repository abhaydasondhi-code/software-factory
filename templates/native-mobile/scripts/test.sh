#!/usr/bin/env bash
# Unit tests for both apps: Android JVM tests (Kotlin) and the iOS logic package (Swift). No simulator needed.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
echo "== Android unit tests"
(cd android && ./gradlew testDebugUnitTest -q --console=plain)
echo "== iOS unit tests"
(cd ios && swift test -q)
