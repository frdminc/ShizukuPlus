#!/usr/bin/env python3
"""Upgrade experiment for issue #729: installed manager build vs the build the server is running.

Runs on a disposable emulator (never a real device). For each scenario it installs the OLD manager
build, starts its server with the shell starter, authorizes a normal client through the manager's
own dialog, replaces the package in place with the NEW build, and records, at each step:

  * the installed versionCode and base.apk path (what `pm` says),
  * the running server's own identity read from /proc/<pid>: process start time, the APK on its
    -Djava.class.path (the code it actually runs), whether that file still exists, and a SHA-256 of
    the mapped file when the shell can read it,
  * what the manager shows (the restart prompt) and what the client sees.

Snapshots: before the upgrade, immediately after it (before the manager is opened or any recovery
runs), after the manager has run for a while, and after the one consented restart. Evidence goes to
the evidence directory as JSON; the script exits non-zero when an expectation fails.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PKG = "moe.shizuku.privileged.api"
CLIENT = "org.example.upgradeclient"
SERVER = "shizuku_plus_server"
SKEW_TEXT = "still on the old version"
SETTINGS_FILE = "settings.xml"

evidence = {"scenarios": {}, "expectations": []}
out_dir = Path("evidence")
fixtures = Path(".")
HASHES = {}  # "old"/"new" -> SHA-256 of that build's APK
NEW_VERSION = None
OLD_VERSION = None
PATHS = {}  # class-path APK of a build -> "old"/"new", learned from `pm path` when that build is installed


def adb(*args, timeout=60, check=True, stdin=None):
    r = subprocess.run(["adb", "-s", os.environ["ANDROID_SERIAL"], *map(str, args)],
                       capture_output=True, text=True, timeout=timeout, input=stdin)
    if check and r.returncode:
        raise RuntimeError(f"adb {list(args)[:4]} failed ({r.returncode}): {(r.stderr or r.stdout)[-600:]}")
    return r.stdout.strip()


def sh(command, **kw):
    return adb("shell", command, **kw)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def expect(scenario, name, ok, detail=""):
    evidence["expectations"].append({"scenario": scenario, "name": name, "ok": bool(ok), "detail": detail})
    log(f"{'PASS' if ok else 'FAIL'} [{scenario}] {name} {detail}")


# ---- identity probes --------------------------------------------------------------------------

def installed():
    dump = sh(f"dumpsys package {PKG}", check=False)
    code = re.search(r"versionCode=(\d+)", dump)
    path = sh(f"pm path {PKG}", check=False)
    return {"version_code": int(code.group(1)) if code else None,
            "apk": path.splitlines()[0].split(":", 1)[1] if path else None}


def server_pids():
    return sorted(int(p) for p in sh(f"pidof {SERVER}", check=False).split() if p.isdigit())


def server_identity():
    """What the running server process says about itself (read from /proc, as the shell user)."""
    pids = server_pids()
    if not pids:
        return {"running": False}
    pid = pids[0]
    stat = sh(f"cat /proc/{pid}/stat", check=False)
    # Field 22 (starttime, clock ticks since boot) follows the ")" that closes the command name.
    ticks = stat.rsplit(")", 1)[-1].split()[19] if ")" in stat else None
    cmd = sh(f"cat /proc/{pid}/cmdline | tr '\\0' ' '", check=False)
    # The starter renames the process (--nice-name), so cmdline no longer shows the class path; the
    # kernel's own record of which APK is mapped is the identity. After a replacement it reads
    # "<random>==deleted==/base.apk (deleted)".
    maps = sh(f"grep -E 'base\\.apk' /proc/{pid}/maps | head -3", check=False)
    mp = re.search(r"(/data/app/\S+?/base\.apk)( \(deleted\))?", maps)
    class_path = mp.group(1) if mp else None
    exists = bool(mp) and not mp.group(2)
    return {"running": True, "pids": pids, "pid": pid, "start_ticks": ticks,
            "class_path": class_path, "class_path_exists": exists,
            "maps_mark_deleted": bool(mp and mp.group(2)), "maps_sample": maps.splitlines()[:2]}


def mapped_sha256(pid, class_path):
    """SHA-256 of the file the server has mapped, even after replacement deleted it (needs su)."""
    script = (f"for f in /proc/{pid}/map_files/*; do t=$(readlink $f); "
              f"case \"$t\" in *{os.path.basename(os.path.dirname(class_path))}/base.apk*) sha256sum $f; break;; esac; done")
    res = adb("shell", f"su 0 sh -c '{script}'", check=False)
    m = re.match(r"([0-9a-f]{64})", res)
    return m.group(1) if m else None


def client_state():
    adb("shell", "am", "force-stop", CLIENT, check=False)
    adb("shell", "am", "start", "-n", f"{CLIENT}/org.example.upgradeclient.ClientActivity", check=False)
    deadline = time.monotonic() + 20
    last = ""
    while time.monotonic() < deadline:
        time.sleep(1.0)
        try:
            texts = [label(n) for n in ui() if n.get("package") == CLIENT and label(n)]
        except Exception:
            continue
        last = " | ".join(texts)
        if any(t.startswith(("GRANTED", "DENIED", "ERROR")) for t in texts):
            break
    return last


def snapshot(scenario, label_, with_client=True):
    snap = {"label": label_, "time": time.strftime("%H:%M:%S"), "installed": installed(), "server": server_identity()}
    inst = snap["installed"]
    if inst["apk"] and inst["version_code"] == OLD_VERSION:
        PATHS.setdefault(inst["apk"], "old")
    if inst["apk"] and inst["version_code"] == NEW_VERSION:
        PATHS.setdefault(inst["apk"], "new")
    srv = snap["server"]
    if srv.get("running"):
        srv["mapped_sha256"] = mapped_sha256(srv["pid"], srv["class_path"]) if srv["class_path"] else None
        by_hash = next((c for c, h in HASHES.items() if h == srv["mapped_sha256"]), None)
        srv["running_code_by_hash"] = by_hash
        inst_ver = snap["installed"]["version_code"]
        if srv["class_path"] == snap["installed"]["apk"]:
            code = "old" if inst_ver == OLD_VERSION else "new" if inst_ver == NEW_VERSION else None
        elif srv["maps_mark_deleted"] or srv["class_path"] in PATHS:
            # The mapped APK is no longer the installed one: it is the build that was replaced.
            code = PATHS.get(srv["class_path"], "old")
        else:
            code = None
        srv["running_code"] = by_hash or code
        srv["class_path_is_installed_apk"] = srv["class_path"] == snap["installed"]["apk"]
    if with_client:
        snap["client"] = client_state()
    evidence["scenarios"].setdefault(scenario, {}).setdefault("snapshots", []).append(snap)
    log(f"snapshot[{label_}] installed={snap['installed']['version_code']} server={json.dumps({k: srv.get(k) for k in ('running', 'pid', 'start_ticks', 'class_path_is_installed_apk', 'running_code')})} client={snap.get('client')}")
    return snap


# ---- UI ---------------------------------------------------------------------------------------

def ui():
    path = "/data/local/tmp/upgrade-window.xml"
    sh(f"rm -f {path}", check=False)
    report = adb("shell", "uiautomator", "dump", path, timeout=25, check=False)
    if "dumped to" not in report:
        raise ValueError("window snapshot unavailable")
    raw = adb("exec-out", "cat", path)
    start, end = raw.find("<?xml"), raw.rfind("</hierarchy>")
    if start < 0 or end < 0:
        raise ValueError("no UI hierarchy")
    return [n.attrib for n in ET.fromstring(raw[start:end + len("</hierarchy>")]).iter("node")]


def label(n):
    return n.get("text") or n.get("content-desc", "")


def tap(n):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", n["bounds"]))
    sh(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")


def wait_ui(condition, description, timeout=45):
    deadline = time.monotonic() + timeout
    nodes = []
    while time.monotonic() < deadline:
        try:
            nodes = ui()
        except (ValueError, ET.ParseError, subprocess.TimeoutExpired):
            continue
        hit = condition(nodes)
        if hit:
            return hit
        time.sleep(0.5)
    shown = [f"{n.get('package')}: {label(n)[:90]}" for n in nodes if label(n)]
    raise AssertionError(f"timed out waiting for {description}; visible: {shown[:20]}")


def find_label(text, package=None, exact=False):
    def match(nodes):
        for n in nodes:
            t = label(n).casefold()
            if (t == text.casefold() if exact else text.casefold() in t) and (package is None or n.get("package") == package):
                return n
        return None
    return match


def open_manager():
    adb("shell", "am", "start", "-n", f"{PKG}/af.shizuku.manager.LauncherAlias", check=False)
    time.sleep(5)
    # A new build opens its "What's New" sheet over Home; close it so Home's own status is visible.
    for _ in range(4):
        try:
            texts = [label(n) for n in ui()]
        except Exception:
            continue
        if any("What's New" in x or "Choose your changelog" in x for x in texts):
            sh("input keyevent 4")
            time.sleep(1.5)
        else:
            break


def manager_visible_labels():
    try:
        return [label(n) for n in ui() if n.get("package") == PKG and label(n)]
    except Exception as e:  # a failed dump is evidence too
        return [f"<ui unavailable: {e}>"]


# ---- setup helpers ----------------------------------------------------------------------------

def sha256_file(path):
    h = hashlib.sha256()
    h.update(Path(path).read_bytes())
    return h.hexdigest()


def reset_device():
    for pkg in (CLIENT, PKG):
        adb("uninstall", pkg, check=False)
    adb("shell", "pkill", "-f", SERVER, check=False)
    time.sleep(2)


def start_server_with_shell_starter():
    apk = installed()["apk"]
    lib = f"{os.path.dirname(apk)}/lib/x86_64"
    out = sh(f"LD_LIBRARY_PATH={lib} {lib}/libshizuku.so --apk={apk}", timeout=90, check=False)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not server_pids():
        time.sleep(1)
    return out[-300:]


def read_prefs():
    for base in (f"/data/user_de/0/{PKG}/shared_prefs", f"/data/data/{PKG}/shared_prefs"):
        text = adb("shell", f"run-as {PKG} cat {base}/{SETTINGS_FILE}", check=False)
        if text.startswith("<?xml") or "<map" in text:
            return base, text
    return None, None


def set_pref(kind, key, value):
    """Edits the manager's own settings file (debug build, so run-as works); the app is stopped first."""
    adb("shell", "am", "force-stop", PKG)
    base, text = read_prefs()
    if base is None:
        base = f"/data/user_de/0/{PKG}/shared_prefs"
        text = "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n</map>\n"
    shown = str(value).lower() if kind == "boolean" else value
    entry = f'    <{kind} name="{key}" value="{shown}" />\n'
    text = re.sub(rf'\s*<{kind} name="{re.escape(key)}"[^>]*/>', "", text)
    text = text.replace("<map />", "<map>\n</map>").replace("</map>", entry + "</map>")
    adb("shell", f"run-as {PKG} sh -c 'cat > {base}/{SETTINGS_FILE}'", stdin=text)
    return base


