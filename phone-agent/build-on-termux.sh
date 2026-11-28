#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$PROJECT_DIR/app/build.gradle" ]; then
  APP_BUILD_FILE="$(find -L "$HOME/storage/downloads" -maxdepth 8 -type f -path '*/app/build.gradle' -print -quit 2>/dev/null)"
  if [ -n "$APP_BUILD_FILE" ]; then PROJECT_DIR="$(dirname "$(dirname "$APP_BUILD_FILE")")"; fi
fi
if [ ! -f "$PROJECT_DIR/app/build.gradle" ] || [ ! -f "$PROJECT_DIR/settings.gradle" ]; then
  echo "Could not locate the extracted DeepSeekPhoneAgent project under Downloads." >&2
  echo "Keep this script in Downloads and extract the ZIP there, then rerun it." >&2
  exit 2
fi
SDK_DIR="$HOME/android-sdk"
JAVA_HOME="$PREFIX/lib/jvm/java-21-openjdk"
export JAVA_HOME ANDROID_HOME="$SDK_DIR" ANDROID_SDK_ROOT="$SDK_DIR"
export PATH="$JAVA_HOME/bin:$PREFIX/bin:$PATH"

need_tools=0
for tool in java gradle aapt aapt2 d8 apksigner curl unzip; do
  if ! command -v "$tool" >/dev/null 2>&1; then need_tools=1; fi
done
if [ "$need_tools" -eq 1 ] && [ "${PHONE_BRIDGE_BUILD_JOB:-0}" = 1 ]; then
  echo "Run the Termux setup build once to install dependencies." >&2
  exit 2
fi
if [ "$need_tools" -eq 1 ]; then
  echo "Installing missing Termux build tools."
  pkg update -y
  # Termux provides zipalign inside the `aapt` package, not a package named
  # `zipalign`.
  pkg install -y openjdk-21 gradle aapt aapt2 d8 apksigner curl unzip
fi

if [ ! -x "$JAVA_HOME/bin/java" ]; then
  echo "OpenJDK 21 was not found at $JAVA_HOME" >&2
  exit 2
fi

# sdkmanager is Java-based. Install Google's official command-line tools if
# this Termux home does not already have them; use Termux-native build tools
# below because Google's Linux executables are not ARM Android binaries.
SDKMANAGER="$SDK_DIR/cmdline-tools/latest/bin/sdkmanager"
if [ ! -x "$SDKMANAGER" ] && [ "${PHONE_BRIDGE_BUILD_JOB:-0}" = 1 ]; then
  echo "Install the Android SDK with the Termux setup build first." >&2
  exit 2
fi
if [ ! -x "$SDKMANAGER" ]; then
  TOOLS_ZIP="$HOME/commandlinetools-linux.zip"
  mkdir -p "$SDK_DIR/cmdline-tools"
  curl -fL "https://dl.google.com/android/repository/commandlinetools-linux-15859902_latest.zip" -o "$TOOLS_ZIP"
  unzip -q -o "$TOOLS_ZIP" -d "$SDK_DIR/cmdline-tools"
  rm -f "$TOOLS_ZIP"
  mv "$SDK_DIR/cmdline-tools/cmdline-tools" "$SDK_DIR/cmdline-tools/latest"
fi
if [ ! -x "$SDKMANAGER" ]; then
  echo "Could not prepare Android sdkmanager at $SDKMANAGER" >&2
  exit 2
fi

if [ "${PHONE_BRIDGE_BUILD_JOB:-0}" != 1 ]; then
echo "Android SDK license terms will be shown next. Review and accept them on the phone to continue."
bash "$SDKMANAGER" --sdk_root="$SDK_DIR" --licenses
bash "$SDKMANAGER" --sdk_root="$SDK_DIR" "platforms;android-35" "build-tools;35.0.0"
elif [ ! -f "$SDK_DIR/platforms/android-35/android.jar" ] || [ ! -d "$SDK_DIR/build-tools/35.0.0" ]; then
  echo "Complete the Termux Android SDK setup first." >&2
  exit 2
fi

BT_DIR="$SDK_DIR/build-tools/35.0.0"
for tool in aapt2 d8 zipalign apksigner; do
  if [ -x "$PREFIX/bin/$tool" ]; then ln -sf "$PREFIX/bin/$tool" "$BT_DIR/$tool"; fi
done

# Generate a pinned Gradle wrapper in a temporary empty project.
WRAPPER_TMP="$(mktemp -d)"
USER_GRADLE_PROPS="$HOME/.gradle/gradle.properties"
BACKUP="$WRAPPER_TMP/gradle.properties.backup"
HAD_PROPS=0
if [ -f "$USER_GRADLE_PROPS" ]; then cp "$USER_GRADLE_PROPS" "$BACKUP"; HAD_PROPS=1; fi
restore() {
  if [ "$HAD_PROPS" -eq 1 ]; then cp "$BACKUP" "$USER_GRADLE_PROPS"; else rm -f "$USER_GRADLE_PROPS"; fi
  rm -rf "$WRAPPER_TMP"
}
trap restore EXIT
printf "rootProject.name='wrapper-bootstrap'\n" > "$WRAPPER_TMP/settings.gradle"
: > "$WRAPPER_TMP/build.gradle"
(cd "$WRAPPER_TMP" && gradle --no-daemon wrapper --gradle-version 8.11.1 --distribution-type bin)
cp "$WRAPPER_TMP/gradlew" "$PROJECT_DIR/gradlew"
mkdir -p "$PROJECT_DIR/gradle/wrapper"
cp "$WRAPPER_TMP/gradle/wrapper/gradle-wrapper.jar" "$PROJECT_DIR/gradle/wrapper/"
cp "$WRAPPER_TMP/gradle/wrapper/gradle-wrapper.properties" "$PROJECT_DIR/gradle/wrapper/"

mkdir -p "$HOME/.gradle"
if [ -f "$USER_GRADLE_PROPS" ]; then
  grep -v '^android\.aapt2FromMavenOverride=' "$USER_GRADLE_PROPS" > "$WRAPPER_TMP/gradle.properties.filtered" || true
  cat "$WRAPPER_TMP/gradle.properties.filtered" > "$USER_GRADLE_PROPS"
fi
printf 'android.aapt2FromMavenOverride=%s/bin/aapt2\n' "$PREFIX" >> "$USER_GRADLE_PROPS"
printf 'sdk.dir=%s\n' "$SDK_DIR" > "$PROJECT_DIR/local.properties"

cd "$PROJECT_DIR"
bash ./gradlew --no-daemon --max-workers=2 :app:assembleDebug

APK="$PROJECT_DIR/app/build/outputs/apk/debug/app-debug.apk"
if [ ! -f "$APK" ]; then echo "Build finished but APK was not found." >&2; exit 3; fi
if [ "${PHONE_BRIDGE_BUILD_JOB:-0}" = 1 ]; then
  echo "APK built at: $APK"
elif [ -d "$HOME/storage/downloads" ]; then
  DEST="$HOME/storage/downloads/ChatbotFolderAgent-debug.apk"
  cp "$APK" "$DEST"
  echo "APK saved to $DEST"
  if command -v termux-open >/dev/null 2>&1; then termux-open "$DEST"; fi
else
  echo "APK built at: $APK"
fi
