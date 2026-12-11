"""Run the separately enrolled post-commit listener once on host 03."""

import fcntl
import json
from pathlib import Path
import select
import socket
import subprocess
import sys

from queues import Actions
from reverse import admission, reservation


LOCK = Path("/run/rise-reverse-03/slot.lock")
RUNNER = Path("/var/lib/rise-gcc-ci/postcommit-loan-03")


def serve(sock):
    sock.settimeout(5)
    with sock.makefile("rb") as stream:
        message = stream.readline(4096)
    if not message.endswith(b"\n"):
        raise ValueError("Incomplete loan request")
    run, attempt, token = json.loads(message)
    if type(run) is not int or type(attempt) is not int or not isinstance(token, str):
        raise ValueError("Invalid loan request")
    api = Actions(token)
    with LOCK.open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "SKIP physical slot is occupied"
        if not reservation(api, run, attempt):
            return "SKIP 03 does not own this reservation"
        ok, reason = admission(api)
        if not ok:
            return "SKIP " + reason
        poll = select.poll()
        poll.register(sock, select.POLLHUP | select.POLLERR | select.POLLRDHUP)
        if poll.poll(0) or not reservation(api, run, attempt):
            return "SKIP reservation ended before launch"
        # The child also holds the physical lock if the broker exits first.
        # The pre-commit token stays in the broker. No token enters the listener.
        subprocess.run(
            [str(RUNNER / "run.sh"), "--once"],
            cwd=RUNNER,
            stdin=subprocess.DEVNULL,
            stdout=sys.stderr,
            stderr=sys.stderr,
            pass_fds=(lock.fileno(),),
            check=True,
        )
    return "RETURN post-commit listener exited"


if __name__ == "__main__":
    with socket.socket(fileno=0) as connection:
        try:
            reply = serve(connection)
        except Exception as error:
            print(type(error).__name__, file=sys.stderr, flush=True)
            reply = "ERROR could not serve the post-commit reservation"
        try:
            connection.sendall((reply + "\n").encode())
        except BrokenPipeError:
            pass