def install_manager(apk, replace=False):
    args = ["install", "-g"] + (["-r"] if replace else []) + [apk]
    return adb(*args, timeout=180)


def authorize_client():
    adb("install", "-r", str(fixtures / "client.apk"), timeout=120)
    adb("shell", "am", "start", "-n", f"{CLIENT}/org.example.upgradeclient.ClientActivity", "--es", "mode", "request")
    allow = wait_ui(find_label("Allow all the time", PKG), "the manager's grant dialog", timeout=60)
    tap(allow)
    time.sleep(2)
    evidence.setdefault("grant_path", "manager dialog: Allow all the time")


def dismiss_adb_dialog_if_any():
    try:
        nodes = ui()
    except Exception:
        return
    for text in ("Always allow", "Allow"):
        hit = find_label(text, "com.android.systemui", exact=True)(nodes)
        if hit:
            tap(hit)
            return


def start_attempt_markers():
    """Counts of start attempts the manager logged since logcat was cleared (retry-loop evidence)."""
    text = adb("logcat", "-d", "-s", "ShizukuStateMachine:D", "AdbStartNotification:I", "BootCompleteReceiver:I", "AdbStartWorker:I", check=False)
    return {"starting_transitions": len(re.findall(r"\bSTARTING\b", text)),
            "background_start_unsupported": text.count("Background start not supported"),
            "start_skipped": text.count("Start skipped"),
            "boot_receiver_triggers": text.count("Triggered by"),
            "adb_start_worker_runs": text.count("doWork: runAttempt="),
            "lines": len(text.splitlines())}


