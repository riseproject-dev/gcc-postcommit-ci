#!/usr/bin/python3
"""Ask the trusted host to serve one post-commit job during this reservation."""

import json
import os
import socket


if __name__ == "__main__":
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect("/run/rise-reverse-03/broker.sock")
        request = [
            int(os.environ["GITHUB_RUN_ID"]),
            int(os.environ["GITHUB_RUN_ATTEMPT"]),
            os.environ["GH_TOKEN"],
        ]
        sock.sendall(json.dumps(request).encode() + b"\n")
        with sock.makefile("rb") as stream:
            reply = stream.readline(512)
    if not reply.startswith((b"SKIP ", b"RETURN ")):
        raise SystemExit("The post-commit loan service did not confirm the return")
    print(reply.decode().strip())
