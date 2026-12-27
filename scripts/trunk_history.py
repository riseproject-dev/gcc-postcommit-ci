"""Find PASS → FAIL → PASS sequences in adjacent production baselines."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from html import escape, unescape
import json
import os
from pathlib import Path
import re

from trunk_changes import api
from trunk_regressions import read_outcomes
from trunk_sum_artifacts import EvidenceUnavailable, open_run_sums


@dataclass(frozen=True)
class Baseline:
    issue: int
    sha: str
    run: int
    verified: str


def baselines(repo, get):
    issues = get(
        f"repos/{repo}/issues?state=all&labels=valid-baseline&sort=created&direction=desc&per_page=12"
    )
    blocked = {"staging", "bisect", "invalid", "build-failure", "testsuite-failure"}
    for issue in reversed(issues):
        labels = {label["name"] for label in issue["labels"]}
        title = re.fullmatch(r"Testsuite Status ([a-f0-9]{40})", issue["title"])
        if (
            not title
            or "pull_request" in issue
            or "valid-baseline" not in labels
            or labels & blocked
        ):
            continue
        body = issue["body"] or ""
        runs = re.findall(
            rf"^Associated run is: https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)[ \t\r]*$",
            body,
            re.MULTILINE,
        )
        # A damaged baseline must break the sequence, never bridge two runs.
        verified = body.partition("\n# Summary")[0].partition(
            "\n## Results needing review"
        )[0]
        yield Baseline(
            issue["number"],
            title[1],
            int(runs[0]) if len(runs) == 1 else 0,
            verified if "new-regressions" in labels else "",
        )


def candidates(first, middle):
    """Use the published report only to bound downloads. Recheck all three sums."""
    text = middle.verified
    targets = set(
        re.findall(
            rf"\*\*<code>(gcc-[a-zA-Z0-9_.+-]+-multilib)</code>\*\* · <code>{first.sha[:12]}</code> → <code>{middle.sha[:12]}</code>",
            text,
        )
    )
    tools = set(re.findall(r"<code>(gcc|g\+\+|gfortran)</code>", text))
    names = {
        unescape(s)
        for s in re.findall(
            r"^- PASS → FAIL × .*<code>([^<]+)</code>\r?$", text, re.MULTILINE
        )
    }
    return targets, tools, names


def outcomes(repo, baseline, target, tools, names, load):
    prefix, mode = re.split(r"-(?=(?:non-)?multilib$)", target, maxsplit=1)
    name = f"{prefix}-{baseline.sha}-{mode}-sum-files"
    rows = {}
    with load(repo, baseline.run, name) as artifact:
        for tool in sorted(tools):
            with artifact.open_tool(tool) as lines:
                results, _ = read_outcomes(
                    lines, (), mode == "multilib", case_names=names
                )
            for (_, case), scopes in results.items():
                for (triple, board, driver), counts in scopes.items():
                    # Repeated subtests have no stable execution identity.
                    if triple and sum(counts.values()) == 1:
                        rows[(target, tool, triple, board, driver, case)] = next(
                            iter(counts)
                        )
        return rows, artifact.url


def history(repo, records, get=api, load=open_run_sums):
    @cache
    def trusted(run_id):
        run = get(f"repos/{repo}/actions/runs/{run_id}")
        return (
            (run.get("head_repository") or {}).get("full_name") == repo
            and run["head_branch"] == "main"
            and run["path"] == ".github/workflows/run-frequent.yaml"
            and run["event"] in ("schedule", "workflow_dispatch")
            and run["conclusion"] == "success"
        )

    groups = defaultdict(list)
    gaps = []
    seen = set()
    for first, middle, last in zip(records, records[1:], records[2:]):
        if not middle.verified:
            continue
        samples = (first, middle, last)
        issues = [b.issue for b in samples]
        targets, tools, names = candidates(first, middle)
        if (
            len({b.run for b in samples}) != 3
            or first.sha == middle.sha
            or not (targets and tools and names)
            or not all(b.run and trusted(b.run) for b in samples)
        ):
            gaps.append(f"Check the baseline chain around #{middle.issue}.")
            continue
        for target in sorted(targets):
            triples = []
            try:
                for sample in samples:
                    triples.append(outcomes(repo, sample, target, tools, names, load))
            except EvidenceUnavailable:
                gaps.append(
                    f"Could not verify {target} sums from #{sample.issue} (run {sample.run})."
                )
                continue
            (before, _), (during, _), (after, _) = triples
            failed = [key for key, status in during.items() if status == "FAIL"]
            if not failed or any(k not in before or k not in after for k in failed):
                gaps.append(
                    f"Missing or repeated subtests for {target} around #{middle.issue}."
                )
            for key, result in during.items():
                if (before.get(key), result, after.get(key)) != (
                    "PASS",
                    "FAIL",
                    "PASS",
                ):
                    continue
                signature = (key, tuple(b.run for b in samples))
                if signature in seen:
                    continue
                seen.add(signature)
                groups[key].append(
                    dict(
                        issues=issues,
                        revisions=[b.sha for b in samples],
                        same_gcc_retest=middle.sha == last.sha,
                        sums=[url for _, url in triples],
                    )
                )
    keys = ("target", "tool", "triple", "board", "driver", "case")
    return dict(
        baselines=[b.issue for b in records],
        gaps=gaps,
        cases=[dict(zip(keys, key), sequences=groups[key]) for key in sorted(groups)],
    )


def summary(repo, report):
    yield "### Tests that passed again after a failure"
    yield ""
    yield f"Found {len(report['cases'])} distinct PASS → FAIL → PASS cases in {len(report['baselines'])} recent baseline reports."
    yield "Check the toolchain and runner before attributing a reversal to test instability."
    for gap in report["gaps"]:
        yield f"- {gap}"
    for case in report["cases"][:30]:
        yield ""
        yield f"- {case['target']} · {case['tool']} · <code>{escape(case['case'])}</code>"
        yield f"  - <code>{escape(case['board'])}</code> · <code>{escape(case['driver'])}</code>"
        for sequence in case["sequences"]:
            links = [
                f"[{label} #{n}](https://github.com/{repo}/issues/{n})"
                for label, n in zip(("PASS", "FAIL", "PASS"), sequence["issues"])
            ]
            note = (
                "same GCC revision on retest"
                if sequence["same_gcc_retest"]
                else "GCC revision changed on retest"
            )
            yield "  - " + " → ".join(links) + f" ({note})"
    if len(report["cases"]) > 30:
        yield "\nThe full list is in the test-history artifact."


if __name__ == "__main__":
    repo = os.environ["GITHUB_REPOSITORY"]
    result = history(repo, list(baselines(repo, api)))
    Path("test-history.json").write_text(json.dumps(result, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
        print("\n".join(summary(repo, result)), file=output)