# ---- scenarios --------------------------------------------------------------------------------

def prepare(scenario, old_apk, auto_restart, tracked_start):
    reset_device()
    adb("logcat", "-c", check=False)
    install_manager(old_apk)
    open_manager()
    time.sleep(8)
    if auto_restart is not None:
        set_pref("boolean", "auto_restart_after_update", auto_restart)
    if tracked_start:
        # What the manager itself writes when it starts a server (ShizukuStateMachine, at STARTING):
        # the version code of the build doing the starting. Simulated here because the emulator
        # cannot show adbd's consent dialog, so the manager's own ADB start cannot run in CI.
        set_pref("int", "server_started_build", OLD_VERSION)
    log(f"[{scenario}] starter: {start_server_with_shell_starter()!r}")
    expect(scenario, "server running before upgrade", bool(server_pids()))
    open_manager()
    time.sleep(6)
    authorize_client()


def scenario_opted_out(old_apk, new_apk, s="opted_out_tracked_start", tracked=True):
    prepare(s, old_apk, auto_restart=None, tracked_start=tracked)
    before = snapshot(s, "before-upgrade")
    expect(s, "client authorized before upgrade", (before["client"] or "").startswith("GRANTED"), before["client"])
    expect(s, "running code is the OLD build before upgrade", before["server"].get("running_code") == "old",
           f"running_code={before['server'].get('running_code')}")

    adb("logcat", "-c", check=False)
    log(f"[{s}] in-place install of new build: {install_manager(new_apk, replace=True)}")
    immediately = snapshot(s, "immediately-after-install")
    expect(s, "installed build is NEW", immediately["installed"]["version_code"] == NEW_VERSION,
           str(immediately["installed"]))
    expect(s, "same server process survives the replacement", immediately["server"].get("pid") == before["server"].get("pid")
           and immediately["server"].get("start_ticks") == before["server"].get("start_ticks"))
    expect(s, "running code is still the OLD build", immediately["server"].get("running_code") == "old",
           f"running_code={immediately['server'].get('running_code')}")
    expect(s, "running server's own APK differs from the installed APK",
           immediately["server"].get("class_path_is_installed_apk") is False)
    expect(s, "client keeps its grant across the replacement", (immediately["client"] or "").startswith("GRANTED"), immediately["client"])

    time.sleep(20)
    waited = snapshot(s, "after-20s-no-manager-open", with_client=False)
    expect(s, "no recovery ran without the manager open (opted out)", waited["server"].get("pid") == before["server"].get("pid"))
    evidence["scenarios"][s]["start_markers_after_install"] = start_attempt_markers()

    open_manager()
    try:
        wait_ui(find_label(SKEW_TEXT, PKG), "the restart prompt", timeout=60)
        prompt = True
    except AssertionError as e:
        prompt = False
        evidence["scenarios"][s]["prompt_failure"] = str(e)[:700]
    evidence["scenarios"][s]["manager_labels_with_old_server"] = manager_visible_labels()
    evidence["scenarios"][s]["start_markers_after_open"] = start_attempt_markers()
    if not tracked:
        # Gap G1 (#729): a server started outside the manager has no recorded build, so the manager
        # cannot tell it is old. Observed, not fixed here; the running-build ID proposal owns it.
        expect(s, "KNOWN GAP G1: no old-version prompt for a server started outside the manager (build unknown)",
               not prompt, "prompt shown" if prompt else "no prompt; old server keeps running")
        return
    expect(s, "manager says the running service is on the old version and offers Restart", prompt)
    time.sleep(45)
    stable = snapshot(s, "45s-after-prompt-no-click", with_client=False)
    expect(s, "no retry loop and no silent restart while the prompt is showing", stable["server"].get("pid") == before["server"].get("pid"))

    if prompt:
        tap(wait_ui(find_label("Restart", PKG, exact=True), "the Restart action", timeout=20))
    time.sleep(10)
    stopped = snapshot(s, "after-consented-stop", with_client=False)
    expect(s, "consented Restart ended the old server process",
           stopped["server"].get("start_ticks") != before["server"].get("start_ticks"))
    evidence["scenarios"][s]["manager_labels_after_stop"] = manager_visible_labels()
    # No test-assisted start (#729, lead correction): the Restart action itself now stops the old
    # server and starts one with the manager's own start method. Observe only; count the starts.
    time.sleep(60)
    evidence["scenarios"][s]["start_markers_after_restart_tap"] = start_attempt_markers()
    after = snapshot(s, "after-single-restart")
    expect(s, "exactly one start by the manager after the one Restart tap (no harness start)",
           evidence["scenarios"][s]["start_markers_after_restart_tap"]["starting_transitions"] == 1,
           str(evidence["scenarios"][s]["start_markers_after_restart_tap"]))
    expect(s, "new server process after the one restart", after["server"].get("running")
           and after["server"].get("start_ticks") != before["server"].get("start_ticks"))
    expect(s, "running code is the NEW build after restart", after["server"].get("running_code") == "new",
           f"running_code={after['server'].get('running_code')}")
    expect(s, "server APK equals the installed APK after restart", after["server"].get("class_path_is_installed_apk") is True)
    expect(s, "client still granted without a new prompt", (after["client"] or "").startswith("GRANTED"), after["client"])
    open_manager()
    time.sleep(8)
    evidence["scenarios"][s]["manager_labels_after_restart"] = manager_visible_labels()
    expect(s, "no restart prompt once the server runs the installed build",
           not any(SKEW_TEXT in t for t in manager_visible_labels()))
    evidence["scenarios"][s]["start_markers_final"] = start_attempt_markers()


