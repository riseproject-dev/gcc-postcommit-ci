"""Decide if scheduled trunk has anything new to test since the last complete run."""

import json
import os
import re
import subprocess

GCC = "repos/gcc-mirror/gcc"
SOURCES = "gcc-sources-"
# The compare API returns at most this many files.
MAX_FILES = 300
# These paths do not change what a trunk run builds or tests.
UNTESTED_PATHS = {"README.md", "dashboard", "docs", "ops"}


def api(path):
    return json.loads(
        subprocess.run(
            ["gh", "api", path], stdout=subprocess.PIPE, check=True, timeout=120
        ).stdout
    )


def is_bookkeeping(path):
    """The daily bump updates gcc/DATESTAMP and the ChangeLog files."""
    return path == "gcc/DATESTAMP" or path.split("/")[-1] == "ChangeLog"


def last_tested(repo):
    """Return (GCC hash, CI commit) of the newest successful scheduled run.

    A skipped run is also successful, but it has no source artifact.
    """
    runs = api(
        f"repos/{repo}/actions/workflows/run-frequent.yaml/runs"
        "?event=schedule&branch=main&status=success&per_page=30"
    )["workflow_runs"]
    for run in runs:
        artifacts = api(
            f"repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100"
        )["artifacts"]
        for artifact in artifacts:
            gcc_hash = artifact["name"].removeprefix(SOURCES)
            if artifact["name"].startswith(SOURCES) and re.fullmatch(
                "[0-9a-f]{40}", gcc_hash
            ):
                return gcc_hash, run["head_sha"]
    return None


def ci_inputs(repo, commit):
    """Return the top-level entries that affect a run, such as the toolchain pin."""
    tree = api(f"repos/{repo}/git/trees/{commit}")["tree"]
    return {e["path"]: e["sha"] for e in tree if e["path"] not in UNTESTED_PATHS}


def skip_reason(repo, commit):
    """Return why this run can be skipped, or None if it has to run."""
    tested = last_tested(repo)
    if tested is None:
        return None
    gcc_hash, ci_commit = tested
    if ci_inputs(repo, ci_commit) != ci_inputs(repo, commit):
        return None
    diff = api(f"{GCC}/compare/{gcc_hash}...master")
    if diff["status"] == "identical":
        return f"GCC {gcc_hash} is already tested."
    files = diff["files"]
    if diff["status"] != "ahead" or not files or len(files) >= MAX_FILES:
        return None
    paths = [f["filename"] for f in files]
    paths += [f["previous_filename"] for f in files if "previous_filename" in f]
    if all(map(is_bookkeeping, paths)):
        return f"Only DATESTAMP and ChangeLog files changed since GCC {gcc_hash}."
    return None


def main():
    try:
        reason = skip_reason(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        # Missing a trunk change is worse than a redundant run.
        print(f"::warning::Cannot check for trunk changes, so run anyway: {exc}")
        reason = None
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"skip={'true' if reason else 'false'}\n")
    message = f"Skipped: {reason}" if reason else "Trunk needs a full run."
    print(message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(message + "\n")


if __name__ == "__main__":
    main()
