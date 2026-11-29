#!/usr/bin/env python3
"""Exercise signer enrollment through the installed manager on a disposable emulator."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

MANAGER = "moe.shizuku.privileged.api"
FIXTURE = "org.example.profilecanary."
ACTIVITY = "org.example.profilecanary.ClientActivity"
SETTINGS = "af.shizuku.manager.settings.SettingsActivity"
PICK = "Select an installed app"
EMPTY = "No signing certificates enrolled"


def adb(*args, timeout=45):
    result = subprocess.run(["adb", "-s", os.environ["ANDROID_SERIAL"], *map(str, args)],
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"adb {args[:3]} failed ({result.returncode}): {(result.stderr or result.stdout)[-900:]}")
    return result.stdout.strip()


def sh(*args):
    return adb("shell", *args)


def ui():
    path = "/data/local/tmp/profile-canary-window.xml"
    # exec-out has no controlling tty. Never reuse a stale window after a failed dump.
    sh("rm", "-f", path)
    report = adb("shell", "uiautomator", "dump", path, timeout=18)
    if "dumped to:" not in report:
        raise ValueError("window snapshot unavailable")
    raw = adb("exec-out", "cat", path)
    start = raw.find("<?xml")
    end = raw.rfind("</hierarchy>")
    if start < 0 or end < 0:
        raise ValueError("no UI hierarchy")
    return [n.attrib for n in ET.fromstring(raw[start:end + len("</hierarchy>")]).iter("node")]


def label(n):
    return n.get("text") or n.get("content-desc", "")


def has(text, package=MANAGER):
    return lambda n: n.get("package") == package and label(n).casefold() == text.casefold()


def is_dialog(nodes, app_label):
    return (any(has("Deny")(n) for n in nodes)
            and any(has("Allow all the time")(n) for n in nodes)
            and any(n["package"] == MANAGER and app_label in label(n) for n in nodes))


def wait(condition, description, timeout=36):
    deadline = time.monotonic() + timeout
    last = []
    while time.monotonic() < deadline:
        try:
            last = ui()
        except (ValueError, ET.ParseError, subprocess.TimeoutExpired):
            continue
        if any(has("Allow wireless debugging on this network?", "com.android.systemui")(n) for n in last):
            tap(next(n for n in last if has("Cancel", "com.android.systemui")(n)))
            continue
        value = condition(last)
        if value:
            return value
        time.sleep(0.35)
    shown = [f"{n.get('package')}: {label(n)[:110]}" for n in last if label(n)]
    raise AssertionError(f"Timed out waiting for {description}. Visible labels: {shown[:25]}")


def seek(predicate, description, scroll=False):
    def match(nodes):
        return next((n for n in nodes if predicate(n) and n.get("enabled") == "true"), None)
    if not scroll:
        return wait(match, description)
    previous = None
    for _ in range(80):
        nodes = wait(lambda x: x, "visible application window")
        hit = match(nodes)
        if hit:
            return hit
        scroller = next((n for n in nodes if n.get("scrollable") == "true"), None)
        if not scroller:
            return wait(match, description)
        sig = tuple(label(n) for n in nodes if label(n))
        if previous == sig:
            raise AssertionError(f"Reached bottom searching for {description}. Last labels: {sig[-7:]}")
        previous = sig
        x1, y1, x2, y2 = bounds(scroller)
        x = (x1 + x2) // 2
        sh("input", "swipe", x, y1 + (y2-y1)*4//5, x, y1 + (y2-y1)//5, 350)
        time.sleep(.35)
    raise AssertionError(f"Too many pages searching for {description}")


def bounds(n):
    coords = list(map(int, re.findall(r"\d+", n["bounds"])))
    assert len(coords) == 4 and coords[2] > coords[0] and coords[3] > coords[1], n["bounds"]
    return coords


def tap(n):
    x1,y1,x2,y2 = bounds(n)
    sh("input", "tap", (x1+x2)//2, (y1+y2)//2)


def open_policy(user):
    # The manager exposes SettingsActivity with the same highlight_key its settings search uses.
    start_activity(user, MANAGER + "/" + SETTINGS, "highlight_key", "cert_pick_app")
    nodes = wait(lambda nodes: nodes if any(n["package"] == MANAGER and
                 (has(PICK)(n) or has("Settings")(n) or has("Trusted signing certificates")(n)) for n in nodes)
                 else None, "manager settings")
    if not any(has(PICK)(n) for n in nodes):
        # Settings startup can briefly show the root fragment before the highlight transaction.
        try:
            wait(lambda ns: next((n for n in ns if has(PICK)(n)), None), "certificate page", timeout=5)
        except AssertionError:
            tap(seek(has("Trusted signing certificates"), "certificate settings row", scroll=True))
    seek(has(PICK), "confirmed policy (enabled package picker)")


def start_activity(user, component, key, value):
    result = sh("am", "start", "--user", user, "-f", "0x10008000", "-n", component, "--es", key, value)
    if "Error" in result or "Exception" in result:
        raise RuntimeError(f"Cannot launch {component} for {user}: {result[-700:]}")


def confirm_dialog(title, button, digest, source=None):
    def confirmed(ns):
        if not any(has(title)(n) for n in ns):
            return None
        message = next((label(n) for n in ns if n["package"] == MANAGER and digest in label(n)), "")
        if not message or (source and (source not in message or "future app" not in message or "this Android profile" not in message)):
            return None
        return next((n for n in ns if has(button)(n) and n["enabled"] == "true"), None)
    tap(wait(confirmed, f"{title} with expected fingerprint and scope"))


def enroll(user, digest):
    open_policy(user)
    seek(has(EMPTY), "empty enrolled list")
    tap(seek(has(PICK), "enabled package picker"))
    seek(has("Cancel"), "installed-app list")
    tap(seek(has(FIXTURE + "seed"), "seed package", scroll=True))
    confirm_dialog("Trust this signing certificate?", "Trust certificate", digest, FIXTURE+"seed")
    seek(has(digest), "enrolled fingerprint")
    seek(has(PICK), "server-confirmed enrollment")


def revoke(user, digest):
    open_policy(user)
    tap(seek(has(digest), "enrolled signer for removal"))
    confirm_dialog("Remove trust for this certificate?", "Remove certificate", digest)
    seek(has(EMPTY), "empty list after revocation")
    seek(has(PICK), "server-confirmed removal")


def client(user, kind, mode, expect, deny=False):
    pkg = FIXTURE + kind
    app_label = "Canary " + kind.title()
    sh("am", "force-stop", "--user", user, pkg)
    start_activity(user, pkg + "/" + ACTIVITY, "mode", mode)
    def observe(ns):
        if is_dialog(ns, app_label):
            return "PROMPT"
        return next((label(n) for n in ns if n["package"] == pkg and label(n) in {"GRANTED", "DENIED", "ERROR"}), None)
    actual = wait(observe, f"{pkg} user {user} {mode} result", timeout=45)
    assert actual == expect, f"{user}/{kind} {mode}: expected {expect}, got {actual}"
    if deny:
        tap(seek(has("Deny"), "real manager denial button"))
        wait(lambda ns: observe(ns) == "DENIED", f"{pkg} denial callback")


def install(user, apk):
    r = adb("install", "--user", user, "-r", apk)
    assert "Success" in r, f"install {apk.name} for {user}: {r}"


def restart():
    old = sh("pidof", "shizuku_plus_server").split()
    path = sh("pm", "path", "--user", "0", MANAGER)
    assert re.fullmatch(r"package:/data/app/[\w.=/~+-]+/base\.apk", path), "unexpected manager APK path"
    apk = path.removeprefix("package:")
    abi = sh("getprop", "ro.product.cpu.abi")
    sub = {"x86_64":"x86_64", "arm64-v8a":"arm64"}[abi]
    lib = str(Path(apk).parent / "lib" / sub)
    sh(f"LD_LIBRARY_PATH={lib} {lib}/libshizuku.so --apk={apk}")
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            pid = sh("pidof", "shizuku_plus_server").split()
            if pid and not set(pid).intersection(old):
                return
        except RuntimeError:
            pass
        time.sleep(.5)
    raise AssertionError("server did not restart with a fresh PID")


def run(profile, fixtures):
    assert re.fullmatch(r"emulator-\d+", os.environ.get("ANDROID_SERIAL","")), "requires disposable emulator serial"
    assert sh("getprop", "ro.boot.qemu") == "1" and profile > 0
    assert sh("am", "get-current-user") == "0"
    assert "RUNNING_UNLOCKED" in sh("am", "get-started-user-state", profile)
    digest = (fixtures/"trusted.sha256").read_text().strip().upper()
    other = (fixtures/"other.sha256").read_text().strip().upper()
    assert re.fullmatch("[A-F0-9]{64}", digest) and re.fullmatch("[A-F0-9]{64}", other) and other != digest
    digest = ":".join(digest[i:i+2] for i in range(0,64,2))
    for u in [0, profile]:
        assert FIXTURE + "later" not in sh("pm", "list", "packages", "--user", u)
        install(u, fixtures/"seed.apk")
    client(0, "seed", "request", "PROMPT", deny=True)
    client(0, "seed", "check", "DENIED")
    print("PASS explicit denial before enrollment", flush=True)
    enroll(0, digest)
    client(0, "seed", "check", "GRANTED")
    for u in [0, profile]:
        install(u, fixtures/"later.apk")
    client(0, "later", "request", "GRANTED")
    print("PASS existing and newly installed matching clients; no per-app confirmation", flush=True)
    install(0, fixtures/"other.apk")
    client(0, "other", "request", "PROMPT", deny=True)
    client(0, "other", "check", "DENIED")
    print("PASS unrelated signer requires confirmation and denial survives rebind", flush=True)
    client(profile, "later", "check", "DENIED")
    client(profile, "later", "request", "PROMPT", deny=True)
    print("PASS owner enrollment does not cross managed profile", flush=True)
    enroll(profile, digest)
    client(profile, "later", "check", "GRANTED")
    revoke(0, digest)
    client(0, "seed", "check", "DENIED")
    client(0, "later", "request", "PROMPT", deny=True)
    client(profile, "later", "check", "GRANTED")
    print("PASS owner revocation restores denial and leaves work profile enrolled", flush=True)
    restart()
    # Reconnect both normal managers; each must reconcile its own persisted policy.
    open_policy(0)
    seek(has(EMPTY), "owner stays revoked after server restart")
    open_policy(profile)
    seek(has(digest), "work policy persists through server restart")
    client(0, "later", "check", "DENIED")
    client(profile, "later", "check", "GRANTED")
    print("PASS independent policies after server restart and client rebind", flush=True)
    revoke(profile, digest)
    client(profile, "later", "check", "DENIED")
    client(profile, "seed", "request", "PROMPT", deny=True)
    print("PASS managed-profile revocation; both profiles clean", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True, type=int)
    parser.add_argument("--fixtures", required=True, type=Path)
    args = parser.parse_args()
    run(args.profile, args.fixtures)
