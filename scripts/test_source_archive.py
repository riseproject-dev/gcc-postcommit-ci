"""Check the archive without the producer checkout, git remotes or alternates."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ARCHIVE = Path(__file__).resolve().parent / "archive_sources.sh"


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


class ArchiveTests(unittest.TestCase):
    def test_archive_keeps_selected_gcc_and_dependency_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (
                ".git",
                "binutils",
                "dejagnu",
                "gdb",
                "glibc",
                "newlib",
                "qemu",
            ):
                (root / name).mkdir()
            (root / "qemu/VERSION").write_text("example")
            gcc = root / "gcc"
            git(root, "init", "-q", "gcc")
            git(gcc, "config", "user.name", "Test")
            git(gcc, "config", "user.email", "test@example.org")
            git(gcc, "config", "core.abbrev", "13")
            (gcc / "version").write_text("first")
            git(gcc, "add", ".")
            git(gcc, "commit", "-qm", "first")
            git(gcc, "tag", "old")
            cpp = gcc / "gcc/testsuite/gcc.dg/cpp"
            cpp.mkdir(parents=True)
            (cpp / "_Pragma3.c").write_text("test")
            (cpp / "mi1c.h").write_text("header")
            (gcc / "link").symlink_to("version")
            git(gcc, "add", ".")
            git(gcc, "commit", "-qm", "selected")
            revision = git(gcc, "rev-parse", "HEAD")
            git(gcc, "commit", "-qm", "newer", "--allow-empty")
            git(gcc, "checkout", "-q", "--detach", revision)
            os.utime(cpp / "_Pragma3.c", (1600000000, 1600000000))
            for prefix in ("", "release_16_"):
                subprocess.run(
                    ["bash", str(ARCHIVE)],
                    cwd=root,
                    env=dict(os.environ, PREFIX=prefix),
                    check=True,
                )
                copy = root / ("restored" + prefix)
                subprocess.run(
                    ["unzip", "-q", "cache.zip", "-d", str(copy)], cwd=root, check=True
                )
                self.assertEqual((copy / "qemu/VERSION").read_text(), "example")
                restored = copy / "gcc"
                self.assertEqual(git(restored, "rev-parse", "HEAD"), revision)
                self.assertEqual(
                    git(restored, "describe", "--always", "--dirty", "--exclude", "*"),
                    revision[:13],
                )
                self.assertEqual(
                    git(restored, "rev-list", "--count", "HEAD"), "2" if prefix else "1"
                )
                self.assertEqual(git(restored, "tag"), "old" if prefix else "")
                self.assertEqual(git(restored, "status", "--porcelain"), "")
                self.assertFalse((restored / ".git/objects/info/alternates").exists())
                self.assertTrue((restored / "link").is_symlink())
                copied = copy / cpp.relative_to(root)
                self.assertGreaterEqual(
                    (copied / "_Pragma3.c").stat().st_mtime,
                    (copied / "mi1c.h").stat().st_mtime,
                )
            self.assertEqual(git(gcc, "rev-list", "--count", "HEAD"), "2")
