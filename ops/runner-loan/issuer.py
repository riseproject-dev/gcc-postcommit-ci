"""Issue only a one-job pre-commit registration for the verified reservation on 01."""

import json
import sys

from queues import Actions, PRE, PRE_LABEL, PRE_RUNNER, check_queues, owns_reservation

sys.path.insert(0, "/usr/local/lib/rise-precommit-jit")


RUNNERS = "/repos/riseproject-dev/gcc-precommit-ci/actions/runners"


def decide(request):
    import replenish  # Installed from the pre-commit repository on the signing host.

    token = replenish.installation_token()
    actions = Actions(token)
    op = request["op"]
    if op == "offer":
        if not owns_reservation(actions, int(request["run"]), int(request["attempt"])):
            return {
                "state": "skip",
                "reason": "01 does not own this post-commit reservation",
            }
        eligible, reason = check_queues(actions)
        if not eligible:
            return {"state": "skip", "reason": reason}
        registrations = list(actions.pages(PRE, "actions/runners", "runners"))
        previous = [r for r in registrations if r["name"] == PRE_RUNNER]
        if previous:
            if len(previous) != 1:
                raise ValueError("Ambiguous 01 registration")
            old = previous[0]
            if (
                old["busy"]
                or old["status"] != "offline"
                or PRE_RUNNER not in {v["name"].lower() for v in old["labels"]}
            ):
                return {
                    "state": "skip",
                    "reason": "01 already has a pre-commit registration",
                }
            # The authenticated 01 dispatcher holds the launch lock and checked
            # that its user unit is stopped. Recover a lost JIT response or reboot.
            replenish.api(
                "DELETE", f"{RUNNERS}/{int(old['id'])}", token, missing_ok=True
            )
        pool = [
            r
            for r in registrations
            if r["status"] == "online"
            and PRE_LABEL in {v["name"].lower() for v in r["labels"]}
        ]
        if not pool or any(not r["busy"] for r in pool):
            return {
                "state": "skip",
                "reason": "pre-commit has not exhausted its online workers",
            }
        reply = replenish.api(
            "POST",
            RUNNERS + "/generate-jitconfig",
            token,
            {
                "name": PRE_RUNNER,
                "runner_group_id": 1,
                "labels": ["self-hosted", "Linux", "X64", PRE_LABEL, PRE_RUNNER],
                "work_folder": "/srv/work",
            },
        )
        return {
            "state": "lease",
            "id": reply["runner"]["id"],
            "config": reply["encoded_jit_config"],
        }

    if op not in ("status", "fence", "retire"):
        raise ValueError("Unknown request")
    runner_id = int(request["id"])
    path = f"{RUNNERS}/{runner_id}"
    runner = replenish.api("GET", path, token, missing_ok=True)
    if runner is None:
        return {"state": "retired"}
    labels = {v["name"].lower() for v in runner["labels"]}
    if runner["name"] != PRE_RUNNER or PRE_RUNNER not in labels:
        raise ValueError("The runner identity differs from the 01 loan")
    if runner["busy"]:
        return {"state": "busy"}
    if op == "fence" and PRE_LABEL in labels:
        # Withdrawing this routing label preserves any already assigned job.
        replenish.api("DELETE", f"{path}/labels/{PRE_LABEL}", token)
        return {"state": "fenced"}
    if op == "retire" and runner["status"] == "offline" and PRE_LABEL not in labels:
        replenish.api("DELETE", path, token)
        return {"state": "retired"}
    return {"state": runner["status"] if PRE_LABEL in labels else "fenced"}


def main():
    # The local lease service supplies one bounded request on the Unix socket.
    request = sys.stdin.buffer.readline(512)
    if not request.endswith(b"\n"):
        raise ValueError("Incomplete issuer request")
    try:
        response = decide(json.loads(request))
    except Exception as error:
        # Never include opaque GitHub or runner responses in a service log.
        print(type(error).__name__, file=sys.stderr)
        response = {"state": "error"}
    print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
