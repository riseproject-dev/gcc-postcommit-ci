from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import trunk_build_ice as ice

REPO = "riseproject-dev/gcc-postcommit-ci"
SHA = "a" * 40
DIAGNOSTIC = b"getaddrinfo.c:2622:1: internal compiler error: in propagate_controlled_uses, at ipa-prop.cc:6203"
REPORT = "\n".join(
    [
        "|Build Failures|Additional Info|",
        "|---|---|",
        f"|gcc-linux-rv64gcv-lp64d-{SHA}-multilib|Check logs|",
        f"|gcc-linux-rv32gc-ilp32d-{SHA}-non-multilib|Check logs|",
        f"|gcc-newlib-rv64gc-lp64d-{'b'*40}-multilib|Check logs|",
    ]
)
BOT = dict(login="github-actions[bot]")


def issue(n, label, body):
    return dict(
        number=n,
        title="Testsuite Status " + "b" * 40,
        labels=[dict(name=label)],
        user=BOT,
        body=body,
    )


class BuildTests(unittest.TestCase):
    def test_correlates_exact_input_and_function_across_line_changes(self):
        current = ice.first_crash([DIAGNOSTIC], 12)
        earlier = ice.first_crash(
            [b"warning", DIAGNOSTIC.replace(b"6203", b"6197")], 10
        )
        self.assertEqual(current.key, earlier.key)
        for old, new in [
            (b"addrinfo", b"other"),
            (b"2622", b"2623"),
            (b"propagate", b"calculate"),
            (b"ipa-prop", b"ipa-other"),
        ]:
            self.assertNotEqual(
                current.key, ice.first_crash([DIAGNOSTIC.replace(old, new)], 10).key
            )
        self.assertIsNone(
            ice.first_crash([b"internal compiler error: unexpected", DIAGNOSTIC], 1)
        )

    def test_one_group_retains_both_artifact_links_and_previous_issue(self):
        a = ice.first_crash([DIAGNOSTIC], 31)
        b = ice.first_crash([DIAGNOSTIC.replace(b"6203", b"6197")], 32)
        baseline = issue(
            44,
            "valid-baseline",
            f"Associated run is: https://github.com/{REPO}/actions/runs/17",
        )
        previous = issue(45, "build-failure", ice.marker(a.key))
        with patch.object(ice, "read_log", side_effect=[a, b]) as load:
            header = ice.describe(
                REPO,
                81,
                SHA,
                REPORT,
                load,
                lambda path: [baseline] if "valid-baseline" in path else [previous],
            )
            self.assertEqual(load.call_count, 2)
        self.assertIn("#44", header)
        self.assertIn("#45", header)
        self.assertEqual(header.count("GCC PR ipa/130074"), 1)
        for n in (31, 32):
            self.assertIn(f"/runs/81/artifacts/{n}", header)
        self.assertNotIn("newlib", header)

    def test_excludes_invalid_history_and_unrelated_issues(self):
        key = ice.first_crash([DIAGNOSTIC], 1).key
        match = issue(8, "build-failure", ice.marker(key))
        items = [
            dict(match, user={"login": "other"}),
            dict(match, pull_request={}),
            dict(match, title=f"Testsuite Status {SHA}"),
            dict(match, body="same function"),
            dict(match, labels=match["labels"] + [{"name": "staging"}]),
        ]
        self.assertIsNone(ice.previous(key, items, SHA))

    def test_missing_logs_do_not_invent_a_cause(self):
        def missing(*args):
            raise ice.EvidenceUnavailable("private diagnostics")

        header = ice.describe(REPO, 81, SHA, REPORT, missing, lambda path: [])
        self.assertIn("cannot serve as a baseline", header)
        self.assertNotIn("private", header)
        self.assertNotIn("GCC PR", header)

    def test_only_the_named_stderr_is_read_without_extracting_files(self):
        name = f"linux-rv32gc-ilp32d-{SHA}-non-multilib-build-log"

        def archive(filename, payload):
            stream = BytesIO()
            with ZipFile(stream, "w") as z:
                z.writestr(filename, payload)
            return stream.getvalue()

        @contextmanager
        def download(repo, artifact):
            data = archive(
                name + ".zip", archive("build/" + name + "-stderr.log", DIAGNOSTIC)
            )
            with ZipFile(BytesIO(data)) as z:
                yield z

        with patch.object(ice, "_download", download), patch.object(
            ice, "_find_artifacts"
        ) as find:
            find.return_value = [dict(id=43, size_in_bytes=999)]
            self.assertEqual(ice.read_log(REPO, 81, name).artifact, 43)
            find.assert_called_with(f"repos/{REPO}/actions/runs/81/artifacts", name)
            find.return_value *= 2
            self.assertIsNone(ice.read_log(REPO, 81, name))

    def test_keeps_verdict_and_original_report(self):
        with TemporaryDirectory() as work, patch.object(
            Path, "cwd", return_value=Path(work)
        ), patch.dict(
            os.environ, GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="81", REPORT_SHA=SHA
        ), patch.object(
            ice, "describe", return_value="Grouped"
        ) as describe:
            root = Path(work)
            (root / "issue.md").write_text(REPORT)
            for labels in ("new-regressions", "build-failure,new-regressions"):
                (root / "labels.txt").write_text(labels)
                ice.main()
                self.assertEqual((root / "labels.txt").read_text(), labels)
                self.assertTrue((root / "issue.md").read_text().endswith(REPORT))
            describe.assert_called_once()
            self.assertTrue((root / "issue.md").read_text().startswith("Grouped"))
