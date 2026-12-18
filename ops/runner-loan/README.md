# Lending GCC host 01 to pre-commit

Host 01 normally runs post-commit. Every 15 minutes the hosted job in
`lend-runner-01.yaml` checks the actual self-hosted job queues. With no eligible
post-commit build waiting, no job executing on 01 and a matching pre-commit job
waiting, GitHub can reserve that specific post-commit runner. On the host, the
issuer checks the queues again and verifies that all matching online pre-commit
runners are busy. One reservation starts at most one pre-commit job.

The production post-commit registration on 01 has both `rise-gcc-ci` and
`rise-loan-01`. Keep the second label exclusive to that host. The pre-commit
registration is `rise-precommit-regression-01` and also takes the existing
`rise-precommit-regression-07` routing label.

## Host configuration

01 runs the same rootless Podman image and single-use worker launcher as the
dedicated pre-commit hosts. Its worker has a 48-CPU quota and a 120 GiB
memory limit. Keep the same limits in the lock wrapper on 01. Leave the
independent `rise-precommit-jit.timer` inactive on 01 so only the loan
service can launch this worker.

Give each native post-commit service and the standby on 07
`CPUQuota=4800%` and `MemoryMax=128G`. Each runs one build at a time.
On self-hosted runners, compilation, tests and retries use `nproc`.
Set the repository variable `RISE_MAX_JOBS` to a lower positive integer
to cap parallelism for new jobs. For example, set it to `32` to compare
against the previous setting. Check the selected value in the
“Select build and test parallelism” step.

Install the Python files under `/usr/local/lib/rise-runner-loan`, owned by
root. Make `client.py` and `wait-slot.sh` executable on 01.

- On 01 install `rise-gcc-loan-01.conf` in `/etc/tmpfiles.d` and create its
  two locks using `systemd-tmpfiles --create`. Wrap the existing worker user
  unit's Podman command in `/usr/bin/flock --exclusive --close
  /run/rise-runner-loan/worker.lock`. Set its slot to `01`.
- On 01 install both socket units and their matching services. The issuer
  runs with its own systemd identity and reads the pre-commit-only App key
  through `LoadCredential`. Store the key in
  `/etc/rise-precommit-jit/app-key.pem` with root ownership and mode 0600.
  `app.conf` in the same directory supplies `GITHUB_APP_ID` and
  `RISE_PRECOMMIT_SLOT=01`. Enable `rise-gcc-loan-issuer.socket` and
  `rise-gcc-loan-01.socket`. The dispatcher and worker use separate user
  units from the issuer and communicate with it over the local socket.
- Each native self-hosted build on 01 runs `client.py wait` before accessing
  the workspace. This also covers an enclosing reservation cancelled while
  the pre-commit job is still running. The check defers lending until active
  post-commit workflow revisions from before the rollout have drained.
- Install `postcommit-service.conf` as a drop-in on the 01 post-commit service.
  At its next normal start the native runner also runs the guard for jobs
  dispatched from historical workflow revisions. The active build can finish
  on the current listener.

The signer verifies the repository, workflow, default branch, run attempt and
actual runner assignment before issuing a JIT. The isolated container receives
only the single-use pre-commit configuration. Infrastructure errors fail the
reservation. A listener that misses its job has its routing label withdrawn
before an idle stop. A running build finishes naturally.

## Verification and rollback

Use the manual workflow's `dry_run` input to inspect the hosted queue decision.
For a live loan, match the post-commit reservation to the pre-commit Actions
job whose runner is `rise-precommit-regression-01`. Check the reservation log
for the return, the single-use registration retiring, and the next post-commit
assignment on `rise-gcc-ci-01`.

To drain the pilot, disable the lending workflow and let any current
reservation finish. Then remove the `rise-loan-01` label and disable the loan
sockets. Keep the slot client and locks installed while post-commit workflow
revisions still reference the guard.

## Lending idle pre-commit host 07 to post-commit

Hosts 01 through 04 normally run post-commit and hosts 05 through 11 run
pre-commit. Only 07 advertises the reservation label `rise-precommit-loan-07`.
The label `rise-precommit-regression-07` is shared by all pre-commit runners.
When all four native post-commit runners are building and a compatible
fifth job is waiting, the post-commit workflow opens a pickup window.
The pre-commit workflow reserves its own runner on 07 only while its local
build queue is clear.
The broker checks both queues and the actual GitHub assignment again before
starting the standby post-commit listener with `--once`.

The standby registration is `rise-gcc-ci-loan-07` in this repository. Give
it the normal `rise-gcc-ci` build label and the exclusive `rise-return-07`
label. Install it as `rise-gcc-ci` in
`/var/lib/rise-gcc-ci/postcommit-loan-07` with its own work directory under
`/srv/rise-postcommit-ci-07`. The broker uses this registration directly.
The existing pre-commit App and its installation remain scoped to pre-commit.

Install `queues.py`, `reverse.py`, `reverse_service.py` and the executable
`reverse_client.py` under `/usr/local/lib/rise-runner-loan`. Install the
07 socket and service template in `/etc/systemd/system`. Apply the 07
tmpfiles configuration to create the slot lock. Install the two 07 drop-ins
on the system `rise-precommit-jit.service` and the user
`rise-precommit-pilot.service` respectively. The latter uses the optional
loan mounts in the pre-commit unit. Enable `rise-gcc-reverse-07.socket`.
The listener and the replenisher share the slot lock if a reservation ends
before the borrowed job finishes.

Merge the post-commit workflow first, then its pre-commit counterpart.
Set the repository variable `RUNNER_LOAN_07_ENABLED=true` in both repos.
Match a pre-commit “Reserve 07 for post-commit” job to a build running on
`rise-gcc-ci-loan-07`. If no build takes the offer, a small job on
`rise-return-07` retires the listener. Twice a week, the same host can
reconnect when both queues are clear. Check the registration if 07 stays
offline for more than 14 days. [GitHub runner retention](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/remove-runners)

To drain 07, turn off its pre-commit variable and let any borrowed build
finish. If an interrupted reservation leaves an idle listener online, run
“Offer and return GCC runner 07” on `main` with `return_only` selected.
Once the standby registration is offline, turn off the post-commit variable.
