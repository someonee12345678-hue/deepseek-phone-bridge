#!/usr/bin/env bash
# Factory APK build: the same Gradle task the phone runs, inside the pinned image.
# Needs ANDROID_HOME (the runner's SDK, mounted read-only by the factory).
set -euo pipefail
: "${ANDROID_HOME:?ANDROID_HOME is not set; the factory mounts the SDK there}"
test -f "$ANDROID_HOME/platforms/android-35/android.jar" || { echo "Android platform 35 is missing from $ANDROID_HOME" >&2; exit 2; }
test -d "$ANDROID_HOME/build-tools/35.0.0" || { echo "Android build-tools 35.0.0 is missing from $ANDROID_HOME" >&2; exit 2; }
export GRADLE_USER_HOME="${GRADLE_USER_HOME:-/cache/gradle}"
gradle --no-daemon --max-workers=2 --project-dir phone-agent :app:assembleDebug
APK=phone-agent/app/build/outputs/apk/debug/app-debug.apk
test -s "$APK" || { echo "Build finished but $APK was not found." >&2; exit 3; }
"$ANDROID_HOME/build-tools/35.0.0/apksigner" verify "$APK"
sha256sum "$APK"
echo "APK READY"
