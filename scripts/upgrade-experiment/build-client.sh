#!/usr/bin/env bash
# Builds the disposable client fixture APK. Run from the repository root: build-client.sh OUT_DIR
set -euo pipefail
[[ $# == 1 ]] || { echo "Usage: build-client.sh OUT_DIR (run from the repository root)" >&2; exit 2; }
out=$(mkdir -p "$1" && cd "$1" && pwd)
UPGRADE_CLIENT_PROJECT=$(cd "$(dirname "$0")/client" && pwd)
export UPGRADE_CLIENT_PROJECT
./gradlew --init-script "$UPGRADE_CLIENT_PROJECT/include.gradle" :upgrade-client:assembleDebug
apk=$(find "$UPGRADE_CLIENT_PROJECT/build/outputs/apk/debug" -name '*.apk' | head -1)
[[ -f $apk ]] || { echo "client APK not built" >&2; exit 1; }
cp "$apk" "$out/client.apk"
