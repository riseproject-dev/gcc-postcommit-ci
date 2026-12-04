#!/usr/bin/python3
"""Wait for the physical slot or ask its trusted host service to lend it."""

import fcntl
from pathlib import Path
import socket
import sys

RUNTIME = Path("/run/rise-runner-loan")
SOCKET = "/run/rise-gcc-loan-01.sock"


def wait_for_slot():
    # The dispatcher protects launch and recovery. The Podman unit holds the
    # second lock even if the dispatcher or the enclosing GitHub job disappears.
    with (RUNTIME / "dispatch.lock").open("rb") as dispatch:
        fcntl.flock(dispatch, fcntl.LOCK_SH)
        with (RUNTIME / "worker.lock").open("rb") as worker:
            fcntl.flock(worker, fcntl.LOCK_SH)


def main():
    if sys.argv[1:] == ["wait"]:
        wait_for_slot()
        return
    if (
        len(sys.argv) != 4
        or sys.argv[1] != "lend"
        or not all(x.isdecimal() for x in sys.argv[2:])
    ):
        raise SystemExit("Expected wait or lend RUN_ID ATTEMPT")
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(SOCKET)
        client.sendall((" ".join(sys.argv[1:]) + "\n").encode())
        with client.makefile("rb") as stream:
            message = stream.readline(1024).decode().strip()
    print(message or "Loan service disconnected")
    if not message.startswith(("SKIP ", "RETURN ")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
