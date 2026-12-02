#!/usr/bin/env bash
# Runs the #729 upgrade experiment inside the emulator runner. Emulators only: the driver refuses
# any other adb serial. FIXTURES holds old.apk, new.apk, client.apk and codes.json.
set -uo pipefail
FIXTURES=${FIXTURES:-upgrade-fixtures}
EVIDENCE=${EVIDENCE:-evidence}
SCENARIOS=${SCENARIOS:-}
mkdir -p "$EVIDENCE"
serial=$(adb get-serialno)
[[ $serial =~ ^emulator-[0-9]+$ ]] || { echo "refusing to run on $serial" >&2; exit 2; }
export ANDROID_SERIAL="$serial"
adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
# The emulator's wireless debugging consent would cover the dialogs under test.
adb shell svc wifi disable || true
args=(--fixtures "$FIXTURES" --evidence "$EVIDENCE")
[[ -n $SCENARIOS ]] && args+=(--scenarios "$SCENARIOS")
rc=0
python3 -u scripts/upgrade-experiment/upgrade_experiment.py "${args[@]}" 2>&1 | tee "$EVIDENCE/run.log" || true
rc=${PIPESTATUS[0]}
adb logcat -d -t 4000 > "$EVIDENCE/logcat-tail.txt" || true
adb shell getprop > "$EVIDENCE/getprop.txt" || true
echo "rc=$rc" >> "$EVIDENCE/run.log"
exit "$rc"
