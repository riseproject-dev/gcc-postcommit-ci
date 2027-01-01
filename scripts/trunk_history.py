"""Follow confirmed regressions on the next and newest production baselines."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from html import escape, unescape
import json
import os
from pathlib import Path
import re

from trunk_regressions import read_outcomes
from trunk_sum_artifacts import EvidenceUnavailable, api_json, open_run_sums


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


def history(repo, records, get=api_json, load=open_run_sums):
    gaps = []

    @cache
    def trusted(run_id):
        try:
            run = get(f"repos/{repo}/actions/runs/{run_id}")
        except EvidenceUnavailable:
            gaps.append(f"Could not verify run {run_id}.")
            return False
        return (
            (run.get("head_repository") or {}).get("full_name") == repo
            and run["head_branch"] == "main"
            and run["path"] == ".github/workflows/run-frequent.yaml"
            and run["event"] in ("schedule", "workflow_dispatch")
            and run["conclusion"] == "success"
        )

    # Load a given target at most once per run, even if several reports
    # name it. Keep the case filter local to each transition below.
    wanted = defaultdict(set)
    tools_by_target = defaultdict(set)
    transitions = [
        (first, middle, last, candidates(first, middle))
        for first, middle, last in zip(records, records[1:], records[2:])
        if middle.verified
    ]
    for _, _, _, (targets, tools, names) in transitions:
        for target in targets:
            wanted[target].update(names)
            tools_by_target[target].update(tools)

    @cache
    def read(sample, target):
        try:
            return outcomes(
                repo, sample, target, tools_by_target[target], wanted[target], load
            )
        except EvidenceUnavailable:
            gaps.append(
                f"Could not verify {target} sums from #{sample.issue} (run {sample.run})."
            )
            return {}, None

    recovered = defaultdict(list)
    repeated = defaultdict(list)
    seen = set()
    for first, middle, last, (targets, tools, names) in transitions:
        samples = (first, middle, last)
        issues = [b.issue for b in samples]
        if (
            len({b.run for b in samples}) != 3
            or first.sha == middle.sha
            or not (targets and tools and names)
            or not all(b.run and trusted(b.run) for b in samples)
        ):
            gaps.append(f"Check the baseline chain around #{middle.issue}.")
            continue
        for target in sorted(targets):
            triples = [read(sample, target) for sample in samples]
            if any(url is None for _, url in triples):
                continue
            (before, _), (during, _), (after, _) = triples
            failed = [
                key
                for key, status in during.items()
                if status == "FAIL" and key[1] in tools and key[-1] in names
            ]
            if not failed or any(
                k not in before or after.get(k) not in ("PASS", "FAIL") for k in failed
            ):
                gaps.append(
                    f"Missing, repeated or inconclusive subtests for {target} around #{middle.issue}."
                )
            for key in failed:
                if before.get(key) != "PASS" or after.get(key) not in ("PASS", "FAIL"):
                    continue
                signature = (key, tuple(b.run for b in samples))
                if signature in seen:
                    continue
                seen.add(signature)
                bucket = recovered if after[key] == "PASS" else repeated
                bucket[key].append(
                    dict(
                        issues=issues,
                        revisions=[b.sha for b in samples],
                        same_gcc_retest=middle.sha == last.sha,
                        sums=[url for _, url in triples],
                    )
                )
    keys = ("target", "tool", "triple", "board", "driver", "case")

    def entries(bucket):
        for key in sorted(bucket):
            # This is an independent observation. It says nothing about
            # unobserved runs between the immediate retest and this one.
            newest = records[-1]
            rows, url = {}, None
            if (
                newest.run
                and trusted(newest.run)
                and sum(b.run == newest.run for b in records) == 1
            ):
                rows, url = read(newest, key[0])
            status = rows.get(key)
            yield dict(
                zip(keys, key),
                sequences=bucket[key],
                latest=dict(
                    issue=newest.issue,
                    revision=newest.sha,
                    sums=url,
                    outcome=status if status in ("PASS", "FAIL") else "unknown",
                ),
            )

    return dict(
        baselines=[b.issue for b in records],
        gaps=gaps,
        cases=list(entries(recovered)),
        repeated_failures=list(entries(repeated)),
    )


def summary(repo, report):
    def link(label, number):
        return f"[{label} #{number}](https://github.com/{repo}/issues/{number})"

    yield "### Trunk regression retests"
    yield ""
    yield f"Compared {len(report['baselines'])} recent baseline reports. The latest observation is independent of the next-run retest."
    yield "Check the toolchain and runner before attributing a reversal to test instability."
    for gap in report["gaps"]:
        yield f"- {gap}"
    for outcome, cases in (
        ("FAIL", report["repeated_failures"]),
        ("PASS", report["cases"]),
    ):
        yield ""
        yield f"#### PASS → FAIL → {outcome} ({len(cases)})"
        for case in cases[:30]:
            latest = case["latest"]
            yield ""
            yield f"- {case['target']} · {case['tool']} · <code>{escape(case['case'])}</code>"
            yield f"  - <code>{escape(case['board'])}</code> · <code>{escape(case['driver'])}</code>"
            for sequence in case["sequences"]:
                links = [
                    link(label, n)
                    for label, n in zip(("PASS", "FAIL", outcome), sequence["issues"])
                ]
                note = (
                    "same GCC revision on retest"
                    if sequence["same_gcc_retest"]
                    else "GCC revision changed on retest"
                )
                yield "  - " + " → ".join(links) + f" ({note})"
            yield "  - Latest observation " + link(latest["outcome"], latest["issue"])
        if len(cases) > 30:
            yield "\nThe full list is in the test-history artifact."


if __name__ == "__main__":
    repo = os.environ["GITHUB_REPOSITORY"]
    result = history(repo, list(baselines(repo, api_json)))
    Path("test-history.json").write_text(json.dumps(result, indent=2) + "\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
        print("\n".join(summary(repo, result)), file=output)
