"""Hermetic event/restart tests for the external Android CI relay."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import hyades_relay as relay


def oid(n):
    return f"{n:040x}"


real_snapshot = relay.snapshot
real_receipts = relay.receipts


class RelayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.db = relay.db_open(self.path)
        self.addCleanup(lambda: self.db.close())
        self.refs = {}
        self.events = []
        self.calls = []
        self.posts = []
        self.runs = {}
        self.good_jobs = True
        self.pin = oid(99)
        self.missing = False
        self.lost = False
        self.eligible = True
        for name, value in {
            "snapshot": lambda: self.refs.copy(),
            "receipts": lambda since, only: self.events.copy(),
            "pr_eligible": lambda ref, head: self.eligible,
            "gh": self.github,
            "fj": self.forgejo,
        }.items():
            patcher = patch.object(relay, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        relay.initialize(self.db, self.pin)

    def github(self, path, payload):
        self.posts.append((path, payload.copy()))

    def forgejo(self, path, payload=None):
        if path.startswith("branches/"):
            return {"commit": {"id": self.pin}}
        if path.startswith("actions/workflows/"):
            self.calls.append(payload.copy())
            rid = 1000 + len(self.calls)
            self.runs[rid] = {
                "workflow_id": relay.WORKFLOW, "commit_sha": self.pin, "id": rid,
                "index_in_repo": rid - 999, "repository": {"full_name": relay.FORGEJO},
                "event": "", "trigger_event": "workflow_dispatch",
                "prettyref": relay.BRANCH, "trigger_user": {"login": "djbclark"},
                "event_payload": json.dumps({"inputs": payload["inputs"], "ref": "refs/heads/hyades",
                                             "workflow": ".forgejo/workflows/android.yml"}),
                "status": "running", "html_url": relay.FORGEJO_URL + "/actions/runs/" + str(rid - 999),
            }
            if self.lost:
                raise TimeoutError()
            return {"id": rid, "run_number": rid - 999}
        if path.startswith("actions/runs?"):
            values = list(reversed(self.runs.values()))
            return {"workflow_runs": values[:1] if path.endswith("?limit=1") else values}
        rid = int(path.split("/")[2])
        if self.missing:
            raise relay.ApiError("forgejo-api", 404)
        if path.endswith("/jobs"):
            return [{"run_id": rid, "name": "android", "status": "success"}] if self.good_jobs else []
        return self.runs[rid]

    def tick(self):
        relay.tick(self.db)

    def branch(self, head, name="proof"):
        self.refs["branch:ci/run/" + name] = ("branch", oid(head), oid(head))

    def pr(self, head, base=10, number=1):
        self.refs["pr:" + str(number)] = ("pr", oid(head), oid(base))

    def states(self, head):
        return [v["state"] for path, v in self.posts if path == "statuses/" + oid(head)]

    def test_passing_result_binds_actual_web_url_and_sha(self):
        self.branch(1)
        self.tick()
        self.assertEqual(self.calls[0]["inputs"], relay.inputs({"mode":"branch","head":oid(1),"base":oid(1)}))
        self.runs[1001]["status"] = "success"
        self.tick()
        self.tick()
        self.assertEqual(self.states(1), ["pending", "success"])
        self.assertEqual(self.posts[-1][1]["target_url"], relay.FORGEJO_URL + "/actions/runs/2")
        self.assertEqual(len(self.calls), 1)

    def test_failed_or_empty_jobs_never_green(self):
        self.pr(1)
        self.tick()
        self.runs[1001]["status"] = "failure"
        self.tick()
        self.pr(2)
        self.tick()
        self.runs[1002]["status"] = "success"
        self.good_jobs = False
        self.tick()
        self.assertIn("failure", self.states(1))
        self.assertEqual(self.states(2), ["pending","failure"])

    def test_force_push_does_not_inherit_or_post_superseded_success(self):
        self.pr(1)
        self.tick()
        self.pr(2)
        self.tick()
        self.assertEqual(len(self.calls), 1)
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertNotIn("success", self.states(1))
        self.assertNotIn("success", self.states(2))
        self.assertEqual(self.states(1)[-1], "error")
        self.tick()
        self.assertEqual(self.calls[-1]["inputs"]["source_sha"], oid(2))

    def test_baseline_avoids_old_branches_and_docs_only(self):
        self.branch(1)
        self.db.close()
        self.path.unlink()
        self.db = relay.db_open(self.path)
        relay.initialize(self.db, self.pin)
        self.pr(2)
        self.eligible = False
        self.tick()
        self.assertFalse(self.calls)
        self.assertFalse(self.posts)

    def test_shared_head_dedupes_across_refs(self):
        self.branch(1,"a")
        self.branch(1,"b")
        self.tick()
        del self.refs["branch:ci/run/a"]
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertIn("success", self.states(1))

    def test_completed_branch_refresh_downgrades_missing_evidence_without_redispatch(self):
        self.branch(1)
        self.tick()
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertEqual(self.states(1)[-1], "success")
        self.missing = True
        self.branch(2, "independent")
        self.tick()
        self.assertEqual(self.states(1)[-1], "error")
        self.assertEqual(len(self.calls), 2)
        self.missing = False
        self.runs[1001]["status"] = "running"
        self.tick()
        self.assertEqual(self.states(1)[-1], "pending")
        self.runs[1001]["status"] = "failure"
        self.tick()
        self.assertEqual(self.states(1)[-1], "failure")
        self.assertEqual(len(self.calls), 2)

    def test_missing_run_holds_queue_and_marks_sha_error(self):
        self.pr(1)
        self.tick()
        self.branch(2)
        self.missing = True
        with self.assertRaises(relay.ApiError):
            self.tick()
        self.assertIn("error", self.states(1))
        self.assertEqual(len(self.calls), 1)
        self.missing = False
        self.runs[1001]["status"] = "failure"
        self.tick()
        self.tick()
        self.assertEqual(len(self.calls), 2)

    def test_lost_receipt_recovered_after_restart_without_second_post(self):
        self.pr(1)
        self.lost = True
        with self.assertRaises(TimeoutError):
            self.tick()
        self.db.close()
        self.db = relay.db_open(self.path)
        self.lost = False
        self.tick()
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.states(1)[-1], "success")

    def test_ambiguous_dispatch_or_wrong_input_fails_closed(self):
        self.pr(1)
        self.lost = True
        with self.assertRaises(TimeoutError):
            self.tick()
        self.runs[1001]["event_payload"] = json.dumps({"inputs":{"source_sha":oid(2)}})
        with self.assertRaisesRegex(RuntimeError, "Uncertain"):
            self.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("success", self.states(1))

    def test_changed_control_blocks_dispatch(self):
        self.pin = oid(66)
        self.pr(1)
        with self.assertRaisesRegex(RuntimeError, "workflow branch moved"):
            self.tick()
        self.assertFalse(self.calls)
        self.assertNotIn("success", self.states(1))

    def test_rebased_master_checks_new_pair_before_green(self):
        self.pr(1, 10)
        self.tick()
        self.pr(1, 20)
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertNotIn("success",self.states(1))
        self.tick()
        self.assertEqual(self.calls[-1]["inputs"]["base_sha"],oid(20))
        self.runs[1002]["status"] = "success"
        self.tick()
        self.assertEqual(self.states(1)[-1], "success")

    def test_receipt_for_transient_ref_is_explicitly_superseded(self):
        self.events = [("branch",oid(50),"2099-01-01T00:00:00Z")]
        self.tick()
        self.tick()
        self.assertEqual(self.states(50), ["error"])
        self.assertFalse(self.calls)

    def test_resume_dispatches_a_still_current_previously_queued_branch(self):
        self.pr(1)
        self.tick()
        self.branch(2)
        self.tick()
        self.runs[1001]["status"] = "success"
        relay.tick(self.db, paused=True)
        self.assertEqual(len(self.calls), 1)
        self.tick()
        self.tick()
        self.assertEqual([call["inputs"]["source_sha"] for call in self.calls], [oid(1), oid(2)])

    def test_paused_baselines_new_changes_and_drains_active_run(self):
        self.pr(1)
        self.tick()
        self.branch(2)
        self.runs[1001]["status"] = "success"
        relay.tick(self.db, paused=True)
        self.tick()
        self.assertIn("success", self.states(1))
        self.assertFalse(self.states(2))
        self.assertEqual(len(self.calls), 1)

    def test_current_refs_work_when_actions_receipts_unavailable(self):
        self.branch(1)
        with patch.object(relay, "receipts", side_effect=relay.ApiError("gh", 403)):
            self.tick()
        self.assertEqual(len(self.calls), 1)

    def test_branch_probe_dispatches_pushed_tree_even_when_master_differs(self):
        branches = [{"name": "master", "commit": {"sha": oid(99)}},
                    {"name": "ci/run/proof", "commit": {"sha": oid(1)}}]
        with patch.object(relay, "gh", side_effect=[[branches], [[]]]):
            self.refs = real_snapshot()
        self.tick()
        self.assertEqual(self.calls[0]["inputs"], {"source_sha": oid(1), "base_sha": oid(1), "mode": "branch"})

    def test_old_unsent_branch_tuple_is_repaired_before_dispatch(self):
        self.branch(1)
        self.db.execute("INSERT INTO jobs(mode,head,base,phase) VALUES('branch',?,?,'queued')", (oid(1), oid(99)))
        self.tick()
        self.assertEqual(self.calls[0]["inputs"]["base_sha"], oid(1))

    def test_historical_invalid_running_tuple_cannot_turn_green(self):
        self.branch(1)
        self.db.execute("INSERT INTO jobs(mode,head,base,pin,phase,run_id) VALUES('branch',?,?,?,'running',1001)",
                        (oid(1), oid(99), self.pin))
        self.forgejo("actions/workflows/android.yml/dispatches",
                     {"inputs": {"mode": "branch", "source_sha": oid(1), "base_sha": oid(99)}})
        self.runs[1001]["status"] = "success"
        self.tick()
        self.assertEqual(self.states(1)[-1], "failure")

    def test_fork_pr_and_unknown_repo_excluded_from_snapshot_and_receipts(self):
        prs = [{"number": n, "head": {"sha": oid(n), "repo": repo}, "base": {"ref": "master", "sha": oid(99)}}
               for n, repo in enumerate(({"full_name": relay.GITHUB}, {"full_name": "other/user"}, None), 1)]
        pages = [{"total_count": 3, "workflow_runs": [
            {"event": "pull_request", "path": ".github/workflows/pr-check.yml", "head_repository": p["head"]["repo"],
             "head_sha": p["head"]["sha"], "created_at": "2026-11-29T12:00:00Z", "head_branch": "change"}
            for p in prs]}]
        with patch.object(relay, "gh", side_effect=[[[]], [prs], pages]):
            self.assertEqual(set(real_snapshot()), {"pr:1"})
            self.assertEqual([row[1] for row in real_receipts("2026-11-29T11:59:00Z", "")], [oid(1)])

    def test_specialized_refs_and_docs_filters(self):
        self.assertFalse(relay.branch_eligible("ci/run/managed-artifact-1234"))
        self.assertFalse(relay.branch_eligible("ci/run/legacy-portability-1234"))
        self.assertTrue(relay.branch_eligible("ci/run/integration-1234"))
        self.assertTrue(relay.ignored("README.md"))
        self.assertTrue(relay.ignored("docs/a/b/example"))
        self.assertTrue(relay.ignored("LICENSE.txt"))
        self.assertFalse(relay.ignored("manager/LICENSE.txt"))


if __name__ == "__main__":
    unittest.main()
