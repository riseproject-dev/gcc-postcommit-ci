"""Hold the post-commit reservation while its isolated pre-commit worker runs."""

import fcntl
import json
import os
import select
import socket
import subprocess
import sys
import time

from client import RUNTIME
from queues import PRE_RUNNER

LAUNCHER = "/usr/local/lib/rise-precommit-jit/replenish.py"
UNIT = "rise-precommit-pilot.service"
CONTAINER = "rise-precommit-01-pilot"


def call_issuer(**request):
    with socket.socket(socket.AF_UNIX) as issuer:
        issuer.settimeout(120)
        issuer.connect("/run/rise-gcc-loan-issuer.sock")
        issuer.sendall((json.dumps(request) + "\n").encode())
        with issuer.makefile("rb") as stream:
            response = stream.readline(128 * 1024)
    if not response.endswith(b"\n"):
        raise RuntimeError("The issuer did not return a complete reply")
    result = json.loads(response)
    if result["state"] == "error":
        raise RuntimeError("The issuer could not confirm the request")
    return result


def unit_state():
    state = subprocess.check_output(
        ["systemctl", "--user", "show", UNIT, "-p", "LoadState", "-p", "ActiveState"],
        text=True,
    )
    values = dict(line.split("=", 1) for line in state.splitlines())
    if values["LoadState"] != "loaded":
        raise RuntimeError("Isolated worker unit is missing")
    return values["ActiveState"]


def local_job_running():
    # The container is running one listener. Inspect only process names.
    p = subprocess.run(
        ["podman", "top", CONTAINER, "comm"], capture_output=True, text=True, timeout=15
    )
    if p.returncode:
        raise RuntimeError("Cannot inspect the worker container")
    return "Runner.Worker" in {line.strip() for line in p.stdout.splitlines()}


def disconnected():
    poll = select.poll()
    poll.register(0, select.POLLHUP | select.POLLERR | select.POLLRDHUP)
    return bool(poll.poll(0))


def log(message):
    print(message, file=sys.stderr, flush=True)


def monitor(runner_id):
    started = time.monotonic()
    fenced = None
    observed_job = False
    while unit_state() not in ("inactive", "failed"):
        try:
            if not observed_job:
                state = call_issuer(op="status", id=runner_id)["state"]
                if state == "busy" or local_job_running():
                    observed_job = True
                    log(f"Pre-commit runner {runner_id} accepted a job")
                elif fenced is None and (
                    time.monotonic() - started >= 180 or disconnected()
                ):
                    state = call_issuer(op="fence", id=runner_id)["state"]
                    if state == "busy":
                        observed_job = True
                    elif state == "fenced":
                        fenced = time.monotonic()
                elif (
                    fenced is not None
                    and time.monotonic() - fenced >= 90
                    and state == "fenced"
                    and not local_job_running()
                ):
                    # No new eligible assignment for longer than the GitHub
                    # pickup interval. An assigned job is always left running.
                    subprocess.run(
                        ["systemctl", "--user", "stop", UNIT], check=True, timeout=970
                    )
        except (subprocess.SubprocessError, RuntimeError, OSError, ValueError) as error:
            log(f"Worker observation will retry ({type(error).__name__})")
        time.sleep(20)
    try:
        call_issuer(op="fence", id=runner_id)
        call_issuer(op="retire", id=runner_id)
    except (subprocess.SubprocessError, RuntimeError, OSError, ValueError) as error:
        log(f"Registration cleanup needs a retry ({type(error).__name__})")
    if unit_state() == "failed":
        raise RuntimeError("Isolated worker exited with a service failure")
    return f"RETURN {PRE_RUNNER} registration {runner_id}, assigned job observed={observed_job}"


def lend(run_id, attempt):
    with (RUNTIME / "dispatch.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if disconnected() or unit_state() not in ("inactive", "failed"):
            return "SKIP reservation ended or worker already active"
        result = call_issuer(op="offer", run=run_id, attempt=attempt)
        if result["state"] == "skip":
            return "SKIP " + result["reason"]
        if result["state"] != "lease":
            raise RuntimeError("Unexpected issuer reply")
        runner_id = int(result["id"])
        log(f"Reservation {run_id}/{attempt} received pre-commit runner {runner_id}")
        try:
            if disconnected():
                call_issuer(op="fence", id=runner_id)
                call_issuer(op="retire", id=runner_id)
                return "SKIP reservation ended before worker start"
            subprocess.run(
                ["/usr/bin/python3", LAUNCHER, "--stdin"],
                input=result.pop("config") + "\n",
                text=True,
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=100,
            )
        except Exception:
            call_issuer(op="fence", id=runner_id)
            call_issuer(op="retire", id=runner_id)
            raise
        return monitor(runner_id)


def main():
    runtime = f"/run/user/{os.getuid()}"
    os.environ.update(
        XDG_RUNTIME_DIR=runtime, DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus"
    )
    msg = sys.stdin.buffer.readline(100).split()
    if len(msg) != 3 or msg[0] != b"lend" or not all(v.isdigit() for v in msg[1:]):
        raise ValueError("Invalid reservation request")
    try:
        response = lend(int(msg[1]), int(msg[2]))
        log(response)
    except Exception as error:
        log(f"Loan failed ({type(error).__name__})")
        response = "ERROR host could not complete the loan"
    try:
        print(response, flush=True)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
