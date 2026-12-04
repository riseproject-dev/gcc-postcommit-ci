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
dedicated pre-commit hosts. Its worker has a 32-CPU quota and a 76 GiB memory
limit. On 01 the independent `rise-precommit-jit.timer` must be inactive. Its
only launcher is the loan service.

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
