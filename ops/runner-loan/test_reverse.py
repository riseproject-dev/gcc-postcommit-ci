from contextlib import contextmanager
import fcntl
from pathlib import Path
import socket
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import queues
import reverse
import reverse_service
import standby


def job(number, state, labels, runner=None, name="build"):
    return dict(id=number, status=state, runner_name=runner, labels=labels, name=name)


def run(number, path, **values):
    return dict(id=number, path=path, head_branch="main", event="schedule", **values)


class ReverseQueueTests(unittest.TestCase):
    def setUp(self):
        pre, post = queues.PRE, queues.POST
        self.api = Mock()
        self.runs = {pre: [run(1, "patch.yaml")], post: [run(2, "trunk.yaml")]}
        self.jobs = {
            1: [],
            2: [
                job(i, "in_progress", ["self-hosted", queues.POST_LABEL], name)
                for i, name in enumerate(sorted(reverse.NATIVE_POST))
            ]
            + [job(25, "queued", ["self-hosted", queues.POST_LABEL])],
        }
        self.api.active_runs.side_effect = lambda repo: self.runs[repo]
        self.api.jobs.side_effect = lambda repo, num: self.jobs[num]
        self.api.pages.return_value = []

    def test_all_four_native_hosts_must_be_busy_before_borrowing_07(self):
        self.assertEqual(
            reverse.NATIVE_POST, {f"rise-gcc-ci-{i:02}" for i in range(1, 5)}
        )
        self.assertEqual(reverse.PRE_NAME, "rise-precommit-regression-07")
        self.assertTrue(reverse.eligible(self.api)[0])
        self.jobs[2][2]["runner_name"] = "rise-gcc-ci-07-pilot"
        self.assertFalse(reverse.eligible(self.api)[0])

    def test_donor_queue_and_running_job_win(self):
        self.assertTrue(reverse.eligible(self.api)[0])
        self.jobs[1] = [job(9, "queued", ["self-hosted", queues.PRE_LABEL])]
        self.assertFalse(reverse.eligible(self.api)[0])
        self.jobs[1] = [job(9, "in_progress", ["self-hosted"], reverse.PRE_NAME)]
        self.assertFalse(reverse.eligible(self.api)[0])

    def test_receiver_needs_a_matching_queue_and_all_four_native_builds(self):
        self.jobs[2][-1]["labels"].append("a-different-slot")
        self.assertFalse(reverse.eligible(self.api)[0])
        self.jobs[2][-1]["labels"].pop()
        busy = self.jobs[2].pop(0)
        self.assertFalse(reverse.eligible(self.api)[0])
        self.runs[queues.POST].append(run(3, queues.WORKFLOW))
        self.jobs[3] = [busy]
        self.assertFalse(reverse.eligible(self.api)[0])

    def test_heartbeat_yields_to_either_build_queue(self):
        self.assertFalse(reverse.eligible(self.api, heartbeat=True)[0])
        self.jobs[2] = []
        self.assertTrue(reverse.eligible(self.api, heartbeat=True)[0])
        self.jobs[1] = [job(35, "queued", ["self-hosted", reverse.PRE_NAME])]
        self.assertFalse(reverse.eligible(self.api, heartbeat=True)[0])

    def test_rollout_waits_for_the_other_default_branch(self):
        self.api.get.side_effect = HTTPError("test", 404, "missing", {}, None)
        for mode in ("reserve", "offer", "heartbeat"):
            self.assertFalse(reverse.check(self.api, mode)[0])
        self.api.get.side_effect = HTTPError("test", 403, "forbidden", {}, None)
        with self.assertRaises(HTTPError):
            reverse.check(self.api, "reserve")

    def test_reservation_matches_repo_workflow_attempt_event_and_host(self):
        issued = run(3, reverse.RESERVATION, run_attempt=1, status="in_progress")
        self.api.get.return_value = issued
        self.jobs[3] = [
            job(
                33,
                "in_progress",
                ["self-hosted", "rise-precommit-loan-07"],
                reverse.PRE_NAME,
                reverse.RESERVE_JOB,
            )
        ]
        self.assertTrue(reverse.reservation(self.api, 3, 1))
        self.assertFalse(reverse.reservation(self.api, 3, 2))
        with patch.dict(self.jobs[3][0], labels=["self-hosted", queues.PRE_LABEL]):
            self.assertFalse(reverse.reservation(self.api, 3, 1))
        for field, value in [
            ("head_branch", "topic"),
            ("event", "push"),
            ("path", "unrelated.yml"),
        ]:
            with patch.dict(issued, {field: value}):
                self.assertFalse(reverse.reservation(self.api, 3, 1))
        self.jobs[3][0]["runner_name"] = "other"
        self.assertFalse(reverse.reservation(self.api, 3, 1))

    def test_offer_must_be_recent_and_attached_to_a_trusted_workflow(self):
        now = datetime.now(timezone.utc)
        offered = run(4, reverse.RETURN, run_started_at=now.isoformat())
        self.api.pages.return_value = [offered]
        active = job(43, "in_progress", ["ubuntu-24.04"], name=reverse.OFFER_JOB)
        active["started_at"] = now.isoformat()
        self.jobs[4] = [active]
        self.assertEqual(reverse.active_offer(self.api, now), "build")
        self.assertIsNone(reverse.active_offer(self.api, now + timedelta(minutes=16)))
        self.jobs[4] = [
            job(44, "queued", ["rise-return-07"], name=reverse.HEARTBEAT_JOB)
        ]
        self.assertEqual(reverse.active_offer(self.api, now), "heartbeat")
        self.assertIsNone(reverse.active_offer(self.api, now + timedelta(minutes=30)))
        offered["event"] = "pull_request"
        self.assertIsNone(reverse.active_offer(self.api, now))


class ReturnTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.tick = 0

    def advance(self, n):
        self.tick += n

    def test_idle_listener_gets_a_return_after_pickup_window(self):
        with patch.object(standby, "reserved_run", return_value=123), patch.object(
            standby, "post_claimed", return_value=False
        ):
            self.assertTrue(
                standby.needs_return(
                    self.api, clock=lambda: self.tick, sleep=self.advance
                )
            )
        self.assertEqual(self.tick, 180)

    def test_real_job_takes_priority_over_a_return(self):
        with patch.object(standby, "post_claimed", return_value=True):
            self.assertFalse(standby.needs_return(self.api))
            self.api.jobs.return_value = [
                job(44, "queued", [], name=reverse.RETURN_JOB)
            ]
            self.assertTrue(standby.stale_ticket(self.api, 123))
        self.api.jobs.return_value[0]["status"] = "in_progress"
        self.assertFalse(standby.stale_ticket(self.api, 123))

    def test_unclaimed_ticket_expires(self):
        self.api.jobs.return_value = [job(44, "queued", [], name=reverse.HEARTBEAT_JOB)]
        with patch.object(standby, "post_claimed", return_value=False):
            self.assertTrue(
                standby.stale_ticket(
                    self.api, 123, clock=lambda: self.tick, sleep=self.advance
                )
            )
        self.assertEqual(self.tick, 35 * 60)


class ServiceTests(unittest.TestCase):
    def test_occupied_slot_or_lost_reservation_never_starts_a_listener(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            reverse_service, "LOCK", Path(temp) / "slot"
        ), patch.object(
            reverse_service, "reservation", return_value=False
        ), patch.object(
            reverse_service.subprocess, "run"
        ) as launch:
            with reverse_service.LOCK.open("wb") as lock:
                for reason in ("occupied", "reservation"):
                    with self.subTest(reason=reason), self.connection() as pair:
                        pair[0].sendall(b'[12,1,"fixture"]\n')
                        if reason == "occupied":
                            fcntl.flock(lock, fcntl.LOCK_EX)
                        else:
                            fcntl.flock(lock, fcntl.LOCK_UN)
                        self.assertIn(reason, reverse_service.serve(pair[1]))
            launch.assert_not_called()

    @staticmethod
    @contextmanager
    def connection():
        left, right = socket.socketpair()
        with left, right:
            yield left, right

    def test_disconnect_before_start_and_one_shot_listener(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
            reverse_service, "LOCK", Path(temp) / "slot"
        ), patch.object(
            reverse_service, "reservation", return_value=True
        ), patch.object(
            reverse_service, "admission", return_value=(True, "ready")
        ), patch.object(
            reverse_service.subprocess, "run"
        ) as launch:
            reverse_service.LOCK.touch()
            with self.connection() as (client, server):
                client.sendall(b'[12,1,"fixture"]\n')
                client.close()
                self.assertIn("ended", reverse_service.serve(server))
            launch.assert_not_called()
            with self.connection() as (client, server):
                client.sendall(b'[12,1,"fixture"]\n')
                self.assertTrue(reverse_service.serve(server).startswith("RETURN"))
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-1], "--once")
            self.assertEqual(len(launch.call_args.kwargs["pass_fds"]), 1)
