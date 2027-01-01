"""Exercise dashboard publication against a local remote and a shallow checkout."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "publish_dashboard.sh"


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.remote = Path(tmp, "origin.git")
        self.writer = Path(tmp, "writer")
        self.site = Path(tmp, "site")
        self.env = {
            **os.environ,
            "GITHUB_REF": "refs/heads/main",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.org",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.org",
        }
        self.git(tmp, "init", "--bare", "-b", "main", self.remote)
        self.git(tmp, "clone", self.remote, self.writer)
        (self.writer / "dashboard").mkdir()
        self.advance("dashboard/data", "initial")
        self.git(tmp, "clone", "--depth=1", self.remote.as_uri(), self.site)

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=self.env,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def advance(self, path, text):
        (self.writer / path).write_text(text)
        self.git(self.writer, "add", path)
        self.git(self.writer, "commit", "-m", "Upstream change")
        self.git(self.writer, "push", "origin", "main")
        return self.git(self.writer, "rev-parse", "HEAD")

    def publish(self, success=True):
        result = subprocess.run(
            ["bash", SCRIPT],
            cwd=self.site,
            env=self.env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

    def test_only_dashboard_changes_are_published_once(self):
        (self.site / "dashboard/data").write_text("generated")
        (self.site / "unrelated").write_text("ignored")
        self.publish()
        self.publish()
        self.assertEqual(self.git(self.remote, "rev-list", "--count", "main"), "2")
        self.assertEqual(
            self.git(self.remote, "show", "main:dashboard/data"), "generated"
        )
        self.assertEqual(
            self.git(self.remote, "ls-tree", "--name-only", "main"), "dashboard"
        )

    def test_concurrent_merge_is_preserved(self):
        (self.site / "dashboard/data").write_text("generated")
        latest = self.advance("README", "merged PR")
        self.publish()
        self.assertEqual(self.git(self.remote, "rev-parse", "main^"), latest)
        self.assertEqual(self.git(self.remote, "show", "main:README"), "merged PR")
        self.assertEqual(
            self.git(self.remote, "show", "main:dashboard/data"), "generated"
        )

    def test_newer_dashboard_blocks_stale_publication(self):
        (self.site / "dashboard/data").write_text("stale")
        latest = self.advance("dashboard/data", "newer")
        self.publish(success=False)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), latest)

    def test_unrelated_push_rejection_is_not_retried(self):
        (self.site / "dashboard/data").write_text("generated")
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho rejected >> attempts\nexit 1\n")
        hook.chmod(0o755)
        self.publish(success=False)
        self.assertEqual((self.remote / "attempts").read_text(), "rejected\n")
