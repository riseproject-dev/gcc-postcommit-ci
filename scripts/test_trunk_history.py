"""Only compare exact test identities from independent production runs."""

from contextlib import contextmanager
from dataclasses import replace
from io import StringIO
import unittest

from trunk_history import Baseline, baselines, history, summary
from trunk_regressions import format_verified
from trunk_sum_artifacts import EvidenceUnavailable

REPO = "owner/gcc-postcommit-ci"
TARGET = "gcc-linux-rv64gc-lp64d-non-multilib"
CASE = "gfortran.dg/transfer_class_5.f90   -O2  execution test"
BOARD = "riscv-sim/-march=rv64gc/-mabi=lp64d/-mcmodel=medlow"


def report(a, b, targets=(TARGET,)):
    entries = []
    for target in targets:
        heading = (
            f"**<code>{target}</code>** · <code>{a*12}</code> → <code>{b*12}</code>"
        )
        entries.append((heading, "gfortran", "rv64gc lp64d medlow", ((CASE, 1, 0),)))
    return "\n".join(format_verified(entries))


def raw(
    state,
    board=BOARD,
    driver="gfortran.dg/dg.exp",
    case=CASE,
    triple="riscv64-linux-gnu",
):
    return f"Target is {triple}\nRunning target {board}\nRunning /w/gcc/testsuite/{driver} ...\n{state}: {case}\n"


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.records = [
            Baseline(n + 450, c * 40, n, "") for n, c in enumerate("abcde", 1)
        ]
        self.records[1] = replace(self.records[1], verified=report("a", "b"))
        self.records[3] = replace(self.records[3], verified=report("c", "d"))
        self.run = dict(
            head_repository=dict(full_name=REPO),
            head_branch="main",
            path=".github/workflows/run-frequent.yaml",
            event="schedule",
            conclusion="success",
        )
        self.logs = {n: raw("PASS" if n % 2 else "FAIL") for n in range(1, 6)}
        self.requests = []

    @contextmanager
    def load(self, repo, run, name):
        self.requests.append((repo, run, name))
        if run not in self.logs:
            raise EvidenceUnavailable("expired")
        self.url = f"sum-{run}"
        self.run_id = run
        yield self

    def open_tool(self, tool):
        self.assertEqual(tool, "gfortran")
        return StringIO(self.logs[self.run_id])

    def compare(self, records=None):
        return history(REPO, records or self.records[:3], lambda _: self.run, self.load)

    def test_two_recurrences_share_one_entry_with_all_evidence(self):
        observed = self.compare(self.records)
        self.assertFalse(observed["gaps"])
        self.assertEqual(len(observed["cases"]), 1)
        case = observed["cases"][0]
        self.assertEqual(case["board"], BOARD)
        self.assertEqual(case["case"], CASE)
        self.assertEqual(case["sequences"][0]["sums"], ["sum-1", "sum-2", "sum-3"])
        self.assertEqual(case["sequences"][1]["issues"], [453, 454, 455])
        self.assertEqual(
            self.requests[1],
            (REPO, 2, f"gcc-linux-rv64gc-lp64d-{'b'*40}-non-multilib-sum-files"),
        )
        self.assertIn("FAIL #452", "\n".join(summary(REPO, observed)))

    def test_repeated_failure_and_latest_observation_are_separate(self):
        self.logs[3] = raw("FAIL")
        result = self.compare(self.records[:4])
        self.assertFalse(result["cases"])
        (case,) = result["repeated_failures"]
        self.assertEqual(case["sequences"][0]["issues"], [451, 452, 453])
        self.assertEqual(case["latest"]["outcome"], "FAIL")
        self.assertEqual(case["latest"]["sums"], "sum-4")
        self.assertIn("FAIL #454", "\n".join(summary(REPO, result)))
        self.logs[4] = raw("PASS")
        result = self.compare(self.records[:4])
        self.assertEqual(result["repeated_failures"][0]["latest"]["outcome"], "PASS")
        self.assertFalse(result["cases"])

    def test_latest_cannot_bridge_gaps_or_transfer_a_pass_between_boards(self):
        self.logs[3] = raw("FAIL")
        for line in (raw("PASS", board="other"), raw("UNRESOLVED"), raw("PASS") * 2):
            self.logs[4] = line
            (case,) = self.compare(self.records[:4])["repeated_failures"]
            self.assertEqual(case["latest"]["outcome"], "unknown")
        self.logs[3] = raw("UNRESOLVED")
        result = self.compare(self.records)
        self.assertFalse(result["repeated_failures"])
        self.assertFalse(result["cases"])
        self.assertTrue(result["gaps"])

    def test_do_not_use_an_unverifiable_or_duplicate_latest_run(self):
        def unavailable(endpoint):
            if endpoint.endswith("/4"):
                raise EvidenceUnavailable("missing metadata")
            return self.run

        records = self.records[:4]
        result = history(REPO, records, unavailable, self.load)
        self.assertIn("run 4", result["gaps"][0])
        self.assertEqual(result["cases"][0]["latest"]["outcome"], "unknown")
        records[-1] = replace(records[-1], run=2)
        self.assertEqual(
            self.compare(records)["cases"][0]["latest"]["outcome"], "unknown"
        )

    def test_each_run_is_read_once_and_a_later_failure_is_visible(self):
        self.logs[5] = raw("FAIL")
        result = self.compare(self.records)
        self.assertEqual(result["cases"][0]["latest"]["outcome"], "FAIL")
        self.assertEqual(result["repeated_failures"][0]["latest"]["outcome"], "FAIL")
        self.assertEqual(len(self.requests), 5)

    def test_exact_scope_and_unique_outcome_required(self):
        for line in (
            raw("UNRESOLVED"),
            raw("FAIL"),
            raw("XFAIL"),
            raw("PASS", board=BOARD + "-other"),
            raw("PASS", driver="gcc/dg.exp"),
            raw("PASS", case=CASE.replace("O2", "O3")),
            raw("PASS", triple="riscv32-elf"),
            raw("PASS") * 2,
            "",
        ):
            self.logs[3] = line
            self.assertEqual(self.compare()["cases"], [])
        self.logs[3] = raw("PASS")
        self.logs[2] = raw("PASS")
        self.assertEqual(self.compare()["cases"], [])

    def test_missing_archive_and_abnormal_runs_never_confirm_recovery(self):
        del self.logs[2]
        self.assertIn("#452 (run 2)", self.compare()["gaps"][0])
        self.logs[2] = raw("FAIL")
        for field, value in (
            ("path", "other"),
            ("event", "pull_request"),
            ("head_branch", "feature"),
            ("head_repository", dict(full_name="other/repo")),
            ("conclusion", "failure"),
        ):
            original = self.run[field]
            self.run[field] = value
            self.assertEqual(self.compare()["cases"], [])
            self.run[field] = original

    def test_a_separate_run_at_the_failing_revision_is_stronger_evidence(self):
        a, b, c = self.records[:3]
        report = self.compare([a, b, replace(c, sha=b.sha)])
        self.assertTrue(report["cases"][0]["sequences"][0]["same_gcc_retest"])
        self.assertIn("same GCC revision on retest", "\n".join(summary(REPO, report)))
        self.assertFalse(self.compare()["cases"][0]["sequences"][0]["same_gcc_retest"])
        self.assertFalse(self.compare([a, b, b])["cases"])

    def test_linkage_and_distinct_runs(self):
        a, b, c = self.records[:3]
        for wrong in (
            replace(b, run=a.run),
            replace(b, run=0),
            replace(b, sha=a.sha),
            replace(b, sha=c.sha),
            replace(b, verified=report("e", "b")),
        ):
            self.assertFalse(self.compare([a, wrong, c])["cases"])
        self.assertFalse(self.requests)

    def test_shared_report_includes_all_targets(self):
        second = "gcc-linux-rv64gcv-lp64d-multilib"
        self.records[1] = replace(
            self.records[1], verified=report("a", "b", (TARGET, second))
        )
        self.assertEqual(
            {x["target"] for x in self.compare()["cases"]}, {TARGET, second}
        )
        self.assertIn(
            (REPO, 2, f"gcc-linux-rv64gcv-lp64d-{'b'*40}-multilib-sum-files"),
            self.requests,
        )

    def test_only_production_baselines_and_unambiguous_run_links(self):
        link = f"Associated run is: https://github.com/{REPO}/actions/runs/7\n"
        issue = dict(
            title="Testsuite Status " + "a" * 40,
            number=451,
            body=link,
            labels=[dict(name="valid-baseline")],
        )
        for label in (
            "bisect",
            "staging",
            "build-failure",
            "invalid",
            "testsuite-failure",
        ):
            invalid = dict(issue, labels=issue["labels"] + [dict(name=label)])
            data = [
                invalid,
                dict(issue, pull_request={}),
                dict(issue, body=link + link),
                issue,
            ]
            self.assertEqual([r.run for r in baselines(REPO, lambda _: data)], [7, 0])
