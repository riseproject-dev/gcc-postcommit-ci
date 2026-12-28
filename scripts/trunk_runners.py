"""Select at most two extra Linux builds for the four-runner trunk pool."""

import json
import os
import re

GC = ["rv32gc-ilp32d", "rv64gc-lp64d"]
BITMANIP = ["rv32gc_zba_zbb_zbc_zbs-ilp32d", "rv64gc_zba_zbb_zbc_zbs-lp64d"]


def targets(env):
    event = env["GITHUB_EVENT_NAME"]
    workflow = env["GITHUB_WORKFLOW"]
    if (
        event == "schedule"
        and workflow == "Run-Frequent"
        and env["GITHUB_REF"] == "refs/heads/main"
    ):
        scope = "trunk"
    elif (
        event == "pull_request"
        and workflow == "Staging"
        and env.get("PR_REPOSITORY") == env["GITHUB_REPOSITORY"]
        and re.fullmatch("[0-9a-f]{40}", env.get("PR_REVISION", ""))
    ):
        scope = env["PR_REVISION"]
    else:
        return []

    # Never stack the two experiments on the same pool.
    if env.get("RISE_LINUX_BITMANIP") == scope:
        return BITMANIP
    selection = env.get("RISE_LINUX_GC_PILOT")
    if selection == f"{scope}:both":
        return GC
    return [target for target in GC if selection == f"{scope}:{target}"]


if __name__ == "__main__":
    selected = targets(os.environ)
    print("Extra Linux builds on RISE:", ", ".join(selected) or "none")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("targets=" + json.dumps(selected), file=output)
