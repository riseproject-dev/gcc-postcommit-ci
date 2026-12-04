"""Check actual self-hosted jobs before reserving GCC host 01."""

import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORG = "riseproject-dev"
POST = "gcc-postcommit-ci"
PRE = "gcc-precommit-ci"
POST_RUNNER = "rise-gcc-ci-01"
PRE_RUNNER = "rise-precommit-regression-01"
POST_LABEL = "rise-gcc-ci"
PRE_LABEL = "rise-precommit-regression-07"
WORKFLOW = ".github/workflows/lend-runner-01.yaml"
LOAN_JOB = "Reserve 01 for one pre-commit job"
CHECK_STATES = ("in_progress", "queued", "waiting", "pending", "requested")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Actions:
    def __init__(self, token):
        self.token = token
        self.opener = build_opener(NoRedirect)

    def get(self, repo, path, **query):
        if repo not in (POST, PRE):
            raise ValueError("Unexpected repository")
        url = f"https://api.github.com/repos/{ORG}/{repo}/{path}"
        if query:
            url += "?" + urlencode(query)
        request = Request(
            url,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "User-Agent": "RISE-GCC-runner-loan",
            },
        )
        with self.opener.open(request, timeout=25) as response:
            return json.load(response)

    def pages(self, repo, path, key, **query):
        page = 1
        while True:
            data = self.get(repo, path, page=page, per_page=100, **query)
            if key == "workflow_runs" and data["total_count"] > 1000:
                raise RuntimeError("Active run search exceeds GitHub's result limit")
            yield from data[key]
            if len(data[key]) < 100:
                return
            page += 1

    def active_runs(self, repo):
        found = set()
        for state in CHECK_STATES:
            for run in self.pages(repo, "actions/runs", "workflow_runs", status=state):
                if run["id"] not in found:
                    found.add(run["id"])
                    yield run

    def jobs(self, repo, run_id):
        return self.pages(repo, f"actions/runs/{run_id}/jobs", "jobs", filter="latest")

    def guarded_revision(self, sha):
        # The slot client and all native build guards ship in the same commit.
        try:
            self.get(POST, "contents/ops/runner-loan/client.py", ref=sha)
        except HTTPError as error:
            if error.code == 404:
                return False
            raise
        return True


def routing_labels(job):
    return {label.lower() for label in job["labels"]}


def check_queues(actions):
    """Return a decision and its reason."""
    revisions = set()
    for run in actions.active_runs(POST):
        if run["path"].split("@", 1)[0] == WORKFLOW:
            continue
        revisions.add(run["head_sha"])
        for job in actions.jobs(POST, run["id"]):
            if job["status"] == "in_progress" and job["runner_name"] == POST_RUNNER:
                return False, f"01 is executing post-commit job {job['id']}"
            if job["status"] == "queued" and {
                "self-hosted",
                POST_LABEL,
            } <= routing_labels(job):
                return False, f"post-commit job {job['id']} is waiting"

    # Old workflow revisions lack the wait step that protects a borrowed build
    # if its enclosing GitHub reservation is cancelled.
    for sha in revisions:
        if not actions.guarded_revision(sha):
            return False, f"post-commit revision {sha[:12]} is still draining"

    offered = {"self-hosted", "linux", "x64", PRE_LABEL, PRE_RUNNER}
    for run in actions.active_runs(PRE):
        for job in actions.jobs(PRE, run["id"]):
            labels = routing_labels(job)
            if (
                job["status"] == "queued"
                and {"self-hosted", PRE_LABEL} <= labels <= offered
            ):
                return True, f"pre-commit job {job['id']} is waiting"
    return False, "no pre-commit build is waiting"


def owns_reservation(actions, run_id, attempt):
    run = actions.get(POST, f"actions/runs/{run_id}")
    if (
        run["path"].split("@", 1)[0] != WORKFLOW
        or run["head_branch"] != "main"
        or run["event"] not in ("workflow_dispatch", "schedule")
        or run["status"] != "in_progress"
        or run["run_attempt"] != attempt
    ):
        return False
    return any(
        job["status"] == "in_progress"
        and job["name"] == LOAN_JOB
        and job["runner_name"] == POST_RUNNER
        for job in actions.jobs(POST, run_id)
    )


if __name__ == "__main__":
    eligible, reason = check_queues(Actions(os.environ["GH_TOKEN"]))
    print(reason)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"eligible={str(eligible).lower()}", file=output)
