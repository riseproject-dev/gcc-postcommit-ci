"""Choose a single post-commit build for the spare slot on GCC host 07."""

import os
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError

from queues import Actions, POST, POST_LABEL, PRE, PRE_LABEL, routing_labels


PRE_NAME = "rise-precommit-regression-07"
RESERVE_LABEL = "rise-precommit-loan-07"
POST_NAME = "rise-gcc-ci-loan-07"
RESERVATION = ".github/workflows/lend-runner-07.yaml"
RESERVE_JOB = "Reserve 07 for post-commit"
RETURN = ".github/workflows/return-runner-07.yaml"
OFFER_JOB = "Offer the standby listener on 07"
RETURN_JOB = "Return idle 07"
HEARTBEAT_JOB = "Check standby registration on 07"
NATIVE_POST = {
    "rise-gcc-ci-01",
    "rise-gcc-ci-02",
    "rise-gcc-ci-03",
    "rise-gcc-ci-04",
}


def trusted(run, path):
    return (
        run["path"].split("@", 1)[0] == path
        and run["head_branch"] == "main"
        and run["event"] in {"schedule", "workflow_dispatch"}
    )


def workflow_available(actions, repo, path):
    try:
        workflow = actions.get(repo, "actions/workflows/" + path.rsplit("/", 1)[1])
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    return workflow["state"] == "active"


def reservation(actions, run_id, attempt):
    run = actions.get(PRE, f"actions/runs/{run_id}")
    if (
        not trusted(run, RESERVATION)
        or run["run_attempt"] != attempt
        or run["status"] != "in_progress"
    ):
        return False
    return any(
        j["name"] == RESERVE_JOB
        and j["runner_name"] == PRE_NAME
        and RESERVE_LABEL in routing_labels(j)
        and j["status"] == "in_progress"
        for j in actions.jobs(PRE, run_id)
    )


def eligible(actions, *, heartbeat=False):
    for run in actions.active_runs(PRE):
        if trusted(run, RESERVATION):
            continue
        for job in actions.jobs(PRE, run["id"]):
            labels = routing_labels(job)
            if (
                job["status"] == "queued"
                and "self-hosted" in labels
                and labels.intersection({PRE_LABEL, RESERVE_LABEL})
            ) or (job["status"] == "in_progress" and job["runner_name"] == PRE_NAME):
                return False, f"Pre-commit job {job['id']} has priority"

    busy = set()
    waiting = False
    for run in actions.active_runs(POST):
        if run["path"].split("@", 1)[0] in {
            RETURN,
            ".github/workflows/lend-runner-01.yaml",
        }:
            continue
        for job in actions.jobs(POST, run["id"]):
            labels = routing_labels(job)
            if job["status"] == "in_progress":
                if job["runner_name"] == POST_NAME:
                    return False, "07 already has a post-commit job"
                busy.add(job["runner_name"])
            if job["status"] == "queued" and {"self-hosted", POST_LABEL} <= labels <= {
                "self-hosted",
                "linux",
                "x64",
                POST_LABEL,
            }:
                waiting = True
    if heartbeat:
        return not waiting, "Standby check requires both build queues to be clear"
    if not waiting or not NATIVE_POST <= busy:
        return False, "No overflow from the four native post-commit runners"
    return True, "07 can take one post-commit build"


def active_offer(actions, now=None):
    # Only real post builds are eligible during the offer's pickup window.
    # The offering workflow supplies a host-specific no-op if none is taken.
    now = now or datetime.now(timezone.utc)
    for run in actions.pages(
        POST,
        "actions/workflows/return-runner-07.yaml/runs",
        "workflow_runs",
        status="in_progress",
        branch="main",
    ):
        if not trusted(run, RETURN):
            continue
        for job in actions.jobs(POST, run["id"]):
            if job["name"] == OFFER_JOB and job["status"] == "in_progress":
                started = datetime.fromisoformat(
                    job["started_at"].replace("Z", "+00:00")
                )
                if (now - started).total_seconds() < 15 * 60:
                    return "build"
            if (
                job["name"] == HEARTBEAT_JOB
                and job["status"] == "queued"
                and "rise-return-07" in routing_labels(job)
            ):
                started = datetime.fromisoformat(
                    run["run_started_at"].replace("Z", "+00:00")
                )
                if (now - started).total_seconds() < 25 * 60:
                    return "heartbeat"
    return None


def reserved_run(actions):
    try:
        for run in actions.pages(
            PRE,
            "actions/workflows/lend-runner-07.yaml/runs",
            "workflow_runs",
            status="in_progress",
            branch="main",
        ):
            if trusted(run, RESERVATION) and reservation(
                actions, run["id"], run["run_attempt"]
            ):
                return run["id"]
    except HTTPError as error:
        if error.code != 404:
            raise
    return None


def post_claimed(actions):
    for run in actions.active_runs(POST):
        if run["path"].split("@", 1)[0] != RETURN and any(
            j["status"] == "in_progress" and j["runner_name"] == POST_NAME
            for j in actions.jobs(POST, run["id"])
        ):
            return True
    return False


def admission(actions):
    offer = active_offer(actions)
    if not offer:
        return False, "Waiting for a live post-commit offer"
    return eligible(actions, heartbeat=offer == "heartbeat")


def check(actions, mode):
    if mode == "reserve":
        if not workflow_available(actions, POST, RETURN):
            return False, "Waiting for the post-commit return workflow"
        return admission(actions)
    if not workflow_available(actions, PRE, RESERVATION):
        return False, "Waiting for the pre-commit reservation workflow"
    if mode == "heartbeat":
        return eligible(actions, heartbeat=True)
    if mode != "offer":
        raise ValueError("Expected reserve, offer or heartbeat")
    result = eligible(actions)
    if not result[0] and reserved_run(actions) and not post_claimed(actions):
        return True, "Restore the return path for an existing 07 reservation"
    return result


if __name__ == "__main__":
    ok, why = check(Actions(os.environ["GH_TOKEN"]), sys.argv[1])
    print(why)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"eligible={str(ok).lower()}", file=out)
