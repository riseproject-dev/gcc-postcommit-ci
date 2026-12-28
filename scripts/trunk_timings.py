"""Show which test targets held up the matrix, including any runner wait."""

from collections import defaultdict
from datetime import datetime
import json
import os
import re
import subprocess


def jobs():
    repo = os.environ["GITHUB_REPOSITORY"]
    run = os.environ["GITHUB_RUN_ID"]
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    endpoint = f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs"
    page = 1
    while True:
        data = json.loads(
            subprocess.check_output(
                ["gh", "api", f"{endpoint}?per_page=100&page={page}"]
            )
        )
        yield from data["jobs"]
        if len(data["jobs"]) < 100:
            break
        page += 1


def minutes(start, end):
    return (
        datetime.fromisoformat(end) - datetime.fromisoformat(start)
    ).total_seconds() / 60


def timings(records):
    groups = defaultdict(list)
    for job in records:
        match = re.search(
            r"(?:^| / )(?:creg|cmreg-self-hosted(?:-uc)?) \(([\w, -]+)\) / (build|test|run-on-self-hosted|rerun-timeouts)$",
            job["name"],
        )
        if (
            match
            and job["conclusion"] not in (None, "skipped")
            and job["completed_at"]
            and job["started_at"]
        ):
            groups[match[1]].append(job)
    if not groups:
        return
    yield "### Target timings in minutes"
    start = min(j["created_at"] for group in groups.values() for j in group)
    finish = max(j["completed_at"] for group in groups.values() for j in group)
    yield f"From the first build request to the last target finish, {minutes(start, finish):.1f} minutes elapsed across {len(groups)} targets."
    yield "Elapsed includes the wait for a runner and handoff between jobs. The latest finish is first."
    yield ""
    yield "Target | Last job | Result | Runner wait | Testsuite | Elapsed"
    yield "---|---|---|---:|---:|---:"
    rows = []
    for target, group in groups.items():
        last = max(group, key=lambda j: j["completed_at"])
        start = min(j["created_at"] for j in group)
        wait = sum(minutes(j["created_at"], j["started_at"]) for j in group)
        suite = sum(
            minutes(s["started_at"], s["completed_at"])
            for j in group
            for s in j["steps"]
            if s["name"] == "Run Testsuite" and s["started_at"] and s["completed_at"]
        )
        elapsed = minutes(start, last["completed_at"])
        phase = last["name"].split(" / ")[-1]
        rows.append(
            (
                last["completed_at"],
                f"{target} | {phase} | {last['conclusion']} | {wait:.1f} | {suite:.1f} | {elapsed:.1f}",
            )
        )
    for _, row in sorted(rows, reverse=True):
        yield row


if __name__ == "__main__":
    print("\n".join(timings(jobs())))
