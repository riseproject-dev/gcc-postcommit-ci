import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "download_source_cache.sh"
CURL = """#!/usr/bin/env python3
import os, sys
from pathlib import Path

args = sys.argv[1:]
assert args[args.index('--header') + 1] == '@-'
assert sys.stdin.read() == 'Authorization: Bearer fixture-only\\n'
assert {'--speed-time', '--max-time', '--connect-timeout', '--continue-at'} <= set(args)
out = Path(args[args.index('--output') + 1])
source = Path(os.environ['FIXTURE']).read_bytes()
offset = out.stat().st_size if out.exists() else 0
with open('offsets', 'a') as log:
    print(offset, file=log)
count = len(Path('offsets').read_text().splitlines())
mode = os.environ['MODE']
assert 0 < int(args[args.index('--max-time') + 1]) <= 2700
if mode in {'slow', 'too-slow', 'slow-stall'} and count <= 3:
    percent = {'slow': 87, 'too-slow': 70, 'slow-stall': 87}[mode]
    out.write_bytes(source[:len(source) * percent * count // 300])
    sys.exit(28)
if mode == 'slow-stall':
    sys.exit(28)
if mode == 'stalled':
    sys.exit(28)
if mode == 'growing' or (mode == 'three-resets' and count <= 3):
    with out.open('ab') as dest:
        dest.write(source[offset:offset + (1 if mode == 'growing' else 23)])
    sys.exit(56)
if mode == 'last-byte':
    out.write_bytes(source)
    sys.exit(28)
if mode in {'timeout', 'short', 'range', 'range416'} and count == 1:
    out.write_bytes(source[:19])
    sys.exit(0 if mode == 'short' else 28)
if count == 2 and mode in {'range', 'range416'}:
    print('416' if mode == 'range416' else '200', end='')
    sys.exit(22 if mode == 'range416' else 33)
if mode == 'corrupt' or (mode == 'first-corrupt' and count == 1):
    source = bytes(len(source))
with out.open('ab') as dest:
    dest.write(source[offset:])
print('206' if offset else '200', end='')
"""


class SourceDownloadTests(unittest.TestCase):
    def setup_fixture(self, mode, *, bad_name=False, member="cache.zip"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with zipfile.ZipFile(root / "outer.zip", "w") as archive:
            archive.writestr(member, b"fixture source cache")
        archive = (root / "outer.zip").read_bytes()
        bins = root / "bin"
        bins.mkdir()
        name = "unrelated" if bad_name else "gcc-sources-example"
        digest = hashlib.sha256(archive).hexdigest()
        programs = {
            "gh": "#!/bin/sh\nprintf '%s\\n' '17\t"
            + f"{len(archive)}\tsha256:{digest}\t{name}'\n",
            "curl": CURL,
            "sleep": "#!/bin/sh\nexit 0\n",
        }
        for cmd, content in programs.items():
            file = bins / cmd
            file.write_text(content)
            file.chmod(0o755)
        (root / "cache.zip").write_bytes(b"previous cache")
        env = dict(
            os.environ,
            PATH=str(bins) + os.pathsep + os.environ["PATH"],
            FIXTURE=str(root / "outer.zip"),
            MODE=mode,
            GH_TOKEN="fixture-only",
            GITHUB_REPOSITORY="riseproject-dev/gcc-postcommit-ci",
            GITHUB_RUN_ID="10",
            SOURCE_ARTIFACT="gcc-sources-example",
        )
        if mode in {"slow", "too-slow", "slow-stall"}:
            # Advance the shell clock between transfers without waiting hours.
            clock = root / "clock"
            clock.write_text(
                "sleep() { SECONDS=$((2700 * $(wc -l <offsets) + 20)); }\n"
            )
            env["BASH_ENV"] = str(clock)
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        offsets = root / "offsets"
        self.assertNotIn("fixture-only", result.stdout + result.stderr)
        self.assertEqual(list(root.glob(".source-download.*")), [])
        return (
            result,
            (root / "cache.zip").read_bytes(),
            (
                [int(n) for n in offsets.read_text().splitlines()]
                if offsets.exists()
                else []
            ),
        )

    def test_resumes_timeouts_and_short_responses(self):
        for mode in ["timeout", "short"]:
            with self.subTest(mode=mode):
                result, cache, offsets = self.setup_fixture(mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(cache, b"fixture source cache")
                self.assertEqual(offsets, [0, 19])

    def test_restarts_if_range_or_digest_rejects_partial_file(self):
        for mode, expected in [
            ("range", [0, 19, 0]),
            ("range416", [0, 19, 0]),
            ("first-corrupt", [0, 0]),
        ]:
            with self.subTest(mode=mode):
                result, cache, offsets = self.setup_fixture(mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(cache, b"fixture source cache")
                self.assertEqual(offsets, expected)

    def test_progress_can_resume_after_three_interruptions(self):
        for mode, expected in [("three-resets", [0, 23, 46, 69]), ("last-byte", [0])]:
            with self.subTest(mode=mode):
                result, cache, offsets = self.setup_fixture(mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(cache, b"fixture source cache")
                self.assertEqual(offsets, expected)

    def test_only_a_nearly_finished_download_can_use_the_extra_transfer(self):
        for mode, count in (("slow", 4), ("too-slow", 3), ("slow-stall", 4)):
            with self.subTest(mode=mode):
                result, cache, offsets = self.setup_fixture(mode)
                self.assertEqual(len(offsets), count, result.stderr)
                self.assertEqual(sorted(set(offsets)), offsets)
                if mode == "slow":
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(cache, b"fixture source cache")
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(cache, b"previous cache")

    def test_failure_preserves_previous_cache(self):
        for mode, options, expected in [
            ("stalled", {}, [0, 0, 0]),
            ("growing", {}, list(range(8))),
            ("corrupt", {}, [0, 0, 0]),
            ("unused", {"bad_name": True}, []),
            ("unused", {"member": "unexpected.zip"}, [0, 0, 0]),
        ]:
            with self.subTest(mode=mode, options=options):
                result, cache, offsets = self.setup_fixture(mode, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(cache, b"previous cache")
                self.assertEqual(offsets, expected)
