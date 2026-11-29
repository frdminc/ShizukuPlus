"""Verify the real signed r2895 Drop-In upgrades itself in a clean hosted emulator."""

import os
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

PKG = "moe.shizuku.privileged.api"
EXPECTED_APK = "f6d81c6032841257cd5b94d224dba0bd75f69aa1fa9e57c84eac5a6aa99aec33"
TARGET = "13.7.0.r3480"


def adb(*args):
    return subprocess.check_output(["adb", *map(str, args)], text=True, timeout=30).strip()


def shell(*args):
    return adb("shell", *args)


def visible():
    # /dev/tty can append tool status to the XML document.
    raw = adb("exec-out", "uiautomator", "dump", "/dev/tty")
    begin, end = raw.find("<?xml"), raw.rfind("</hierarchy>")
    if begin < 0 or end < 0:
        return []
    return [n.attrib for n in ET.fromstring(raw[begin:end + len("</hierarchy>")]).iter("node")]


def matches(n, text):
    return any(n.get(attr, "").casefold() == text.casefold() for attr in ("text", "content-desc"))


def bounds(node):
    return tuple(map(int, re.findall(r"\d+", node["bounds"])))


def wait_label(text, *, package=None, scroll=False, timeout=50):
    end = time.monotonic() + timeout
    labels = []
    while time.monotonic() < end:
        nodes = visible()
        labels = [n["text"] for n in nodes if n.get("text")]
        for n in nodes:
            if (package is None or n["package"] == package) and matches(n, text) and n["enabled"] == "true":
                return n
        if scroll:
            scroller = next((n for n in nodes if n.get("scrollable") == "true"), None)
            if scroller:
                x1, y1, x2, y2 = bounds(scroller)
                x = (x1 + x2) // 2
                shell("input", "swipe", x, y1 + (y2 - y1) * 4 // 5, x, y1 + (y2 - y1) // 5, 420)
        time.sleep(0.4)
    raise AssertionError(f"Waiting for {text!r}, visible text: {labels[:30]}")


def tap(n):
    x1, y1, x2, y2 = bounds(n)
    shell("input", "tap", (x1 + x2) // 2, (y1 + y2) // 2)


def identity():
    package = shell("dumpsys", "package", PKG)
    def field(pattern):
        match = re.search(pattern, package)
        if not match:
            raise AssertionError(f"Missing package field {pattern}")
        return match[1]
    return (field(r"\bversionCode=(\d+)"), field(r"\bfirstInstallTime=([^\r\n]+)"),
            field(r"\b(?:userId|appId)=(\d+)"))


def run():
    serial = adb("get-serialno")
    assert os.getenv("GITHUB_ACTIONS") == "true" and re.fullmatch(r"emulator-\d+", serial)
    assert shell("getprop", "ro.boot.qemu") == "1"
    assert shell("pm", "list", "packages", PKG) == "", "Expected a fresh emulator"
    # Initial setup is the sole adb install. The updated APK must come from the old app.
    assert "Success" in adb("install", "-g", Path(os.environ["RUNNER_TEMP"]) / "old.apk")
    old, first_install, app_id = identity()
    assert old == "2895", old
    print("PASS installed published r2895 Drop-In, package", PKG, "app ID", app_id)

    # A user can allow Shizuku to open the system package installer in Special app access.
    shell("am", "start", "-W", "-a", "android.settings.MANAGE_UNKNOWN_APP_SOURCES", "-d", "package:" + PKG)
    tap(wait_label("Allow from this source", package="com.android.settings"))
    assert "allow" in shell("cmd", "appops", "get", PKG, "REQUEST_INSTALL_PACKAGES")

    shell("am", "start", "-W", "-n", PKG + "/af.shizuku.manager.settings.SettingsActivity")
    tap(wait_label("About", package=PKG, scroll=True))
    tap(wait_label("Check for update", package=PKG))
    wait_label("Update Available", package=PKG)
    wait_label(f"A new version {TARGET} is available for download.", package=PKG)
    tap(wait_label("Download", package=PKG))
    print("PASS r2895 offered the stable r3480 download through its own updater")

    shell("cmd", "statusbar", "expand-notifications")
    tap(wait_label("Update ready to install", package="com.android.systemui", timeout=100))
    update = wait_label("Update")
    assert update["package"] in {"com.android.packageinstaller", "com.google.android.packageinstaller",
                                 "com.android.permissioncontroller", "com.google.android.permissioncontroller"}, update["package"]
    tap(update)
    print("PASS tapped the signed updater notification and Android installer update confirmation")
    end = time.monotonic() + 70
    while time.monotonic() < end:
        if identity()[0] == "3480":
            break
        time.sleep(1)
    assert identity() == ("3480", first_install, app_id), identity()
    package_path = shell("pm", "path", PKG).removeprefix("package:")
    assert re.fullmatch(r"/data/app/[\w./=~+-]+/base\.apk", package_path), package_path
    actual = shell("sha256sum", package_path).split()[0]
    assert actual == EXPECTED_APK, actual
    print("PASS canonical ShizukuPlus r3480 installed in place; first-install time and app ID preserved;", actual)


if __name__ == "__main__":
    try:
        run()
    except Exception:
        print("Recent diagnostic lines from the signed app and Android installer:")
        logs = adb("logcat", "-d", "-t", "1400")
        for line in [line for line in logs.splitlines() if any(
                word in line for word in ("UpdateVerifier", "UpdateManager", "UpdateChecker",
                                          "PackageInstaller", "DownloadManager", "FATAL EXCEPTION"))][-45:]:
            print(line)
        raise
