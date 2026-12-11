"""Give a real build first chance at 03 and retire idle maintenance tickets."""

import os
import subprocess
import sys
import time

from queues import Actions, ORG, POST
from reverse import HEARTBEAT_JOB, RETURN_JOB, post_claimed, reserved_run


def needs_return(actions, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + 18 * 60
    while clock() < deadline:
        if post_claimed(actions):
            return False
        if reserved_run(actions):
            deadline = min(deadline, clock() + 3 * 60)
        sleep(45)
    return not post_claimed(actions)


def stale_ticket(actions, run_id, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + 35 * 60
    while clock() < deadline:
        for job in actions.jobs(POST, run_id):
            if job["name"] in {RETURN_JOB, HEARTBEAT_JOB} and job["status"] in {
                "in_progress",
                "completed",
            }:
                return False
        if post_claimed(actions):
            return True
        sleep(60)
    return True


if __name__ == "__main__":
    api = Actions(os.environ["GH_TOKEN"])
    if sys.argv[1:] == ["offer"]:
        release = needs_return(api)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"release={str(release).lower()}", file=output)
    elif sys.argv[1:] == ["expire"]:
        run = int(os.environ["GITHUB_RUN_ID"])
        if stale_ticket(api, run):
            # A real build and the pre-commit reservation live in other runs.
            subprocess.run(
                [
                    "gh",
                    "api",
                    "--method",
                    "POST",
                    "--silent",
                    f"repos/{ORG}/{POST}/actions/runs/{run}/cancel",
                ],
                check=True,
            )
    else:
        raise SystemExit("Expected offer or expire")
