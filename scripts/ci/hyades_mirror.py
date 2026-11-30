#!/usr/bin/env python3
"""Fleet-watch drop-in. Mirror master/fleet objects without creating Actions branches."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SOURCE = "https://github.com/frdminc/ShizukuPlus.git"
DEST = "https://forgejo.mit.edu/djbclark/shizukuplus-ci.git"
PUSH_GIT = Path.home() / ".agents/skills/forgejo/scripts/git-forgejo"
# Borrow existing objects during this invocation only. Never update this checkout.
LOCAL_OBJECTS = Path.home() / "src/ShizukuPlus/.git/objects"
NAMES = ("master", "fleet")
HEADS = "refs/heads/"
MIRRORS = "refs/mirrors/github/"


def git(*args, cwd="/", executable="git", optional=False, input_text=""):
    # An ambient repository, hook or URL rewrite must not redirect broker-backed git.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "FORGEJO_"))}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run([executable, "-c", "core.hooksPath=/dev/null",
                             "-c", "credential.helper=", "-c", "http.followRedirects=false",
                             *args], cwd=cwd, env=env, input=input_text,
                            capture_output=True, text=True, timeout=50)
    if optional and result.returncode == 1:
        return None
    if result.returncode:
        # The push wrapper may have held credentials. Report the operation, never its output.
        raise RuntimeError(f"git {args[0]} failed (exit {result.returncode})")
    return result.stdout.strip()


def tips(url, prefix):
    refs = {prefix + name: name for name in NAMES}
    rows = git("ls-remote", "--refs", url, *refs)
    result = {}
    for row in rows.splitlines():
        oid, _, ref = row.partition("\t")
        if (ref not in refs or refs[ref] in result or not re.fullmatch("[0-9a-f]{40}", oid)
                or oid == "0" * 40):
            raise RuntimeError(f"unexpected ref advertisement on {url}")
        result[refs[ref]] = oid
    if set(result) != set(NAMES):
        raise RuntimeError(f"missing required {prefix} reference on {url}")
    return result


def sync():
    source = tips(SOURCE, HEADS)
    dest = tips(DEST, MIRRORS)
    if source == dest:
        return False

    with tempfile.TemporaryDirectory(prefix="shizukuplus-mirror-") as repository:
        git("init", "--bare", "--quiet", "--template=", repository)
        if LOCAL_OBJECTS.is_dir():
            alternates = Path(repository) / "objects/info/alternates"
            alternates.write_text(str(LOCAL_OBJECTS.resolve()) + "\n")
        # Advertise known old commits to keep the transfer incremental without
        # retaining a second object database. Missing objects are fetched normally.
        old_oids = sorted(set(dest.values()))
        objects = git("cat-file", "--batch-check=%(objectname) %(objecttype)",
                      cwd=repository, input_text="\n".join(old_oids) + "\n")
        negotiation = ["--negotiation-tip=" + oid for oid in old_oids
                       if oid + " commit" in objects.splitlines()]
        specs = [f"{HEADS}{name}:{HEADS}{name}" for name in NAMES]
        git("fetch", "--atomic", "--no-tags", "--no-write-fetch-head",
            "--no-recurse-submodules", *negotiation, SOURCE, *specs, cwd=repository)
        for name in NAMES:
            new = git("rev-parse", HEADS + name + "^{commit}", cwd=repository)
            if new != source[name]:
                raise RuntimeError(f"GitHub {name} changed during fetch; retry next pass")
            if git("merge-base", "--is-ancestor", dest[name], new,
                   cwd=repository, optional=True) is None:
                raise RuntimeError(f"refusing non-fast-forward {MIRRORS}{name}")
        if tips(SOURCE, HEADS) != source:
            raise RuntimeError("GitHub refs changed before push; retry next pass")

        leases = [f"--force-with-lease={MIRRORS}{name}:{dest[name]}" for name in NAMES]
        specs = [f"{source[name]}:{MIRRORS}{name}" for name in NAMES]
        git("push", "--atomic", "--no-follow-tags", "--recurse-submodules=no",
            *leases, DEST, *specs, cwd=repository, executable=PUSH_GIT)
    if tips(DEST, MIRRORS) != source:
        raise RuntimeError("Forgejo readback did not match the pushed GitHub commits")
    if tips(SOURCE, HEADS) != source:
        raise RuntimeError("GitHub refs advanced during push; retry next pass")
    return True


if __name__ == "__main__":
    try:
        if sync():
            print("ShizukuPlus master and fleet source mirrors verified")
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        print(f"ShizukuPlus mirror: {error}", file=sys.stderr)
        sys.exit(1)
