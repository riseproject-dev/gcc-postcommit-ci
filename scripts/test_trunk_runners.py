import unittest

from trunk_runners import BITMANIP, GC, targets

SHA = "a" * 40
REPO = "riseproject-dev/gcc-postcommit-ci"
PR = dict(
    GITHUB_REPOSITORY=REPO,
    GITHUB_WORKFLOW="Staging",
    GITHUB_EVENT_NAME="pull_request",
    GITHUB_REF="refs/pull/1/merge",
    PR_REPOSITORY=REPO,
    PR_REVISION=SHA,
)
SCHEDULE = dict(
    GITHUB_REPOSITORY=REPO,
    GITHUB_WORKFLOW="Run-Frequent",
    GITHUB_EVENT_NAME="schedule",
    GITHUB_REF="refs/heads/main",
)


class RoutingTests(unittest.TestCase):
    def test_explicit_selection_and_bitmanip_precedence(self):
        for env, scope in [(PR, SHA), (SCHEDULE, "trunk")]:
            self.assertEqual(targets(env), [])
            for value, expected in [("both", GC), *((t, [t]) for t in GC)]:
                trial = dict(env, RISE_LINUX_GC_PILOT=f"{scope}:{value}")
                self.assertEqual(targets(trial), expected)
                self.assertEqual(
                    targets(dict(trial, RISE_LINUX_BITMANIP=scope)), BITMANIP
                )

    def test_staging_and_schedule_are_independent(self):
        for env, wrong in [(PR, "trunk"), (SCHEDULE, SHA)]:
            for value in ("", "both", f"{wrong}:both", f"{wrong}:{GC[0]}"):
                self.assertEqual(
                    targets(
                        dict(env, RISE_LINUX_GC_PILOT=value, RISE_LINUX_BITMANIP=wrong)
                    ),
                    [],
                )

    def test_skip_forks_stale_revisions_and_other_workflows(self):
        for env, scope in [
            (dict(PR, PR_REPOSITORY="another/fork"), SHA),
            (dict(PR, PR_REVISION="b" * 40), SHA),
            (dict(PR, PR_REVISION=""), ""),
            (dict(PR, PR_REVISION="trunk"), "trunk"),
            (dict(PR, GITHUB_EVENT_NAME="workflow_dispatch"), SHA),
            (dict(SCHEDULE, GITHUB_EVENT_NAME="workflow_dispatch"), "trunk"),
            (dict(SCHEDULE, GITHUB_WORKFLOW="Bisect"), "trunk"),
            (dict(SCHEDULE, GITHUB_REF="refs/heads/release"), "trunk"),
        ]:
            self.assertEqual(
                targets(dict(env, RISE_LINUX_GC_PILOT=f"{scope}:both")), []
            )
            self.assertEqual(targets(dict(env, RISE_LINUX_BITMANIP=scope)), [])
