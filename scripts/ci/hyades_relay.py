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
    return (pr["base"]["ref"] in ("master", "fleet") and
            (pr["head"].get("repo") or {}).get("full_name") == GITHUB)


def snapshot():
    """Current heads are authoritative, including when Actions is disabled."""
    refs = {}
    branches = {b["name"]: sha(b["commit"]["sha"]) for page in gh("branches?per_page=100", pages=True) for b in page}
    for name, head in branches.items():
        if branch_eligible(name):
            refs["branch:" + name] = ("branch", head, head)
    for pr in open_gate_prs():
        if internal_pr(pr):
            key = ("fleet-pr:" if pr["base"]["ref"] == "fleet" else "pr:") + str(int(pr["number"]))
            refs[key] = ("pr", sha(pr["head"]["sha"]), sha(pr["base"]["sha"]))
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
        CREATE TABLE IF NOT EXISTS terminal_refresh (job_id INTEGER PRIMARY KEY, sequence INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS diffs (number INTEGER, head TEXT, base TEXT, code INTEGER, PRIMARY KEY(number,head,base));
        CREATE TABLE IF NOT EXISTS gate_heads_v2 (target TEXT,head TEXT,identity TEXT NOT NULL,PRIMARY KEY(target,head));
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
    return {k: v for k, v in refs.items() if (not only or k == "branch:" + only)
            and (not k.startswith("fleet-pr:") or required_blob(db))}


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
        if mode == "branch" or (not required_blob(db) and pr_eligible(ref, head)):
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


def run_evidence(job):
    if not job["run_id"]:
        raise ValueError("Missing dispatch run ID")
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
        if (len(jobs) != 1 or jobs[0]["name"] != "android" or int(jobs[0]["run_id"]) != job["run_id"]):
            phase = "incomplete"
        elif jobs[0]["status"] in RUN_STATES:
            phase = "running"
        else:
            valid_base = job["mode"] == "pr" or job["base"] == job["head"]
            phase = "passed" if jobs[0]["status"] == "success" and valid_base else "failed"
    else:
        raise ValueError("Unknown Forgejo run state")
    if job["url"] and url != job["url"]:
        raise ValueError("Forgejo run URL changed")
    return phase, url


def observe(db, job):
    phase, url = run_evidence(job)
    if phase == "incomplete":
        phase = "failed"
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


def refreshed_verdict(job):
    """Recheck completed work without placing it back into the dispatch queue."""
    try:
        phase, url = run_evidence(job)
    except ApiError as exc:
        if exc.code == 404:
            return ("error", "Forgejo evidence is missing", job["url"])
        return ("pending", "Forgejo evidence unavailable; relay will retry", job["url"])
    except (ValueError, TypeError, KeyError):
        return ("error", "Forgejo evidence did not match the recorded run", job["url"])
    except (OSError, subprocess.SubprocessError):
        return ("pending", "Forgejo evidence unavailable; relay will retry", job["url"])
    if phase == "passed":
        return ("success", "Android checks passed on Hyades", url)
    if phase == "incomplete":
        return ("error", "Expected Forgejo Android job is missing or mismatched", url)
    if phase == "failed":
        return ("failure", "Android checks failed on Hyades", url)
    return ("pending", "Forgejo run is awaiting a completed Android job", url)


def refresh_one_terminal(db, refs):
    # PRs owned by the required gate are refreshed every tick by hyades_verdict.
    # Revisit one other currently referenced result per tick, least recently checked first.
    required = required_blob(db)
    rows = db.execute("""SELECT jobs.* FROM jobs LEFT JOIN terminal_refresh ON jobs.id=job_id
                         WHERE phase IN ('passed','failed') ORDER BY coalesce(sequence,0),jobs.id""")
    for job in rows:
        if (required and job["mode"] == "pr") or not current(job, refs):
            continue
        state, detail, url = refreshed_verdict(job)
        if state == "success" and not current(job, live_refs(db)):
            state, detail = "error", "Revision superseded"
        publish(db, dict(job, url=url), state, detail)
        db.execute("""INSERT OR REPLACE INTO terminal_refresh SELECT ?,coalesce(max(sequence),0)+1
                      FROM terminal_refresh""", (job["id"],))
        break


def report(db, refs, observed_id=None):
    # Same SHA, new PR base: the active result wins over its superseded predecessor.
    chosen = {}
    required = required_blob(db)
    for job in db.execute("SELECT * FROM jobs ORDER BY id"):
        if required and job["mode"] == "pr":
            continue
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
            if job["id"] == observed_id:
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
            if job["id"] == observed_id:
                publish(db, job, "failure", "Android checks failed on Hyades")
        else:
            publish(db, job, "pending", "Waiting for Hyades Android checks")


def tick(db, paused=False):
    refs = live_refs(db)
    discover(db, refs, paused)
    waiting = db.execute("SELECT * FROM jobs WHERE phase='queued' OR (mode='branch' AND phase='paused')")
    for job in waiting.fetchall():
        if not current(job, refs):
            phase = "obsolete"
        elif paused:
            phase = "paused"
        else:
            phase = "queued"
        if job["phase"] != phase:
            db.execute("UPDATE jobs SET phase=? WHERE id=?", (phase, job["id"]))
    refresh_one_terminal(db, refs)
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
            report(db, refs, observed_id=job["id"])
        return
    job = db.execute("SELECT * FROM jobs WHERE phase='queued' ORDER BY id LIMIT 1").fetchone()
    if job:
        refs = live_refs(db)
        if not current(job, refs):
            db.execute("UPDATE jobs SET phase='obsolete' WHERE id=?", (job["id"],))
            report(db, refs)
            return
        dispatch(db, job)



PR_WORKFLOW = ".github/workflows/pr-check.yml"
REQUIRED_STEPS = {"Checkout", "Verify comparison base", "Pre-Push Guard", "Check translations",
                  "Verify Code Formatting", "Run Lint", "Run unit tests", "Build Debug APK"}


def required_blob(db):
    row = db.execute("SELECT value FROM config WHERE name='pr_workflow_blob'").fetchone()
    return row[0] if row else None


def routing_enabled():
    try:
        return gh("actions/variables/SHIZUKUPLUS_HYADES_ANDROID")["value"] == "true"
    except ApiError as exc:
        if exc.code == 404:
            return False
        raise


def pr_identity(pr):
    return (int(pr["number"]), sha(pr["head"]["sha"]), sha(pr["base"]["sha"]), pr["base"]["ref"],
            (pr["head"].get("repo") or {}).get("full_name"), pr["head"]["ref"], pr["state"])


def open_gate_prs():
    return [pr for page in gh("pulls?state=open&per_page=100", pages=True) for pr in page
            if pr["base"]["ref"] in ("master", "fleet")]


def tree_has_code(old, new, prefix=""):
    """Compare immutable Git trees when GitHub truncates its PR files response."""
    if old == new:
        return False

    def entries(tree):
        if tree is None:
            return {}
        result = gh("git/trees/" + sha(tree))
        if result.get("truncated") or result["sha"] != tree:
            raise ValueError("GitHub returned an incomplete comparison tree")
        return {node["path"]: (node["type"], node["mode"], sha(node["sha"])) for node in result["tree"]}

    left, right = entries(old), entries(new)
    for name in left.keys() | right.keys():
        a, b = left.get(name), right.get(name)
        if a == b:
            continue
        path = prefix + name
        a_tree, b_tree = a and a[0] == "tree", b and b[0] == "tree"
        if (a and not a_tree or b and not b_tree) and not ignored(path):
            return True
        if a_tree or b_tree:
            subdir = path + "/"
            if subdir.startswith(("docs/", ".github/ISSUE_TEMPLATE/")):
                continue
            if tree_has_code(a[2] if a_tree else None, b[2] if b_tree else None, subdir):
                return True
    return False


def exact_code_changes(pr):
    number, head, base, *_ = pr_identity(pr)
    # GitHub caps the PR files endpoint at 3000 and paginates against a moving PR.
    # Compare immutable trees on both sides of its three-dot diff instead, so a
    # rename tests both names and a docs-only success never depends on truncation.
    comparison = gh(f"compare/{base}...{head}?per_page=1")
    if sha(comparison["base_commit"]["sha"]) != base:
        raise ValueError("GitHub comparison base changed")
    ancestor = sha(comparison["merge_base_commit"]["sha"])
    old_tree = sha(gh("git/commits/" + ancestor)["tree"]["sha"])
    new_tree = sha(gh("git/commits/" + head)["tree"]["sha"])
    # A checkpoint with no files is not evidence of a docs-only change.
    return old_tree == new_tree or tree_has_code(old_tree, new_tree)


def gate_has_code(db, pr):
    key = pr_identity(pr)[:3]
    row = db.execute("SELECT code FROM diffs WHERE number=? AND head=? AND base=?", key).fetchone()
    if row is None:
        code = exact_code_changes(pr)
        db.execute("INSERT INTO diffs VALUES(?,?,?,?)", (*key, int(code)))
        return code
    return bool(row[0])


def workflow_blob(rev):
    info = gh("contents/" + PR_WORKFLOW + "?ref=" + sha(rev))
    if info["type"] != "file":
        raise ValueError("Expected reviewed workflow file")
    return sha(info["sha"])


def github_verdict(pr, trusted_blob, master_blob):
    """GitHub serves authenticated run/job metadata. The reviewed run-name binds the actual checkout to the PR."""
    num, head, base, target, repo, branch, _ = pr_identity(pr)
    merge = pr.get("merge_commit_sha")
    if not merge:
        return ("pending", "Waiting for the current GitHub test merge", None)
    merge = sha(merge)
    commit = gh("git/commits/" + merge)
    if sha(commit["sha"]) != merge or [sha(p["sha"]) for p in commit["parents"]] != [base, head]:
        return ("pending", "Waiting for a test merge of the exact current base and head", None)
    base_reviewed = workflow_blob(base) == trusted_blob
    try:
        pull_blob = workflow_blob(merge)
    except ApiError as exc:
        if exc.code != 404:
            raise
        pull_blob = None  # A manual run can still use the reviewed workflow from master.
    candidates = []
    manual_title = f"hyades-pr manual {base} manual {merge}"
    searches = [("pull_request", head, branch, f"hyades-pr {num} {base} {head} {merge}"),
                ("workflow_dispatch", None, "master", manual_title)]
    if target == "fleet":
        searches.append(("workflow_dispatch", None, "fleet", manual_title))
    for event, revision, expected_branch, title in searches:
        if event == "pull_request" and (not repo or not base_reviewed or pull_blob != trusted_blob):
            continue
        filters = {"event": event, "per_page": 100}
        if revision:
            filters["head_sha"] = revision
        else:
            filters["branch"] = expected_branch
            if pr.get("created_at"):
                filters["created"] = ">=" + pr["created_at"]
        query = urlencode(filters)
        for page in gh("actions/workflows/pr-check.yml/runs?" + query, pages=True):
            if page["total_count"] >= 1000:
                raise RuntimeError("GitHub fallback run search was truncated")
            for run in page["workflow_runs"]:
                if (run["path"] != PR_WORKFLOW or run["event"] != event or run["display_title"] != title
                        or (revision and run["head_sha"] != revision) or run["repository"]["full_name"] != GITHUB
                        or (run.get("head_repository") or {}).get("full_name") != (repo if event == "pull_request" else GITHUB)
                        or run["head_branch"] != expected_branch):
                    continue
                dispatch_blob = master_blob if expected_branch == "master" else trusted_blob
                if event == "workflow_dispatch" and workflow_blob(sha(run["head_sha"])) != dispatch_blob:
                    continue
                candidates.append(run)
    if not candidates:
        return ("pending", "Waiting for a GitHub Android run bound to this PR merge", None)
    # A new/rerun attempt invalidates an earlier result. Do not choose the most recent *success*.
    run = max(candidates, key=lambda r: (r["run_started_at"] or r["created_at"], int(r["id"]), int(r["run_attempt"])))
    rid, attempt = int(run["id"]), int(run["run_attempt"])
    url = f"https://github.com/{GITHUB}/actions/runs/{rid}/attempts/{attempt}"
    if run["status"] != "completed":
        return ("pending", "GitHub Android run is in progress", url)
    if run["conclusion"] != "success":
        return ("failure", "GitHub Android run did not pass", url)
    jobs = [j for page in gh(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100", pages=True)
            for j in page["jobs"] if j["name"] == "lint-and-build"]
    if len(jobs) != 1:
        return ("error", "Expected exactly one GitHub Android job", url)
    job = jobs[0]
    if (int(job["run_id"]) != rid or int(job["run_attempt"]) != attempt or job["head_sha"] != run["head_sha"]
            or job["status"] != "completed" or job["conclusion"] != "success" or not job["runner_id"]):
        return ("failure", "GitHub Android job did not execute successfully", url)
    passed = {s["name"] for s in job["steps"] if s["status"] == "completed" and s["conclusion"] == "success"}
    if not REQUIRED_STEPS <= passed:
        return ("failure", "Required GitHub Android steps did not all pass", url)
    return ("success", "Android checks passed on GitHub for the exact PR merge", url)


def hyades_verdict(db, head, base, paused):
    job = db.execute("SELECT * FROM jobs WHERE mode='pr' AND head=? AND base=?", (head, base)).fetchone()
    if (job and job["phase"] == "obsolete" and job["pin"] == config(db, "pin") and
            job["outcome"] in ("passed", "failed")):
        db.execute("UPDATE jobs SET phase=outcome WHERE id=?", (job["id"],))
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
    if job and job["pin"] == config(db, "pin") and job["url"]:
        if job["phase"] in ("passed", "failed") and job["outcome"] == job["phase"]:
            return refreshed_verdict(job)
    if paused:
        return ("pending", "Hyades paused; select GitHub routing for rollback", None)
    if not job:
        db.execute("INSERT INTO jobs(mode,head,base,phase) VALUES('pr',?,?,'queued')", (head, base))
    elif job["phase"] in ("obsolete", "paused") or (job["phase"] in ("passed", "failed") and job["pin"] != config(db, "pin")):
        # A new reviewed controller requires a fresh build.
        db.execute("UPDATE jobs SET phase='queued',run_id=NULL,url=NULL,pin=NULL,outcome=NULL WHERE id=?", (job["id"],))
    elif job["phase"] in ("missing", "uncertain", "rejected"):
        return ("error", "Hyades dispatch or run needs reconciliation", job["url"])
    return ("pending", "Waiting for Hyades Android checks", job["url"] if job else None)


def gate_publish(db, target, head, verdict):
    state, detail, url = verdict
    publish(db, {"mode": "pr" if target == "master" else "fleet-pr", "head": head, "url": url}, state, detail)


def reconcile_gate(db, paused, trusted_blob, evidence_errors=None):
    groups = {}
    for pr in open_gate_prs():
        groups.setdefault((pr["base"]["ref"], pr_identity(pr)[1]), []).append(pr)
    for row in db.execute("SELECT target,head FROM gate_heads_v2").fetchall():
        target, old = row["target"], row["head"]
        if (target, old) not in groups:
            mode = "pr" if target == "master" else "fleet-pr"
            last = db.execute("SELECT status FROM published WHERE mode=? AND head=?", (mode, old)).fetchone()
            if last and json.loads(last[0])["state"] == "pending":
                gate_publish(db, target, old, ("error", "PR closed or revision superseded", None))
            db.execute("DELETE FROM gate_heads_v2 WHERE target=? AND head=?", (target, old))
    # Publish pending before doing network-dependent evidence collection for any newly observed revision.
    def mark_pending(target, head, message):
        gate_publish(db, target, head, ("pending", message, None))

    try:
        route = routing_enabled()
    except (ApiError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        for target, head in groups:
            mark_pending(target, head, "Cannot verify the active Android CI route")
        raise
    fleet = db.execute("SELECT value FROM config WHERE name='fleet_workflow_blob'").fetchone()
    fleet_blob = fleet[0] if fleet else trusted_blob
    for (target, head), prs in groups.items():
        identity = json.dumps([route, trusted_blob, fleet_blob, config(db, "pin"), sorted(pr_identity(p) for p in prs)])
        previous = db.execute("SELECT identity FROM gate_heads_v2 WHERE target=? AND head=?", (target, head)).fetchone()
        if not previous or previous[0] != identity:
            mark_pending(target, head, "Checking the current PR revision, base, and CI route")
            db.execute("INSERT OR REPLACE INTO gate_heads_v2 VALUES(?,?,?)", (target, head, identity))

    errors = []
    for (target, head), prs in groups.items():
        verdicts = []
        try:
            for pr in prs:
                if not gate_has_code(db, pr):
                    verdict = ("success", "Android build not applicable: verified docs-only diff", None)
                elif route and internal_pr(pr):
                    verdict = hyades_verdict(db, head, pr["base"]["sha"], paused)
                else:
                    # The detail API exposes the current synthetic test-merge commit.
                    current_pr = gh("pulls/" + str(int(pr["number"])))
                    if pr_identity(current_pr) != pr_identity(pr):
                        raise RuntimeError("PR changed before GitHub evidence collection")
                    verdict = github_verdict(current_pr, trusted_blob if target == "master" else fleet_blob, trusted_blob)
                verdicts.append(verdict)
            # A SHA can be shared by multiple PRs. Every applicable result must pass.
            priority = {"success": 0, "pending": 1, "failure": 2, "error": 3}
            result = max(verdicts, key=lambda v: priority[v[0]])
            if result[0] == "success":
                live = [pr_identity(p) for p in open_gate_prs() if p["base"]["ref"] == target and pr_identity(p)[1] == head]
                if sorted(live) != sorted(pr_identity(p) for p in prs) or routing_enabled() != route:
                    result = ("pending", "PR or route changed during verification", None)
            gate_publish(db, target, head, result)
        except (ApiError, OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
            mark_pending(target, head, "Android evidence unavailable; relay will retry")
            errors.append(exc)
    if errors:
        if evidence_errors is None:
            raise RuntimeError("Required PR evidence unavailable") from errors[0]
        evidence_errors.extend(errors)
    return route


def enable_gate(db, blob, fleet_blob=None):
    config(db, "pin")
    if config(db, "only_branch"):
        raise ValueError("A single-branch pilot cannot own the repository-wide PR gate")
    base = sha(gh("branches/master")["commit"]["sha"])
    if workflow_blob(base) != sha(blob):
        raise ValueError("Reviewed GitHub workflow blob differs from current master")
    if fleet_blob:
        fleet_base = sha(gh("branches/fleet")["commit"]["sha"])
        if workflow_blob(fleet_base) != sha(fleet_blob):
            raise ValueError("Reviewed GitHub fleet workflow blob differs from current fleet")
        set_config(db, "fleet_workflow_blob", fleet_blob)
    set_config(db, "pr_workflow_blob", blob)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_DIR)
    subs = parser.add_subparsers(dest="command")
    init = subs.add_parser("init", help="Pin the reviewed controller and baseline current GitHub revisions")
    init.add_argument("--workflow-sha", required=True)
    init.add_argument("--only-branch", default="", help="Isolate a pilot journal to one exact ci/run/ ref")
    pin = subs.add_parser("repin", help="Adopt a reviewed new controller revision for future dispatches")
    pin.add_argument("--workflow-sha", required=True)
    gate = subs.add_parser("enable-pr-gate", help="Reconcile every master PR using the reviewed GitHub workflow")
    gate.add_argument("--workflow-blob", required=True)
    gate.add_argument("--fleet-workflow-blob", help="Separate reviewed PR workflow blob on fleet, if different")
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
            elif args.command == "enable-pr-gate":
                enable_gate(db, args.workflow_blob, args.fleet_workflow_blob)
                reconcile_gate(db, (args.state_dir / "paused").exists(), args.workflow_blob)
            elif args.command == "repin":
                config(db, "pin")
                verify_pin(args.workflow_sha)
                set_config(db, "pin", args.workflow_sha)
            elif args.command == "status":
                print(json.dumps([dict(j) for j in db.execute("SELECT * FROM jobs ORDER BY id")]))
            else:
                config(db, "pin")
                paused = (args.state_dir / "paused").exists()
                blob = required_blob(db)
                errors = []
                if blob:
                    paused = not reconcile_gate(db, paused, blob, errors) or paused
                tick(db, paused=paused)
                if errors:
                    raise RuntimeError("Required PR evidence unavailable") from errors[0]
        finally:
            db.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error, KeyError) as exc:
        sys.exit(str(exc))
