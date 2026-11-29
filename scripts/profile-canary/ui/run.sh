#!/usr/bin/env bash
set -euo pipefail
ANDROID_SERIAL=$(adb get-serialno)
export ANDROID_SERIAL
[[ $ANDROID_SERIAL =~ ^emulator-[0-9]+$ ]]
mkdir -p evidence
diagnostics() {
    adb logcat -d -s 'ProfileCanary:I' 'AndroidRuntime:E' 'ShizukuService:I' 'ActivityTaskManager:W' > evidence/fixture-log.txt || true
    adb shell dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity' > evidence/resumed.txt || true
    timeout 20s adb shell uiautomator dump /data/local/tmp/profile-diagnostic.xml >/dev/null &&
        adb pull /data/local/tmp/profile-diagnostic.xml evidence/last-screen.xml || true
}
trap diagnostics EXIT
timeout --kill-after=10s 4m bash -x scripts/profile-canary/prepare.sh
python3 -u scripts/profile-canary/ui/test_profiles.py --profile "$(cat evidence/profile-id)" --fixtures fixtures 2>&1 | tee evidence/results.txt