def scenario_opted_in_auto_restart(old_apk, new_apk):
    """Opted in to "Restart after an update": one replacement, one restart, no loop (#729)."""
    s = "opted_in_auto_restart"
    prepare(s, old_apk, auto_restart=True, tracked_start=True)
    before = snapshot(s, "before-upgrade", )
    expect(s, "running code is the OLD build before upgrade", before["server"].get("running_code") == "old")
    adb("logcat", "-c", check=False)
    install_manager(new_apk, replace=True)
    immediately = snapshot(s, "immediately-after-install")
    expect(s, "old server still running right after install, before any recovery",
           immediately["server"].get("pid") == before["server"].get("pid") and immediately["server"].get("running_code") == "old")
    open_manager()
    time.sleep(40)
    after = snapshot(s, "40s-after-manager-open")
    evidence["scenarios"][s]["manager_labels_after_auto_restart"] = manager_visible_labels()
    first = start_attempt_markers()
    expect(s, "one restart replaced the server (new process, NEW build, APK equals installed)",
           after["server"].get("running") and after["server"].get("pid") != before["server"].get("pid")
           and after["server"].get("running_code") == "new" and after["server"].get("class_path_is_installed_apk") is True,
           json.dumps({k: after["server"].get(k) for k in ("pid", "running_code")}))
    expect(s, "client still granted without a new prompt", (after["client"] or "").startswith("GRANTED"), after["client"])
    time.sleep(90)
    later = snapshot(s, "130s-after-manager-open", with_client=False)
    second = start_attempt_markers()
    expect(s, "no retry loop: the server stayed the same and start attempts did not grow",
           later["server"].get("pid") == after["server"].get("pid")
           and second["starting_transitions"] <= first["starting_transitions"], f"{first} -> {second}")


