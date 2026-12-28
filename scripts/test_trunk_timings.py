import unittest
from trunk_timings import timings


def job(target, phase, minute, start, end, result="success"):
    def date(n):
        return f"2026-12-26T00:{n:02}:00Z"

    return dict(
        name=f"run-workflow / creg (linux, {target}, non-multilib) / {phase}",
        created_at=date(minute),
        started_at=date(start),
        completed_at=date(end),
        conclusion=result,
        steps=(
            [dict(name="Run Testsuite", started_at=date(start), completed_at=date(end))]
            if phase != "build"
            else []
        ),
    )


class TimingsTests(unittest.TestCase):
    def test_build_and_test_form_one_row_with_wait_and_handoff(self):
        rows = list(
            timings(
                [
                    job("rv64gc", "test", 12, 13, 35),
                    job("rv32gc", "run-on-self-hosted", 0, 4, 28),
                    job("rv64gc", "build", 0, 2, 10),
                    job("rv64gc", "rerun-timeouts", 36, 37, 38, "skipped"),
                ]
            )
        )
        self.assertIn("35.0 minutes elapsed across 2 targets", rows[1])
        self.assertEqual(
            rows[-2], "linux, rv64gc, non-multilib | test | success | 3.0 | 22.0 | 35.0"
        )
        self.assertEqual(
            rows[-1],
            "linux, rv32gc, non-multilib | run-on-self-hosted | success | 4.0 | 24.0 | 28.0",
        )

    def test_failure_and_retry(self):
        failed = job("rv32gc", "build", 0, 1, 6, "failure")
        self.assertIn("build | failure", list(timings([failed]))[-1])
        retried = job("rv32gc", "rerun-timeouts", 7, 8, 15)
        self.assertIn("rerun-timeouts | success", list(timings([failed, retried]))[-1])
        self.assertEqual(list(timings([job("rv32gc", "check", 1, 2, 3)])), [])
