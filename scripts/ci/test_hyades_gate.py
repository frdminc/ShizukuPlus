"""Required-status evidence and rollback tests; all provider interactions are fixtures."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import hyades_relay as r


def oid(n):
    return f"{n:040x}"


def pr(number=10, head=2, source=r.GITHUB):
    return {"number":number, "state":"open", "base":{"ref":"master","sha":oid(1)},
            "head":{"ref":"feature","repo":{"full_name":source}, "sha":oid(head)}, "merge_commit_sha":oid(3)}


class GitHubEvidence(unittest.TestCase):
    def setUp(self):
        self.pr = pr(source="contributor/fork")
        self.run = {"id":111,"workflow_id":789,"run_attempt":1,"path":r.PR_WORKFLOW,
                    "head_sha":oid(2),"head_branch":"feature","head_repository":{"full_name":"contributor/fork"},
                    "event":"pull_request","display_title":f"hyades-pr 10 {oid(1)} {oid(2)} {oid(3)}",
                    "run_started_at":"2026-11-30T00:01Z","created_at":"2026-11-30T00:01Z",
                    "status":"completed","conclusion":"success","repository":{"full_name":r.GITHUB},
                    "pull_requests":[]}
        self.job = {"run_id":111,"run_attempt":1,"runner_id":99,"name":"lint-and-build","head_sha":oid(2),
                    "status":"completed","conclusion":"success",
                    "steps":[{"name":s,"status":"completed","conclusion":"success"} for s in r.REQUIRED_STEPS]}
        self.parents = [oid(1), oid(2)]
        self.blob = oid(100)
        self.merge_blob = self.blob
        self.jobs = [self.job]
        self.runs = [self.run]
        patcher = patch.object(r, "gh", self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def api(self, path, pages=False):
        if path == "git/commits/" + oid(3):
            return {"sha":oid(3), "parents":[{"sha": s} for s in self.parents]}
        if path.startswith("contents/"):
            self.assertTrue(path.startswith("contents/" + r.PR_WORKFLOW))
            return {"type":"file","sha":self.merge_blob if path.endswith(oid(3)) else self.blob}
        if "pr-check.yml/runs?" in path:
            self.assertTrue(pages)
            matches = [v for v in self.runs if "event="+v["event"] in path and (v["event"] == "workflow_dispatch" or "head_sha="+v["head_sha"] in path)]
            return [{"workflow_runs":matches,"total_count":len(matches)}]
        if path == "actions/runs/111/attempts/1/jobs?per_page=100":
            self.assertTrue(pages)
            return [{"jobs":self.jobs}]
        raise AssertionError(path)

    def state(self):
        return r.github_verdict(self.pr, oid(100), oid(100))[0]

    def test_exact_actual_job_passes_even_if_pr_array_is_empty(self):
        self.assertEqual(self.state(), "success")

    def test_missing_queued_or_skipped_work_never_passes(self):
        for field, value in (("status","queued"), ("conclusion","skipped"), ("conclusion", "cancelled")):
            with self.subTest(field=field,value=value), patch.dict(self.run, {field:value}):
                self.assertNotEqual(self.state(), "success")
        for field, value in (("runner_id",0), ("run_attempt",2), ("conclusion","skipped"), ("steps",[])):
            with self.subTest(field=field,value=value), patch.dict(self.job, {field:value}):
                self.assertNotEqual(self.state(), "success")
        self.jobs = []
        self.assertNotEqual(self.state(), "success")
        self.runs = []
        self.assertNotEqual(self.state(), "success")

    def test_stale_base_tree_workflow_or_head_cannot_green(self):
        for overrides in ({"display_title":"forged"}, {"head_sha":oid(8)}, {"head_branch":"other"},
                          {"repository":{"full_name":"contributor/fork"}}):
            with patch.dict(self.run, overrides):
                self.assertNotEqual(self.state(), "success")
        self.parents.reverse()
        self.assertNotEqual(self.state(), "success")
        self.parents.reverse()
        self.merge_blob = oid(55)
        self.assertNotEqual(self.state(), "success")
        self.blob = oid(55)
        self.assertNotEqual(self.state(), "success")

    def test_default_branch_manual_run_can_test_changed_pr_workflow(self):
        self.merge_blob = oid(77)
        self.run.update(event="workflow_dispatch", head_sha=oid(1), head_branch="master", head_repository={"full_name":r.GITHUB},
                        display_title=f"hyades-pr manual {oid(1)} manual {oid(3)}")
        self.job["head_sha"] = oid(1)
        self.assertEqual(self.state(), "success")
        self.run["head_branch"] = "untrusted"
        self.assertNotEqual(self.state(), "success")

    def test_manual_fleet_fallback_accepts_only_reviewed_target_workflow(self):
        self.pr["base"]["ref"] = "fleet"
        self.run.update(event="workflow_dispatch", head_sha=oid(8), head_branch="fleet", head_repository={"full_name":r.GITHUB},
                        display_title=f"hyades-pr manual {oid(1)} manual {oid(3)}")
        self.job["head_sha"] = oid(8)
        self.assertEqual(self.state(), "success")
        self.blob = oid(77)
        self.assertNotEqual(self.state(), "success")


class TreeDiff(unittest.TestCase):
    def test_docs_rename_and_truncation(self):
        def file(name, n):
            return {"path":name,"type":"blob","mode":"100644","sha":oid(n)}
        # More than the REST PR files cap. The immutable root still contains the old code path.
        old = [file(f"file-{n}.md", n+20) for n in range(3002)]
        old += [file("script.py", 4000)]
        new = old[:-1] + [file("script.md", 4000)]
        def tree(path):
            key = path.split("/")[-1]
            return {"sha":key, "truncated":False, "tree":old if key == oid(1) else new}
        with patch.object(r, "gh", tree):
            self.assertTrue(r.tree_has_code(oid(1),oid(2)))
            old[-1] = file("script-old.md", 4000)
            self.assertFalse(r.tree_has_code(oid(1),oid(2)))
        with patch.object(r, "gh", return_value={"sha":oid(1),"truncated":True}):
            with self.assertRaisesRegex(ValueError,"incomplete"):
                r.tree_has_code(oid(1),oid(2))

    def test_directory_named_like_markdown_is_not_a_docs_only_exemption(self):
        def tree(key):
            sha = key.split("/")[-1]
            nodes = [{"path":"dir.md", "type":"tree","mode":"040000","sha":oid(3)}] if sha == oid(2) else []
            if sha == oid(3):
                nodes = [{"path":"build.gradle","type":"blob","mode":"100644","sha":oid(4)}]
            return dict(sha=sha,truncated=False,tree=nodes)
        with patch.object(r, "gh", tree):
            self.assertTrue(r.tree_has_code(oid(1),oid(2)))


class RequiredGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = r.db_open(Path(tmp.name) / "relay.sqlite")
        self.addCleanup(self.db.close)
        r.set_config(self.db, "pin", oid(90))
        r.set_config(self.db, "pr_workflow_blob", oid(100))
        self.ps = [pr()]
        self.code = True
        self.gh_verdict = ("pending","missing",None)
        self.route = True
        self.posts = []
        self.ingest = lambda: self.ps.copy()
        self.run_status = "success"
        self.job_status = "success"
        self.remote_code = None
        self.remote_pin = oid(90)
        self.forgejo_reads = []
        for name, fn in {"open_gate_prs":lambda:self.ingest(), "gh":self.api, "fj":self.forgejo, "routing_enabled":lambda:self.route,
                         "exact_code_changes":lambda p:self.code, "github_verdict":lambda p,b,m:self.gh_verdict}.items():
            patcher = patch.object(r,name,fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def api(self,path,payload=None):
        if path.startswith("statuses/"):
            self.posts.append((path.split("/")[-1], payload))
            return {}
        if path.startswith("pulls/"):
            return next(p for p in self.ps if str(p["number"]) == path.split("/")[1])
        raise AssertionError(path)

    def forgejo(self, path):
        self.forgejo_reads.append(path)
        if self.remote_code:
            raise r.ApiError("forgejo-api", self.remote_code)
        if path == "actions/runs/42/jobs":
            if not self.job_status:
                return []
            return [{"name":"android","run_id":42,"status":self.job_status}]
        if path != "actions/runs/42":
            raise AssertionError(path)
        return {"id":42,"index_in_repo":2,"html_url":r.FORGEJO_URL+"/actions/runs/2",
                "trigger_event":"workflow_dispatch","trigger_user":{"login":"djbclark"},
                "workflow_id":"android.yml","prettyref":"hyades","commit_sha":self.remote_pin,
                "repository":{"full_name":r.FORGEJO},"status":self.run_status,
                "event_payload":{"ref":"refs/heads/hyades","workflow":".forgejo/workflows/android.yml",
                                 "inputs":{"mode":"pr","source_sha":oid(2),"base_sha":oid(1)}}}

    def finish_hyades(self):
        self.db.execute("UPDATE jobs SET phase='passed',outcome='passed',pin=?,run_id=42,url=? WHERE mode='pr'",
                        (oid(90),r.FORGEJO_URL+"/actions/runs/2"))

    def apply_gate(self, paused=False):
        return r.reconcile_gate(self.db, paused, oid(100))

    def test_existing_pr_at_activation_then_result_then_github_rollback(self):
        self.apply_gate()
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(self.posts[-1][1]["state"],"pending")
        self.finish_hyades()
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"],"success")
        self.route=False
        self.apply_gate(paused=True)
        self.assertEqual(self.posts[-1][1]["state"],"pending")
        self.gh_verdict=("success","GitHub Android build", "https://github.com/frdminc/ShizukuPlus/actions/runs/111")
        self.apply_gate(paused=True)
        self.assertEqual(self.posts[-1][1]["state"],"success")

    def test_prior_pass_is_revoked_if_run_is_removed_or_rerun(self):
        self.apply_gate()
        self.finish_hyades()
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "success")
        self.remote_code = 404
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "error")
        self.remote_code = None
        self.run_status = "waiting"
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "pending")
        self.run_status = "failure"
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "failure")
        self.run_status = "success"
        self.job_status = "waiting"
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "pending")
        self.job_status = None
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "error")
        self.job_status = "success"
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "success")
        self.remote_pin = oid(91)
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"], "error")
        self.assertEqual(self.db.execute("SELECT phase,run_id FROM jobs").fetchone()[:], ("passed",42))
        self.assertEqual(set(self.forgejo_reads), {"actions/runs/42","actions/runs/42/jobs"})

    def test_temporary_forgejo_unavailability_does_not_block_independent_result(self):
        self.apply_gate()
        self.finish_hyades()
        self.apply_gate()
        self.ps += [pr(11,3,source="external/fork")]
        self.gh_verdict = ("success","GitHub Android job passed",None)
        self.remote_code = 503
        self.apply_gate()
        latest = {head: payload["state"] for head,payload in self.posts}
        self.assertEqual(latest, {oid(2):"pending", oid(3):"success"})

    def test_external_and_unknown_repo_never_enter_hyades(self):
        self.ps=[pr(10,2,source="external/fork"),pr(11,3,source=None)]
        self.apply_gate()
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],0)
        self.assertEqual({p["state"] for h,p in self.posts},{"pending"})

    def test_docs_gate_only_after_exact_diff_and_ref_recheck(self):
        self.code=False
        self.apply_gate()
        self.assertIn("docs-only",self.posts[-1][1]["description"])
        self.assertEqual(self.posts[-1][1]["state"],"success")
        self.ps=[pr(head=3)]
        self.ingest = iter([self.ps,[pr(head=4)]]).__next__
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"],"pending")

    def test_outage_cannot_create_a_new_green(self):
        self.ps=[pr(source="external/fork")]
        with patch.object(r,"github_verdict", side_effect=r.ApiError("gh",503)):
            with self.assertRaisesRegex(RuntimeError,"evidence unavailable"):
                self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"],"pending")
        self.assertNotIn("success", [p["state"] for h,p in self.posts])

    def test_fleet_target_gets_independent_status_and_reuses_identical_build(self):
        fleet_pr = pr(11,2)
        fleet_pr["base"]["ref"] = "fleet"
        self.ps = [pr(10,2), fleet_pr]
        self.apply_gate()
        contexts = {p["context"] for h,p in self.posts}
        self.assertEqual(contexts, {"hyades/android-pr","hyades/android-fleet-pr"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
        fleet_pr["base"]["sha"] = oid(8)
        self.apply_gate()
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0],2)

    def test_same_head_for_two_prs_requires_both_routes_to_pass(self):
        self.ps=[pr(10,2),pr(11,2,source="external/fork")]
        self.db.execute("INSERT INTO jobs(mode,head,base,phase) VALUES('pr',?,?,'queued')",(oid(2),oid(1)))
        self.finish_hyades()
        self.apply_gate()
        self.assertEqual(self.posts[-1][1]["state"],"pending")


if __name__ == "__main__":
    unittest.main()

# Live routing witness for this disposable PR.
# This revision exercises the enabled Hyades route.