# ---- main -------------------------------------------------------------------------------------

def main():
    global fixtures, out_dir
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", required=True, help="dir with old.apk, new.apk, client.apk, codes.json")
    ap.add_argument("--evidence", default="evidence")
    ap.add_argument("--scenarios", default="opted_out_tracked_start,opted_out_external_start,opted_in_auto_restart")
    args = ap.parse_args()
    fixtures = Path(args.fixtures)
    out_dir = Path(args.evidence)
    out_dir.mkdir(parents=True, exist_ok=True)
    serial = subprocess.run(["adb", "get-serialno"], capture_output=True, text=True).stdout.strip()
    if not re.fullmatch(r"emulator-\d+", serial):  # not an assert: python -O would drop it
        raise SystemExit(f"refusing to run on {serial!r}: emulators only")
    os.environ["ANDROID_SERIAL"] = serial

    global NEW_VERSION, OLD_VERSION
    meta = json.loads((fixtures / "codes.json").read_text())
    old_apk, new_apk = str(fixtures / "old.apk"), str(fixtures / "new.apk")
    HASHES.update({"old": sha256_file(old_apk), "new": sha256_file(new_apk)})
    NEW_VERSION = meta["new_version"]
    OLD_VERSION = meta["old_version"]
    evidence["fixtures"] = {"old_version": meta["old_version"], "new_version": meta["new_version"],
                            "old_sha256": HASHES["old"], "new_sha256": HASHES["new"],
                            "device": {"release": sh("getprop ro.build.version.release"), "sdk": sh("getprop ro.build.version.sdk"),
                                       "model": sh("getprop ro.product.model"), "serial": serial}}
    scenarios = {
        "opted_out_tracked_start": scenario_opted_out,
        "opted_out_external_start": lambda o, n: scenario_opted_out(o, n, s="opted_out_external_start", tracked=False),
        "opted_in_auto_restart": scenario_opted_in_auto_restart,
    }
    failed = False
    for name in args.scenarios.split(","):
        try:
            scenarios[name](old_apk, new_apk)
        except Exception as e:  # keep the evidence of what happened before the failure
            failed = True
            evidence["scenarios"].setdefault(name, {})["error"] = f"{type(e).__name__}: {e}"[:900]
            log(f"ERROR in {name}: {e}")
        (out_dir / "results.json").write_text(json.dumps(evidence, indent=2))
    failed = failed or any(not e["ok"] for e in evidence["expectations"])
    (out_dir / "results.json").write_text(json.dumps(evidence, indent=2))
    summary = ["# Upgrade experiment (#729) results", ""]
    summary += [f"- {'PASS' if e['ok'] else 'FAIL'} [{e['scenario']}] {e['name']} {e['detail']}" for e in evidence["expectations"]]
    (out_dir / "summary.md").write_text("\n".join(summary) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
