import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import trunk_changes

REPO = "owner/ci"
TESTED = "a" * 40


class TestTrunkChanges(unittest.TestCase):
    def setUp(self):
        self.runs = [{"id": 2, "head_sha": "old"}]
        self.artifacts = {2: ["gcc-linux-report.log", "gcc-sources-" + TESTED]}
        self.trees = {
            "old": {"riscv-gnu-toolchain": "1", "dashboard": "1"},
            "new": {"riscv-gnu-toolchain": "1", "dashboard": "2"},
        }
        self.diff = {"status": "ahead", "files": []}
        self.enterContext(patch.object(trunk_changes, "api", side_effect=self.api))

    def api(self, path):
        if "/runs?" in path:
            return {"workflow_runs": self.runs}
        if "/artifacts" in path:
            names = self.artifacts[int(path.split("/")[-2])]
            return {"artifacts": [{"name": name} for name in names]}
        if "/git/trees/" in path:
            tree = self.trees[path.split("/")[-1]]
            return {"tree": [{"path": p, "sha": s} for p, s in tree.items()]}
        self.assertEqual(path, f"{trunk_changes.GCC}/compare/{TESTED}...master")
        return self.diff

    def skips(self, *files):
        self.diff["files"] = [{"filename": name} for name in files]
        return trunk_changes.skip_reason(REPO, "new") is not None

    def test_daily_bump(self):
        self.assertTrue(
            self.skips("gcc/DATESTAMP", "gcc/ChangeLog", "libgcc/ChangeLog")
        )

    def test_real_changes(self):
        for name in (
            "gcc/tree.cc",
            "gcc/testsuite/gcc.dg/a.c",
            "gcc/BASE-VER",
            "gcc/ChangeLog-2025",
        ):
            with self.subTest(name):
                self.assertFalse(self.skips("gcc/DATESTAMP", name))

    def test_rename_to_bookkeeping_file(self):
        self.diff["files"] = [
            {"filename": "gcc/ChangeLog", "previous_filename": "gcc/tree.cc"}
        ]
        self.assertIsNone(trunk_changes.skip_reason(REPO, "new"))

    def test_same_revision(self):
        self.diff = {"status": "identical", "files": []}
        self.assertIsNotNone(trunk_changes.skip_reason(REPO, "new"))

    def test_unclear_comparison_runs(self):
        self.assertFalse(self.skips())
        self.assertFalse(self.skips(*["gcc/ChangeLog"] * trunk_changes.MAX_FILES))
        self.diff["status"] = "diverged"
        self.assertFalse(self.skips("gcc/DATESTAMP"))

    def test_ci_change_runs(self):
        self.trees["new"]["riscv-gnu-toolchain"] = "2"
        self.assertFalse(self.skips("gcc/DATESTAMP"))

    def test_skipped_run_is_not_a_baseline(self):
        self.runs.insert(0, {"id": 3, "head_sha": "skipped"})
        self.artifacts[3] = []
        self.assertEqual(trunk_changes.last_tested(REPO), (TESTED, "old"))

    def test_no_baseline_runs(self):
        self.artifacts[2] = []
        self.assertFalse(self.skips("gcc/DATESTAMP"))

    def test_output(self):
        error = subprocess.CalledProcessError(1, "gh")
        for result, expected in (
            (["bump"], "true"),
            ([None], "false"),
            (error, "false"),
        ):
            with self.subTest(expected=expected), TemporaryDirectory() as tmp:
                output = Path(tmp) / "output"
                env = {
                    "GITHUB_REPOSITORY": REPO,
                    "GITHUB_SHA": "new",
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary"),
                }
                with patch.dict(os.environ, env), patch.object(
                    trunk_changes, "skip_reason", side_effect=result
                ):
                    trunk_changes.main()
                self.assertEqual(output.read_text(), f"skip={expected}\n")


if __name__ == "__main__":
    unittest.main()
