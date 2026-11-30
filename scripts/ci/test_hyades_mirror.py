"""Exercise real Git ref transactions against local bare repositories."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import hyades_mirror as mirror


class MirrorTest(unittest.TestCase):
    @staticmethod
    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True,
                                       stderr=subprocess.PIPE).strip()

    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        root = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
        self.source, self.dest = root / "source.git", root / "dest.git"
        work = self.work = root / "work"
        for repo in [self.source, self.dest, work]:
            repo.mkdir()
            self.git(repo, "init", *(["--bare"] if repo != work else []))
        self.first = self.commit("initial")
        self.refs = [mirror.MIRRORS + name for name in mirror.NAMES]
        self.git(work, "push", str(self.source), *[f"HEAD:refs/heads/{n}" for n in mirror.NAMES])
        self.git(work, "push", str(self.dest), *[f"HEAD:{ref}" for ref in self.refs])
        for key, value in {"SOURCE": str(self.source), "DEST": str(self.dest),
                           "PUSH_GIT": "git", "LOCAL_OBJECTS": work / ".git/objects"}.items():
            cleanup.enter_context(patch.object(mirror, key, value))

    def commit(self, message):
        self.git(self.work, "-c", "user.name=CI", "-c", "user.email=ci@example.test",
                 "commit", "--allow-empty", "-m", message)
        return self.git(self.work, "rev-parse", "HEAD")

    def push_source(self, name="master"):
        self.git(self.work, "push", str(self.source), f"HEAD:refs/heads/{name}")

    def test_noop_never_creates_storage_or_fetches_or_pushes(self):
        with patch.object(mirror, "git", wraps=mirror.git) as calls:
            self.assertFalse(mirror.sync())
        self.assertEqual([call.args[0] for call in calls.call_args_list],
                         ["ls-remote", "ls-remote"])

    def test_updates_only_two_existing_mirrors(self):
        second = self.commit("master")
        self.push_source()
        self.git(self.work, "tag", "unrelated")
        self.git(self.work, "push", str(self.source), "refs/tags/unrelated",
                 "HEAD:refs/heads/other")
        self.assertTrue(mirror.sync())
        self.assertEqual(self.git(self.dest, "show-ref").splitlines(),
                         [f"{self.first} {self.refs[1]}", f"{second} {self.refs[0]}"])
        self.assertFalse(mirror.sync())

    def test_non_fast_forward_on_one_ref_rejects_both(self):
        self.commit("diverged dest")
        self.git(self.work, "push", str(self.dest), f"HEAD:{self.refs[1]}")
        self.git(self.work, "checkout", "--detach", self.first)
        self.commit("advance source")
        self.push_source()
        self.push_source("fleet")
        before = self.git(self.dest, "show-ref")
        with self.assertRaisesRegex(RuntimeError, "non-fast-forward"):
            mirror.sync()
        self.assertEqual(self.git(self.dest, "show-ref"), before)

    def test_missing_mirror_is_never_recreated(self):
        self.git(self.dest, "update-ref", "-d", self.refs[0])
        with self.assertRaisesRegex(RuntimeError, "missing required"):
            mirror.sync()
        self.assertEqual(self.git(self.dest, "show-ref"), f"{self.first} {self.refs[1]}")

    def test_atomic_lease_rejects_concurrent_writer(self):
        second = self.commit("advance")
        self.push_source()
        self.push_source("fleet")
        other = self.commit("another writer")
        original = mirror.git

        def race(*args, **kwargs):
            if args[0] == "push":
                self.git(self.work, "push", str(self.dest), f"{other}:{self.refs[1]}")
            return original(*args, **kwargs)

        with patch.object(mirror, "git", side_effect=race):
            with self.assertRaisesRegex(RuntimeError, "push failed"):
                mirror.sync()
        self.assertNotEqual(second, other)
        self.assertEqual(self.git(self.dest, "show-ref").splitlines(),
                         [f"{other} {self.refs[1]}", f"{self.first} {self.refs[0]}"])


if __name__ == "__main__":
    unittest.main()
