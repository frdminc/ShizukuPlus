#!/usr/bin/env python3
"""Dispatch ShizukuPlus Android checks from a trusted host. Never check out incoming code."""
import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import urlencode

GITHUB = "frdminc/ShizukuPlus"
FORGEJO = "djbclark/shizukuplus-ci"
FORGEJO_URL = "https://forgejo.mit.edu/" + FORGEJO
FJ_API = Path.home() / ".agents/skills/forgejo/scripts/forgejo-api"
BRANCH = "hyades"
WORKFLOW = "android.yml"
DEFAULT_DIR = Path.home() / ".local/state/shizukuplus-hyades"
RUN_STATES = {"waiting", "running", "blocked", "unknown"}
BAD_STATES = {"failure", "cancelled", "skipped"}


def sha(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{40}", value):
        raise ValueError("Expected a full Git SHA")
    return value


class ApiError(RuntimeError):
    def __init__(self, command, code):
        self.code = code
        self.command = command
        super().__init__(command + " failed" + (f" (HTTP {code})" if code else ""))


def api(argv, payload=None):
    result = subprocess.run(argv, input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, text=True, timeout=35)
    if result.returncode:
        code = re.search(r'HTTP (\d{3})', result.stderr)
        raise ApiError(Path(argv[0]).name, int(code[1]) if code else None)
    return json.loads(result.stdout)


def gh(path, payload=None, pages=False):
    args = ["gh", "api", "repos/" + GITHUB + "/" + path]
    if payload is not None:
        args += ["--method", "POST", "--input", "-"]
    if pages:
        args += ["--paginate", "--slurp"]
    return api(args, payload)


def fj(path, payload=None):
    args = [str(FJ_API), "POST" if payload is not None else "GET", "/repos/" + FORGEJO + "/" + path]
    if payload is not None:
        args += ["--yes", "--data", "@-"]
    return api(args, payload)


def branch_eligible(name):
    return name.startswith("ci/run/") and not name.startswith(("ci/run/managed-artifact-", "ci/run/legacy-portability-"))


def internal_pr(pr):
    return (pr["base"]["ref"] == "master" and
            (pr["head"].get("repo") or {}).get("full_name") == GITHUB)


def snapshot():
    """Current heads are authoritative, including when Actions is disabled."""
    refs = {}
    branches = {b["name"]: sha(b["commit"]["sha"]) for page in gh("branches?per_page=100", pages=True) for b in page}
    for name, head in branches.items():
        if branch_eligible(name):
            refs["branch:" + name] = ("branch", head, head)
    for page in gh("pulls?state=open&base=master&per_page=100", pages=True):
        for pr in page:
            if not internal_pr(pr):
                continue
            refs["pr:" + str(int(pr["number"]))] = ("pr", sha(pr["head"]["sha"]), sha(pr["base"]["sha"]))
    return refs


def ignored(path):
    return (path.endswith(".md") or path.startswith(("docs/", ".github/ISSUE_TEMPLATE/")) or
            ("/" not in path and path.startswith("LICENSE")))


def pr_eligible(ref, head):
    number = int(ref.split(":")[1])
    files = [f for page in gh(f"pulls/{number}/files?per_page=100", pages=True) for f in page]
    pr = gh(f"pulls/{number}")
    if sha(pr["head"]["sha"]) != head or pr["state"] != "open" or not internal_pr(pr):
        raise RuntimeError("PR changed while reading its files; retry on next tick")
    # A truncated diff cannot prove a docs-only change.
    return len(files) != pr["changed_files"] or any(
        not ignored(path) for f in files for path in (f["filename"], f.get("previous_filename", f["filename"])))


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def receipts(since, only_branch):
    # A narrow overlap handles GitHub indexing lag. Repeated receipts deduplicate in the journal.
    earlier = dt.datetime.fromisoformat(since.replace("Z", "+00:00")) - dt.timedelta(minutes=15)
    query = urlencode({"created": ">=" + earlier.strftime("%Y-%m-%dT%H:%M:%SZ"), "per_page": 100})
    for page in gh("actions/runs?" + query, pages=True):
        if page["total_count"] >= 1000:
            raise RuntimeError("Receipt window exceeds GitHub search cap; reconcile before advancing cursor")
        for run in page["workflow_runs"]:
            if only_branch and (run["event"] != "push" or run["head_branch"] != only_branch):
                continue
            path = run["path"].split("@")[0]
            if run["event"] == "push" and branch_eligible(run["head_branch"]) and path == ".github/workflows/ci-run.yml":
                yield ("branch", sha(run["head_sha"]), run["created_at"])
            elif (run["event"] == "pull_request" and path == ".github/workflows/pr-check.yml"
                  and (run.get("head_repository") or {}).get("full_name") == GITHUB):
                yield ("pr", sha(run["head_sha"]), run["created_at"])


def db_open(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS config (name TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS refs (ref TEXT PRIMARY KEY, head TEXT, base TEXT);
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, mode TEXT NOT NULL, head TEXT NOT NULL, base TEXT NOT NULL,
            phase TEXT NOT NULL, pin TEXT, run_id INTEGER, url TEXT, dispatch_after INTEGER, outcome TEXT,
            UNIQUE(mode,head,base));
        CREATE TABLE IF NOT EXISTS published (mode TEXT, head TEXT, status TEXT, PRIMARY KEY(mode,head));
    """)
    return db


def config(db, name):
    row = db.execute("SELECT value FROM config WHERE name=?", (name,)).fetchone()
    if row is None:
        raise RuntimeError("Relay is uninitialized; run init with the trusted workflow commit")
    return row[0]


def set_config(db, name, value):
    db.execute("INSERT OR REPLACE INTO config VALUES(?,?)", (name, value))


def live_refs(db):
    refs = snapshot()
    only = config(db, "only_branch")
    return {k: v for k, v in refs.items() if not only or k == "branch:" + only}


def verify_pin(pin):
    if sha(fj("branches/" + BRANCH)["commit"]["id"]) != sha(pin):
        raise ValueError("Control branch does not match the expected workflow revision")


def initialize(db, pin, only_branch=""):
    if db.execute("SELECT 1 FROM config").fetchone():
        raise RuntimeError("Relay is already initialized")
    verify_pin(pin)
    if only_branch and not branch_eligible(only_branch):
        raise ValueError("Pilot must name an eligible ci/run/ branch")
    start = now()
    with transaction(db):
        set_config(db, "pin", pin)
        set_config(db, "only_branch", only_branch)
        set_config(db, "start", start)
        set_config(db, "cursor", start)
        for ref, (_, head, base) in live_refs(db).items():
            db.execute("INSERT INTO refs VALUES(?,?,?)", (ref, head, base))


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def discover(db, refs, paused=False):
    until = now()
    seen = {r["ref"]: (r["head"], r["base"]) for r in db.execute("SELECT * FROM refs")}
    eligible = []
    heads = {(mode, head) for mode, head, _ in refs.values()}
    for ref, (mode, head, base) in refs.items():
        if paused:
            break
        if ref in seen and seen[ref][0] == head and (mode == "branch" or seen[ref][1] == base):
            continue
        if mode == "branch" or pr_eligible(ref, head):
            eligible.append((mode, head, base))
    historical = []
    if not paused:
        try:
            historical = [(m, h) for m, h, created in receipts(config(db, "cursor"), config(db, "only_branch"))
                          if created > config(db, "start") and (m, h) not in heads]
        except ApiError as exc:
            if exc.code not in (403, 404):
                raise
            # Current PR and branch heads are still actionable when Actions is disabled.
            # Keep the receipt cursor for reconciliation when its API becomes available.
            until = config(db, "cursor")
            print("GitHub Actions receipts unavailable; using current repository refs", file=sys.stderr)
    with transaction(db):
        for mode, head, base in eligible:
            # The branch job checks the pushed tree. Two refs pointing at it share one build.
            if mode == "branch":
                prior = db.execute("SELECT id,phase FROM jobs WHERE mode=? AND head=? ORDER BY id LIMIT 1",
                                   (mode, head)).fetchone()
                if prior:
                    if prior["phase"] == "obsolete":
                        db.execute("UPDATE jobs SET phase=coalesce(outcome,'queued') WHERE id=?", (prior["id"],))
                    continue
            db.execute("""INSERT INTO jobs(mode,head,base,phase) VALUES(?,?,?,'queued')
                          ON CONFLICT(mode,head,base) DO UPDATE SET phase=coalesce(outcome,'queued')
                          WHERE phase='obsolete'""", (mode, head, base))
        for mode, head in historical:
            if not db.execute("SELECT 1 FROM jobs WHERE mode=? AND head=?", (mode, head)).fetchone():
                db.execute("INSERT INTO jobs(mode,head,base,phase) VALUES(?,?,?,'obsolete')", (mode, head, head))
        db.execute("DELETE FROM refs")
        db.executemany("INSERT INTO refs VALUES(?,?,?)", ((r, h, b) for r, (_, h, b) in refs.items()))
        set_config(db, "cursor", until)


def current(job, refs):
    return any(m == job["mode"] and h == job["head"] and (m == "branch" or b == job["base"])
               for m, h, b in refs.values())


def inputs(job):
    return {"source_sha": job["head"], "base_sha": job["base"], "mode": job["mode"]}


def matches(job, run):
    payload = run.get("event_payload")
    if isinstance(payload, str):
        payload = json.loads(payload)
    return (run["workflow_id"] == WORKFLOW and run["commit_sha"] == job["pin"] and
            run["trigger_event"] == "workflow_dispatch" and run["prettyref"] == BRANCH and
            run["trigger_user"]["login"] == "djbclark" and
            isinstance(payload, dict) and payload.get("inputs") == inputs(job) and
            payload.get("ref") == "refs/heads/" + BRANCH and
            payload.get("workflow") == ".forgejo/workflows/" + WORKFLOW and
            run["repository"]["full_name"] == FORGEJO)


def run_url(run):
    expected = FORGEJO_URL + "/actions/runs/" + str(int(run["index_in_repo"]))
    if run["html_url"] != expected:
        raise ValueError("Unexpected Forgejo run URL")
    return expected


def dispatch(db, job):
    if job["mode"] == "branch" and job["base"] != job["head"]:
        # Only an unsent intent can be repaired. Keep sent input tuples immutable for recovery.
        db.execute("UPDATE jobs SET base=head WHERE id=? AND phase='queued'", (job["id"],))
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
    pin = config(db, "pin")
    if sha(fj("branches/" + BRANCH)["commit"]["id"]) != pin:
        raise RuntimeError("Trusted workflow branch moved; review and update the installed relay pin")
    # Commit intent BEFORE the POST. A lost response is recovered by identity, never by a second POST.
    latest = fj("actions/runs?limit=1")["workflow_runs"]
    after = max((int(run["id"]) for run in latest), default=0)
    db.execute("UPDATE jobs SET phase='sending',pin=?,dispatch_after=? WHERE id=?", (pin, after, job["id"]))
    try:
        data = fj(f"actions/workflows/{WORKFLOW}/dispatches",
                  {"ref": BRANCH, "inputs": inputs(job), "return_run_info": True})
    except ApiError as exc:
        if exc.code in (400, 401, 403, 404, 405, 422):
            db.execute("UPDATE jobs SET phase='rejected' WHERE id=?", (job["id"],))
        raise
    run_id = int(data["id"])
    if run_id <= after:
        raise ValueError("Invalid Forgejo dispatch result")
    db.execute("UPDATE jobs SET phase='running',run_id=? WHERE id=?", (run_id, job["id"]))


def recover(db, job):
    matches_found = []
    page = 1
    while True:
        query = urlencode({"head_sha": job["pin"], "workflow_id": WORKFLOW, "event": "workflow_dispatch",
                           "limit": 50, "page": page})
        runs = fj("actions/runs?" + query)["workflow_runs"]
        matches_found.extend(r for r in runs if int(r["id"]) > job["dispatch_after"] and matches(job, r))
        if len(runs) < 50:
            break
        page += 1
    if len(matches_found) != 1:
        db.execute("UPDATE jobs SET phase='uncertain' WHERE id=?", (job["id"],))
        raise RuntimeError("Uncertain dispatch: waiting for exactly one matching Forgejo run; no automatic retry")
    db.execute("UPDATE jobs SET phase='running',run_id=? WHERE id=?", (int(matches_found[0]["id"]), job["id"]))


def observe(db, job):
    run = fj(f"actions/runs/{job['run_id']}")
    if int(run["id"]) != job["run_id"] or not matches(job, run):
        raise ValueError("Run identity disagrees with dispatch journal")
    url = run_url(run)
    status = run["status"]
    if status in RUN_STATES:
        phase = "running"
    elif status in BAD_STATES:
        phase = "failed"
    elif status == "success":
        jobs = fj(f"actions/runs/{job['run_id']}/jobs")
        complete = (len(jobs) == 1 and jobs[0]["name"] == "android" and jobs[0]["status"] == "success"
                    and int(jobs[0]["run_id"]) == job["run_id"])
        valid_base = job["mode"] == "pr" or job["base"] == job["head"]
        phase = "passed" if complete and valid_base else "failed"
    else:
        raise ValueError("Unknown Forgejo run state")
    outcome = phase if phase in ("passed", "failed") else None
    db.execute("UPDATE jobs SET phase=?,url=?,outcome=? WHERE id=?", (phase, url, outcome, job["id"]))


def publish(db, job, state, description):
    payload = {"context": "hyades/android-" + job["mode"], "state": state, "description": description}
    if job["url"]:
        payload["target_url"] = job["url"]
    value = json.dumps(payload, sort_keys=True)
    key = (job["mode"], job["head"])
    prev = db.execute("SELECT status FROM published WHERE mode=? AND head=?", key).fetchone()
    if prev and prev[0] == value:
        return
    gh("statuses/" + sha(job["head"]), payload)
    db.execute("INSERT OR REPLACE INTO published VALUES(?,?,?)", (*key, value))


def report(db, refs):
    # Same SHA, new PR base: the active result wins over its superseded predecessor.
    chosen = {}
    for job in db.execute("SELECT * FROM jobs ORDER BY id"):
        key = (job["mode"], job["head"])
        if key not in chosen or current(job, refs) or not current(chosen[key], refs):
            chosen[key] = job
    for job in chosen.values():
        phase = job["phase"]
        if not current(job, refs) or phase == "obsolete":
            # A completed success remains evidence on that old SHA. Never admit
            # an in-flight result after its PR or branch has moved.
            if phase == "passed":
                continue
            publish(db, job, "error", "Revision superseded")
        elif phase == "passed":
            publish(db, job, "success", "Android checks passed on Hyades")
        elif phase == "rejected":
            publish(db, job, "error", "Forgejo rejected the workflow dispatch")
        elif phase == "uncertain":
            publish(db, job, "error", "Dispatch receipt uncertain; relay is reconciling")
        elif phase == "paused":
            publish(db, job, "error", "Relay paused before dispatch")
        elif phase == "missing":
            publish(db, job, "error", "Forgejo run missing; relay is waiting for reconciliation")
        elif phase == "failed":
            publish(db, job, "failure", "Android checks failed on Hyades")
        else:
            publish(db, job, "pending", "Waiting for Hyades Android checks")


def tick(db, paused=False):
    refs = live_refs(db)
    discover(db, refs, paused)
    for job in db.execute("SELECT * FROM jobs WHERE phase='queued'").fetchall():
        if paused:
            db.execute("UPDATE jobs SET phase='paused' WHERE id=?", (job["id"],))
        elif not current(job, refs):
            db.execute("UPDATE jobs SET phase='obsolete' WHERE id=?", (job["id"],))
    report(db, refs)
    active = db.execute("SELECT * FROM jobs WHERE phase IN ('sending','uncertain','running','missing')").fetchall()
    if len(active) > 1:
        raise RuntimeError("Multiple active runs in the dispatch journal")
    if active:
        job = active[0]
        if job["phase"] in ("sending", "uncertain"):
            try:
                recover(db, job)
            finally:
                report(db, refs)
        else:
            try:
                # Keep the last validated state if GitHub is unavailable at completion.
                # A process death between the run read and the head read cannot admit a success.
                with transaction(db):
                    observe(db, job)
                    phase = db.execute("SELECT phase FROM jobs WHERE id=?", (job["id"],)).fetchone()[0]
                    if phase in ("passed", "failed"):
                        refs = live_refs(db)
                        if not current(job, refs):
                            db.execute("UPDATE jobs SET phase='obsolete' WHERE id=?", (job["id"],))
            except ApiError as exc:
                if exc.command == "forgejo-api" and exc.code == 404:
                    db.execute("UPDATE jobs SET phase='missing' WHERE id=?", (job["id"],))
                    report(db, refs)
                raise
            report(db, refs)
        return
    job = db.execute("SELECT * FROM jobs WHERE phase='queued' ORDER BY id LIMIT 1").fetchone()
    if job:
        refs = live_refs(db)
        if not current(job, refs):
            db.execute("UPDATE jobs SET phase='obsolete' WHERE id=?", (job["id"],))
            report(db, refs)
            return
        dispatch(db, job)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_DIR)
    subs = parser.add_subparsers(dest="command")
    init = subs.add_parser("init", help="Pin the reviewed controller and baseline current GitHub revisions")
    init.add_argument("--workflow-sha", required=True)
    init.add_argument("--only-branch", default="", help="Isolate a pilot journal to one exact ci/run/ ref")
    pin = subs.add_parser("repin", help="Adopt a reviewed new controller revision for future dispatches")
    pin.add_argument("--workflow-sha", required=True)
    subs.add_parser("tick")
    subs.add_parser("status")
    args = parser.parse_args()
    os.umask(0o077)
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.state_dir / "relay.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        db = db_open(args.state_dir / "relay.sqlite3")
        try:
            if args.command == "init":
                initialize(db, args.workflow_sha, args.only_branch)
            elif args.command == "repin":
                config(db, "pin")
                verify_pin(args.workflow_sha)
                set_config(db, "pin", args.workflow_sha)
            elif args.command == "status":
                print(json.dumps([dict(j) for j in db.execute("SELECT * FROM jobs ORDER BY id")]))
            else:
                config(db, "pin")
                tick(db, paused=(args.state_dir / "paused").exists())
        finally:
            db.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error, KeyError) as exc:
        sys.exit(str(exc))
