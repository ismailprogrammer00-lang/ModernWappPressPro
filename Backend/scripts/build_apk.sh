#!/usr/bin/env bash
set -euo pipefail

# Standalone helper script to verify the Android template compiles cleanly via Gradle
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_DIR="${SCRIPT_DIR}/../android_template"
TMP_BUILD="/tmp/wapppress_verify_build"

rm -rf "${TMP_BUILD}"
cp -r "${TEMPLATE_DIR}" "${TMP_BUILD}"

cd "${TMP_BUILD}"
gradle assembleDebug --no-daemon
echo "Verified debug APK at: ${TMP_BUILD}/app/build/outputs/apk/debug/app-debug.apk"
