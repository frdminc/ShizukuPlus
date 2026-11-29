#!/usr/bin/env bash
set -euo pipefail
serial=$(adb get-serialno)
[[ $serial =~ ^emulator-[0-9]+$ ]]
export ANDROID_SERIAL="$serial"
pkg=moe.shizuku.privileged.api
apk="$GITHUB_WORKSPACE/candidate/shizuku-dropin.apk"
echo "f6d81c6032841257cd5b94d224dba0bd75f69aa1fa9e57c84eac5a6aa99aec33  $apk" | sha256sum --check
mkdir -p evidence
test "$(adb shell id -u | tr -d '\r')" = 2000
result=$(adb shell pm create-user --profileOf 0 --managed CanaryWork)
printf '%s\n' "$result"
profile=$(awk '/Success: created user id/ {print $NF}' <<<"$result" | tr -d '\r')
[[ $profile =~ ^[1-9][0-9]*$ ]]
adb shell am start-user -w "$profile"
adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
adb install --user 0 "$apk"
adb shell cmd package install-existing --user "$profile" "$pkg"
adb shell am start --user 0 -W -n "$pkg/af.shizuku.manager.LauncherAlias"
code_path=$(adb shell pm path --user 0 "$pkg" | tr -d '\r' | cut -d: -f2)
lib="${code_path%/*}/lib/x86_64"
adb shell "LD_LIBRARY_PATH=$lib $lib/libshizuku.so --apk=$code_path"
for _ in {1..30}; do
    if adb shell pidof shizuku_plus_server; then break; fi
    sleep 1
done
adb shell pidof shizuku_plus_server
adb shell pm list users | tee evidence/users.txt
adb shell uiautomator dump /data/local/tmp/canary-start.xml
adb pull /data/local/tmp/canary-start.xml evidence/start.xml
printf '%s\n' "$profile" > evidence/profile-id
