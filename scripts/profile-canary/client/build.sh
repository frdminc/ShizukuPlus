#!/usr/bin/env bash
set -euo pipefail
: "${ANDROID_HOME:?Android SDK required}"
if [[ $# != 1 ]]; then
  echo "Usage: build.sh OUTPUT_DIR (run from the Plus build root)" >&2
  exit 2
fi
out=$(mkdir -p "$1" && cd "$1" && pwd)
PROFILE_CANARY_PROJECT=$(cd "$(dirname "$0")" && pwd)
export PROFILE_CANARY_PROJECT
tools=$(printf '%s\n' "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
[[ -x "$tools/apksigner" ]]
./gradlew --init-script "$PROFILE_CANARY_PROJECT/include.gradle" :profile-canary:assembleDebug
keys=$(mktemp -d)
trap 'rm -rf "$keys"' EXIT
storepass=$(openssl rand -hex 24)
export storepass
for key in trusted other; do
  keytool -genkeypair -alias test -keystore "$keys/$key.p12" -storetype PKCS12 \
    -storepass:env storepass -keypass:env storepass -keyalg RSA -keysize 2048 \
    -validity 3 -dname "CN=Ephemeral Emulator $key" >/dev/null
  keytool -exportcert -alias test -keystore "$keys/$key.p12" \
    -storepass:env storepass -file "$keys/$key.der" >/dev/null
  openssl dgst -sha256 -r "$keys/$key.der" | awk '{print toupper($1)}' > "$out/$key.sha256"
done
for app in seed later other; do
  key=trusted
  if [[ $app == other ]]; then key=other; fi
  apks=("$PROFILE_CANARY_PROJECT/build/outputs/apk/$app/debug/"*.apk)
  [[ ${#apks[@]} == 1 && -f ${apks[0]} ]]
  "$tools/apksigner" sign --ks "$keys/$key.p12" --ks-pass env:storepass --key-pass env:storepass \
    --ks-key-alias test --out "$out/$app.apk" "${apks[0]}"
  "$tools/apksigner" verify --print-certs "$out/$app.apk" > "$keys/$app.verify"
  signer=$(awk '/certificate SHA-256 digest:/ {print toupper($NF)}' "$keys/$app.verify")
  [[ $signer == "$(cat "$out/$key.sha256")" ]]
  "$tools/aapt" dump badging "$out/$app.apk" > "$keys/$app.badging"
  grep -Fq "package: name='org.example.profilecanary.$app' " "$keys/$app.badging"
done
if cmp -s "$out/trusted.sha256" "$out/other.sha256"; then
  echo 'Test signer identities unexpectedly matched' >&2
  exit 1
fi
