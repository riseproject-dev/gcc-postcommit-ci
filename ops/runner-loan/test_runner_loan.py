import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import client
import issuer
import queues
import service


def run(number, *, path=".github/workflows/staging.yaml", sha="new"):
    return {"id": number, "path": path, "head_sha": sha}


def job(number, state, label, runner_name=None, extra=()):
    return {
        "id": number,
        "status": state,
        "runner_name": runner_name,
        "labels": ["self-hosted", "Linux", "X64", label, *extra],
    }


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.actions = Mock()
        self.runs = {
            queues.POST: [run(1), run(3, path=queues.WORKFLOW)],
            queues.PRE: [run(2)],
        }
        self.jobs = {1: [], 2: [job(22, "queued", queues.PRE_LABEL)], 3: []}
        self.actions.active_runs.side_effect = lambda repo: iter(self.runs[repo])
        self.actions.jobs.side_effect = lambda repo, run_id: iter(self.jobs[run_id])
        self.actions.guarded_revision.side_effect = lambda sha: sha == "new"

    def test_donor_has_priority(self):
        self.jobs[1].append(job(11, "queued", queues.POST_LABEL))
        self.assertFalse(queues.check_queues(self.actions)[0])
        self.jobs[1] = [job(11, "in_progress", queues.POST_LABEL, queues.POST_RUNNER)]
        self.assertFalse(queues.check_queues(self.actions)[0])

    def test_other_hosts_and_hosted_jobs_do_not_prevent_loan(self):
        self.jobs[1] = [
            job(11, "in_progress", queues.POST_LABEL, "rise-gcc-ci-02"),
            {
                "id": 12,
                "status": "queued",
                "runner_name": None,
                "labels": ["ubuntu-24.04"],
            },
        ]
        self.jobs[3] = [job(31, "in_progress", queues.POST_LABEL, queues.POST_RUNNER)]
        self.assertTrue(queues.check_queues(self.actions)[0])

    def test_no_eligible_patch_job(self):
        self.jobs[2] = [
            job(22, "waiting", queues.PRE_LABEL),
            job(23, "queued", queues.PRE_LABEL, extra=("another-host",)),
        ]
        self.assertFalse(queues.check_queues(self.actions)[0])

    def test_old_revision_drains(self):
        self.runs[queues.POST][0] = run(1, sha="old")
        self.assertFalse(queues.check_queues(self.actions)[0])

    def test_only_the_real_reservation_can_sign(self):
        self.actions.get.return_value = dict(
            path=queues.WORKFLOW,
            head_branch="main",
            event="schedule",
            status="in_progress",
            run_attempt=2,
        )
        self.jobs[3] = [
            dict(
                status="in_progress",
                name=queues.LOAN_JOB,
                runner_name=queues.POST_RUNNER,
            )
        ]
        self.assertTrue(queues.owns_reservation(self.actions, 3, 2))
        self.assertFalse(queues.owns_reservation(self.actions, 3, 1))
        self.jobs[3][0]["runner_name"] = "rise-gcc-ci-02"
        self.assertFalse(queues.owns_reservation(self.actions, 3, 2))

    def test_all_native_workflow_jobs_on_01_wait_before_using_workspace(self):
        workflows = Path(__file__).resolve().parents[2] / ".github" / "workflows"
        native_jobs = 0
        for path in workflows.glob("*.yaml"):
            content = path.read_text()
            for job_body in content.split(
                "runs-on: [self-hosted, linux, x64, rise-gcc-ci]"
            )[1:]:
                native_jobs += 1
                first_step = job_body.split("    steps:", 1)[1].split("\n      - ", 2)[
                    1
                ]
                self.assertIn("runner.name == 'rise-gcc-ci-01'", first_step, path.name)
                self.assertIn(
                    "/usr/local/lib/rise-runner-loan/client.py wait",
                    first_step,
                    path.name,
                )
        self.assertGreaterEqual(native_jobs, 3)


class IssuerTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.actions = Mock()
        self.runtime = patch.dict(sys.modules, {"replenish": self.api})
        self.runtime.start()
        self.addCleanup(self.runtime.stop)
        for name, result in (
            ("Actions", self.actions),
            ("owns_reservation", True),
            ("check_queues", (True, "queued")),
        ):
            mocked = patch.object(issuer, name, return_value=result)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.base = dict(
            name="rise-precommit-regression-02",
            status="online",
            busy=True,
            labels=[{"name": queues.PRE_LABEL}],
        )
        self.actions.pages.return_value = [self.base]

    def test_no_issue_while_base_capacity_is_available(self):
        self.base["busy"] = False
        self.assertEqual(
            issuer.decide(dict(op="offer", run=3, attempt=1))["state"], "skip"
        )
        self.api.api.assert_not_called()

    def test_issued_configuration_is_bound_to_precommit_slot_01(self):
        self.api.api.return_value = {"runner": {"id": 42}, "encoded_jit_config": "test"}
        result = issuer.decide(dict(op="offer", run=3, attempt=1))
        self.assertEqual(result["id"], 42)
        method, path, token, body = self.api.api.call_args.args
        self.assertEqual(
            (method, path), ("POST", issuer.RUNNERS + "/generate-jitconfig")
        )
        self.assertEqual(body["name"], queues.PRE_RUNNER)
        self.assertIn(queues.PRE_LABEL, body["labels"])
        self.assertEqual(body["work_folder"], "/srv/work")

    def test_fence_preserves_busy_jobs_and_other_registrations(self):
        self.api.api.return_value = dict(
            id=42,
            name=queues.PRE_RUNNER,
            busy=True,
            labels=[{"name": queues.PRE_RUNNER}, {"name": queues.PRE_LABEL}],
        )
        self.assertEqual(issuer.decide(dict(op="fence", id=42))["state"], "busy")
        self.assertEqual(self.api.api.call_count, 1)
        self.api.api.return_value["name"] = self.base["name"]
        with self.assertRaises(ValueError):
            issuer.decide(dict(op="retire", id=42))
        self.assertEqual(self.api.api.call_count, 2)


class LoanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("dispatch.lock", "worker.lock"):
            (self.root / name).touch()

    def test_disconnected_reservation_never_starts_runner(self):
        with patch.object(service, "RUNTIME", self.root), patch.object(
            service, "disconnected", return_value=True
        ), patch.object(service, "call_issuer") as issuer:
            self.assertTrue(service.lend(1, 1).startswith("SKIP"))
            issuer.assert_not_called()

    def test_dispatch_and_single_use_return(self):
        reply = {"state": "lease", "config": "synthetic", "id": 4}
        with patch.object(service, "RUNTIME", self.root), patch.object(
            service, "disconnected", return_value=False
        ), patch.object(service, "unit_state", return_value="inactive"), patch.object(
            service, "call_issuer", return_value=reply
        ) as issuer, patch.object(
            service.subprocess, "run"
        ) as start, patch.object(
            service, "monitor", return_value="RETURN registration 4"
        ) as monitor:
            self.assertEqual(service.lend(1, 2), "RETURN registration 4")
            issuer.assert_called_once_with(op="offer", run=1, attempt=2)
            start.assert_called_once()
            monitor.assert_called_once_with(4)

    def test_job_guard_survives_dispatcher_exit(self):
        script = "import client,sys; from pathlib import Path; client.RUNTIME=Path(sys.argv[1]); client.wait_for_slot()"
        with (self.root / "worker.lock").open("rb") as live_worker:
            fcntl.flock(live_worker, fcntl.LOCK_EX)
            proc = subprocess.Popen(
                [sys.executable, "-c", script, self.temp.name],
                cwd=Path(client.__file__).parent,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(0.25)
                fcntl.flock(live_worker, fcntl.LOCK_UN)
                self.assertEqual(proc.wait(5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_assigned_worker_finishes_without_stop_or_withdrawal(self):
        with patch.object(
            service,
            "unit_state",
            side_effect=["active", "active", "inactive", "inactive"],
        ), patch.object(
            service,
            "call_issuer",
            side_effect=[{"state": "busy"}, {"state": "retired"}, {"state": "retired"}],
        ) as issuer, patch.object(
            service.subprocess, "run"
        ) as stop, patch.object(
            service.time, "sleep"
        ):
            self.assertIn("assigned job observed=True", service.monitor(4))
            stop.assert_not_called()
            self.assertEqual(
                [c.kwargs["op"] for c in issuer.call_args_list],
                ["status", "fence", "retire"],
            )

    def test_idle_registration_is_fenced_before_return(self):
        statuses = [
            {"state": "online"},
            {"state": "fenced"},
            {"state": "fenced"},
            {"state": "fenced"},
            {"state": "retired"},
        ]
        with patch.object(
            service,
            "unit_state",
            side_effect=["active", "active", "inactive", "inactive"],
        ), patch.object(
            service, "call_issuer", side_effect=statuses
        ) as api, patch.object(
            service, "local_job_running", return_value=False
        ), patch.object(
            service.time, "monotonic", side_effect=[0, 181, 181, 272]
        ), patch.object(
            service.time, "sleep"
        ), patch.object(
            service.subprocess, "run"
        ) as stop:
            self.assertIn("assigned job observed=False", service.monitor(9))
            self.assertEqual(
                [c.kwargs["op"] for c in api.call_args_list],
                ["status", "fence", "status", "fence", "retire"],
            )
            stop.assert_called_once()

    def test_assignment_racing_with_fence_is_left_to_finish(self):
        with patch.object(
            service,
            "unit_state",
            side_effect=["active", "active", "inactive", "inactive"],
        ), patch.object(
            service,
            "call_issuer",
            side_effect=[
                {"state": "online"},
                {"state": "busy"},
                {"state": "retired"},
                {"state": "retired"},
            ],
        ), patch.object(
            service, "local_job_running", return_value=False
        ), patch.object(
            service.time, "monotonic", side_effect=[0, 190]
        ), patch.object(
            service.time, "sleep"
        ), patch.object(
            service.subprocess, "run"
        ) as stop:
            self.assertIn("assigned job observed=True", service.monitor(9))
            stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
