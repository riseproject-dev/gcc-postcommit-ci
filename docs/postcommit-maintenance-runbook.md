# Post-Commit Maintenance Runbook

This runbook captures the human triage work that accompanies the automated
RISE GCC post-commit service. The workflows create status issues and artifacts;
they do not replace maintainer investigation or upstream bug reporting.

## Daily Queue

Start with the open
[`new-regressions` queue](https://github.com/riseproject-dev/gcc-postcommit-ci/issues?q=is%3Aissue+is%3Aopen+label%3Anew-regressions),
then review open issues labelled `unmatched-failures`, `build-failure`, `testsuite-failure`, or
`resolved-regressions`. Check the latest trunk report's **Results needing
review** section for new tests and gaps in baseline evidence.

Each `Testsuite Status <gcc-hash>` issue must link to its Actions run. Use the
run's `*-current-logs`, `*-previous-logs`, report, summary, and build-log
artifacts when reproducing a result. Artifacts are retained for a limited time,
so preserve the relevant excerpt in the upstream bug before it expires.

For trunk, `new-regressions` means that at least one newly observed testsuite
failure has a matching prior PASS in the original DejaGnu summaries. The issue
links the two artifacts and lists the language, board configuration, compiler
options and subtest. The comparison uses each target's own prior GCC revision.
A timeout counts as an observed PASS → FAIL transition when the evidence
matches. Reproducing it helps distinguish a compiler defect from runner or
simulator variability.

`unmatched-failures` highlights newly observed FAILs in a current raw sum
when the paired sum has no outcome for the same board, driver and subtest.
For a newly added test, run it on the previous compiler with the same flags,
emulator and CPU options. Check that the wrapper enables the ISA extensions
requested by the executable. Missing artifacts stay in **Results needing
review**. The label alone does not invalidate a baseline.

Use the unresolved table to track failures already present in the baseline.
First observations, unexpected passes, and candidates with missing or ambiguous
artifacts remain visible for review. Missing builds and testsuite results have
their own labels and can coexist with verified regressions on another target.
The per-revision status issues continue to serve as the dashboard history and
as baseline records for pre-commit.

### Skipped scheduled runs

A scheduled `Run-Frequent` run stops after `trunk-changes` when trunk has
nothing new since the last successful scheduled run: either the same GCC
revision, or only `gcc/DATESTAMP` and `ChangeLog` updates. It creates no status
issue. The job summary gives the reason and the tested revision. A change to
the toolchain pin, workflows, scripts, configure scripts or allowlists still
starts a full run, and so does an error in the check. Re-run a skipped run to
test it anyway. Manual runs, Staging and bisects are never skipped.

### Repeated compiler crashes during builds

For a trunk build failure, start with the build logs linked at the top of the
report. The summary groups the first GCC ICE from each failed target by input
file and line, GCC function and compiler source file. The assertion line can
move between revisions. Check the previous matching report and any linked GCC
bug before contacting upstream. A matching diagnostic is a lead for triage.

If a log is missing or ambiguous, the original failure remains in the table.
Each revision keeps its own report. Failed builds remain ineligible as
baselines, and test regressions on the other targets still need review.

## New Regression Triage

1. Re-run or reproduce the failure on current GCC trunk. Do not report a bug
   solely from an old status issue.
2. Confirm the target, libc, ABI, multilib mode, simulator, GCC hash, and exact
   command line. Record whether the failure is deterministic.
3. Classify the failure:
   - For a scan-dump mismatch, first determine whether the test expectation
     needs updating or code generation changed incorrectly.
   - For `test for excess errors`, inspect the full testsuite log for the first
     compiler or assembler diagnostic; the summary line is not the root cause.
   - For an abort or runtime crash, build the compiler locally and debug the
     failing command under GDB when a smaller reproducer is not available.
   - For a GCC internal compiler error, reproduce with `-freport-bug` and attach
     the generated preprocessed source and environment details.
4. Minimize the reproducer where practical and search
   [GCC Bugzilla](https://gcc.gnu.org/bugzilla/) before filing a new bug.
5. Link the upstream bug from the RISE status issue. Keep the issue open while
   the regression remains on trunk.

Do not add a deterministic compiler regression to an allowlist merely to make
the dashboard green.

## Resolved Regressions

For each `resolved-regressions` entry, search the RISE issue history using the
exact testsuite failure text. Close the earliest originating status issue only
after confirming the failure no longer exists and that the issue does not
contain another unresolved regression. Add the fixing commit or upstream bug
link when known. Close the current issue when it has no remaining actionable
failure.

## Infrastructure Failures

Treat clone timeouts, artifact expiry, runner loss, disk exhaustion, simulator
timeouts, and service rate limits separately from compiler regressions. Check
the complete workflow logs before retrying. Repeated infrastructure failures
need an issue with the runner label, run URL, frequency, and owner; they must not
silently become a compiler allowlist entry.

Self-hosted jobs are allowed to erase their GitHub Actions workspace. They must
therefore run only on ephemeral or dedicated RISE runners carrying all of these
labels: `self-hosted`, `linux`, `x64`, and `rise-gcc-ci` (plus `ping` for the
Patchwork polling runner). Never attach the generic label set to a shared
organization runner.

## Linux timing trials

Set `RISE_LINUX_GC_PILOT` to the full head SHA of a reviewed same-repository
PR followed by `:rv64gc-lp64d`, `:rv32gc-ilp32d` or `:both`. Start Staging
for that revision and remove the variable once the runner selection step
has completed. A SHA applies only to that PR revision.

After review, a maintainer can opt scheduled main builds into the same
selection by replacing the SHA with `trunk`, for example `trunk:rv64gc-lp64d`.
Clear the variable to return to the default on the next run. An active
Bitmanip selection takes precedence, keeping at most two extra builds on RISE.

Compare the Staging job summary with the matching GCC baseline. Check all
twelve sum archives, board coverage and timeouts. Include time waiting for
the pool when comparing the last target in each run.

By default the four multilib builds run on the RISE pool and all eight
non-multilib builds start on GitHub-hosted workers. To measure Linux RV32 and
RV64 Bitmanip on the RISE pool, set the repository variable
`RISE_LINUX_BITMANIP` to the full head SHA of a same-repository pull request
before starting Staging. Remove it after the trial. Each selected target
builds and tests in one workspace and keeps its non-multilib artifact names.

Compare the time from source preparation to the last target, including queue
time for all six self-hosted jobs. Check all twelve sum archives and the
multilib wait times. A faster individual test can still delay the matrix.
Only the explicit value `trunk` selects the same two targets for scheduled
main builds. Unset the variable to restore the default on future runs.
Manual builds, bisects, release jobs and Newlib keep their usual routing.

## Test history

After a successful scheduled trunk run, open the **Trunk test history**
workflow summary. The read-only job checks for PASS → FAIL → PASS across
three consecutive baseline reports within the latest twelve. It uses the
middle report to select candidates and rechecks the original DejaGnu sums.
Each occurrence must have a single outcome for the same target, tool,
triple, board, driver and exact test options.

Start with cases that passed on a separate run of the failing GCC revision.
Check dependencies, runner and timeouts before drawing conclusions. A later
GCC change can also fix a regression. Download `test-history.json` for the
original sums, issue numbers, revisions and gaps. The newest failure needs
a later baseline to qualify. This history never edits issues or allowlists.

## Flaky Tests And Allowlists

An allowlist entry must include the observed symptom, affected target scope,
an upstream bug or RISE issue, and why the failure is considered flaky or
external. Use the narrowest matching file under `test/allowlist/`.

Post-commit and pre-commit carry separate allowlists. Every applicable change
must be made in both `riseproject-dev/gcc-postcommit-ci` and
`riseproject-dev/gcc-precommit-ci`, then validated against at least one clean
and one affected target.

## Toolchain And Cache Updates

Toolchain changes are published in dependency order:

1. Merge and push `riseproject-dev/riscv-gnu-toolchain-ci@build-frequent`.
2. Update the post-commit gitlink and `.gitmodules`, then run a manual build.
3. Update pre-commit only after post-commit has produced a valid baseline.

When source submodule revisions change, bump the numbered cache key everywhere
it is consumed in the affected repository. Search for `submodules-archive-`
and verify all restore and save sites use the same new value. A partial cache
key bump can mix source revisions across jobs.

## Dashboard Recovery

The dashboard ingests only the strict trunk and weekly status title formats
declared in `dashboard/getdata.py`; coordination, release, binutils, ordinary,
and malformed issues are excluded. Missing or expired artifacts are skipped and
reported in the deployment log.
To recover a failed deployment, manually dispatch `Deploy-Dashboard` on `main`
after at least one full RISE post-commit run has produced retained artifacts.
Normal ingestion preserves existing CSV rows and downloaded logs. The workflow
does not have a `bootstrap` input. The local `getdata.py -bootstrap` option
deletes existing logs and CSV files and can recover only retained artifacts;
use it only in a separate checkout after backing up the historical data.
Verify the generated CSV timestamps and all Pages links after deployment.

The dashboard currently caches by GCC hash, not by workload. When trunk and
weekly jobs use the same hash, the first matching artifact is ingested and later
workload results can be omitted. Use the status issues and retained artifacts
to check workload coverage and baseline health; the charts do not establish
that every workload completed.

The dashboard job persists generated data by committing to `main`. The RISE
ruleset must either grant the GitHub Actions app a narrowly reviewed bypass or
the persistence design must be moved to a dedicated data branch. Do not weaken
the general pull-request requirement for human changes.

## Required Labels

Create these labels before enabling schedules:

- `new-regressions`, `unmatched-failures`, `resolved-regressions`, `build-failure`,
  `testsuite-failure`, `invalid`, `build-warnings`, and `valid-baseline`;
- `staging`, `bisect`, `release`, `coord`, `binutils`, and `checking` where the
  corresponding workflows remain enabled.

Baseline consumers accept only a strict `Testsuite Status <40-hex>` issue with
the `valid-baseline` label. A failed target can still upload its summaries.
Keep the report for diagnosis and only label a full trunk run on `main`
when all build matrices and the comparison succeed. A new regression can
still be a valid baseline. Exclude staging, invalid, bisect, build-failure,
and testsuite-failure issues.

## Fuzzer Handover Gap

The compiler fuzzer, Csmith installation, daily GCC/LLVM builds, result storage,
deduplication, reduction, and bisection scripts described in the former
maintainer notes are not present in these three repositories. Track that as a
separate handover item. Obtain the repository, runner registration, storage
location, schedule, compiler paths, service credentials, and retention policy
before declaring the full CI service transferred.
