#!/usr/bin/env bash
# Build the shell APK in Docker on an x86_64 machine (Google's Android build
# tools are x86 Linux only, as for vTodo's APK). The SDK and Gradle caches are
# kept in Docker volumes, so later builds are quick. Output: dist/vhub-shell.apk
#
#   ./build-apk.sh            (run from android/, on the NUC)
set -euo pipefail
if [ ! -f keystore.properties ]; then
  echo "No android/keystore.properties: see \"signing key\" in the README." >&2
  exit 1
fi
CMDLINE_TOOLS=commandlinetools-linux-11076708_latest.zip
CMDLINE_TOOLS_SHA256=2d2d50857e4eb553af5a6dc3ad507a17adf43d115264b1afc116f95c92e5e258
docker run --rm \
  -v "$PWD":/src -w /src \
  -v vhub-android-sdk:/opt/android-sdk \
  -v vhub-gradle:/root/.gradle \
  -e ANDROID_HOME=/opt/android-sdk \
  -e HOST_IDS="$(id -u):$(id -g)" \
  eclipse-temurin:21-jdk bash -euc "
    if [ ! -x /opt/android-sdk/cmdline-tools/latest/bin/sdkmanager ]; then
      apt-get update -qq && apt-get install -y -qq --no-install-recommends unzip curl >/dev/null
      curl -fsSLo /tmp/tools.zip https://dl.google.com/android/repository/$CMDLINE_TOOLS
      echo '$CMDLINE_TOOLS_SHA256  /tmp/tools.zip' | sha256sum -c -
      mkdir -p /opt/android-sdk/cmdline-tools
      unzip -q /tmp/tools.zip -d /opt/android-sdk/cmdline-tools
      mv /opt/android-sdk/cmdline-tools/cmdline-tools /opt/android-sdk/cmdline-tools/latest
      { yes || true; } | /opt/android-sdk/cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null
      /opt/android-sdk/cmdline-tools/latest/bin/sdkmanager 'platforms;android-37.0' 'build-tools;36.0.0' >/dev/null
    fi
    ./gradlew --no-daemon -q :app:assembleRelease
    mkdir -p dist && cp app/build/outputs/apk/release/app-release.apk dist/vhub-shell.apk
    # The container runs as root; give the build output back to the caller.
    chown -R \$HOST_IDS dist app/build build .gradle 2>/dev/null || true
  "
ls -l dist/vhub-shell.apk
