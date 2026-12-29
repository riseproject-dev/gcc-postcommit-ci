"""Group matching GCC crashes without changing the verdict for any trunk build."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile
import zlib

from trunk_changes import api
from trunk_history import baselines
from trunk_sum_artifacts import _download, _find_artifacts, _member, EvidenceUnavailable


# Keep the input location, compiler file and function. The line of the GCC
# assertion can move between trunk revisions without changing the failure.
ICE = re.compile(
    r"(?:[./\w+-]+/)?([A-Za-z0-9_.+-]+):([0-9]+):[0-9]+: "
    r"internal compiler error: in ([A-Za-z0-9_:]+), at "
    r"(?:[./\w+-]+/)?([A-Za-z0-9_.+-]+):([0-9]+)"
)
KNOWN = {
    ("getaddrinfo.c", "2622", "propagate_controlled_uses", "ipa-prop.cc"): "ipa/130074"
}


@dataclass(frozen=True)
class Crash:
    key: tuple
    line: str
    artifact: int


def first_crash(lines, artifact):
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if "internal compiler error:" in line:
            if match := ICE.fullmatch(line):
                return Crash(match.groups()[:4], match[5], artifact)
            break
    return None


def read_log(repo, run, name):
    matches = _find_artifacts(f"repos/{repo}/actions/runs/{run}/artifacts", name)
    if len(matches) != 1 or matches[0]["size_in_bytes"] > 64 * 1024**2:
        return None
    artifact = matches[0]["id"]
    with _download(repo, artifact) as outer:
        member = _member(outer, name + ".zip")
        if member.file_size > 64 * 1024**2:
            return None
        with ZipFile(BytesIO(outer.read(member))) as inner:
            stderr = _member(inner, "build/" + name + "-stderr.log")
            if stderr.file_size > 32 * 1024**2:
                return None
            with inner.open(stderr) as stream:
                return first_crash(stream, artifact)


def marker(key):
    return "<!-- rise-build-ice " + " ".join(key) + " -->"


def previous(key, issues, sha):
    for item in issues:
        labels = {label["name"] for label in item["labels"]}
        if (
            "pull_request" not in item
            and item["user"]["login"] == "github-actions[bot]"
            and re.fullmatch(r"Testsuite Status [a-f0-9]{40}", item["title"])
            and not item["title"].endswith(sha)
            and "build-failure" in labels
            and not labels & {"staging", "bisect"}
            and marker(key) in (item["body"] or "").splitlines()
        ):
            return item["number"]
    return None


def describe(repo, run, sha, text, load=read_log, get=api):
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("invalid GCC revision")
    targets = re.findall(
        rf"(?m)^\|gcc-((?:linux|newlib)-[\w-]+-{sha}-(?:non-)?multilib)\|Check logs\|$",
        text,
    )

    def lookup(target):
        try:
            return load(repo, run, target + "-build-log")
        except (
            BadZipFile,
            EOFError,
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            EvidenceUnavailable,
            zlib.error,
        ) as exc:
            print(
                f"::warning::Build diagnostics unavailable for {target} ({type(exc).__name__})"
            )
            return None

    groups = defaultdict(list)
    targets = sorted(set(targets))
    with ThreadPoolExecutor(max_workers=3) as pool:
        for target, crash in zip(targets, pool.map(lookup, targets)):
            if crash:
                groups[crash.key].append((target.replace(f"-{sha}", ""), crash))

    lines = [
        "## Trunk build incomplete",
        "",
        "**This revision cannot serve as a baseline.**",
    ]
    try:
        latest = next((b for b in reversed(list(baselines(repo, get))) if b.run), None)
        if latest:
            lines.append(
                f"Last valid baseline · #{latest.issue} (<code>{latest.sha[:12]}</code>)."
            )
    except Exception as exc:
        print(f"::warning::Baseline lookup unavailable ({type(exc).__name__})")
    if not groups:
        return "\n".join(lines)
    try:
        history = get(
            f"repos/{repo}/issues?state=all&labels=build-failure&sort=created&direction=desc&per_page=30"
        )
    except Exception as exc:
        print(f"::warning::Build history unavailable ({type(exc).__name__})")
        history = []

    for key, items in groups.items():
        source, location, function, compiler = key
        numbers = ", ".join(sorted({item.line for _, item in items}))
        builds = "build" if len(items) == 1 else "builds"
        lines += [
            "",
            marker(key),
            f"**GCC ICE in <code>{function}</code>** · {len(items)} {builds}",
            "",
            f"Input <code>{source}:{location}</code> · GCC <code>{compiler}:{numbers}</code>",
        ]
        if bug := KNOWN.get(key):
            lines.append(
                f"· [GCC PR {bug}](https://gcc.gnu.org/bugzilla/show_bug.cgi?id={bug.split('/')[1]})"
            )
        if earlier := previous(key, history, sha):
            lines.append(f"· Previous matching diagnostic in #{earlier}")
        lines.append("")
        for target, item in items:
            url = f"https://github.com/{repo}/actions/runs/{run}/artifacts/{item.artifact}"
            lines.append(f"- [{target} build log]({url})")
    return "\n".join(lines)


def main():
    root = Path.cwd()
    if "build-failure" not in (root / "labels.txt").read_text().strip().split(","):
        return
    path = root / "issue.md"
    body = path.read_text()
    header = describe(
        os.environ["GITHUB_REPOSITORY"],
        int(os.environ["GITHUB_RUN_ID"]),
        os.environ["REPORT_SHA"],
        body,
    )
    temp = path.with_suffix(".ice.tmp")
    temp.write_text(header + "\n\n" + body)
    temp.replace(path)


if __name__ == "__main__":
    main()
