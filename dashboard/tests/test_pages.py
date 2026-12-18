"""Exercise the Pages visibility check without publishing a site."""

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from wait_for_pages import wait_for_upload


def page(*items):
    return json.dumps(dict(total_count=len(items), artifacts=items))


class PagesTests(unittest.TestCase):
    upload = dict(
        name="github-pages-2", id=17137951474, expired=False, size_in_bytes=47361634
    )

    def setUp(self):
        self.api = self.enterContext(patch("wait_for_pages.check_output"))
        self.enterContext(patch("wait_for_pages.sleep"))

    def wait(self, expected_id="17137951474"):
        wait_for_upload("org/repo", "5", self.upload["name"], expected_id)

    def test_waits_for_current_upload_in_this_run(self):
        self.api.side_effect = [page(), page(), page(self.upload)]
        self.wait()
        self.assertEqual(self.api.call_count, 3)
        self.api.assert_called_with(
            [
                "gh",
                "api",
                "repos/org/repo/actions/runs/5/artifacts?name=github-pages-2",
            ],
            timeout=20,
        )

    def test_bad_upload_and_api_errors_stop_deployment(self):
        with self.assertRaises(ValueError):
            self.wait("")
        self.api.assert_not_called()
        self.api.side_effect = subprocess.CalledProcessError(1, ["gh", "api"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.wait()
        self.api.assert_called_once()

    def test_stale_empty_or_ambiguous_results_cannot_trigger_deploy(self):
        for response in (
            page(),
            page(self.upload, self.upload),
            page(dict(self.upload, id=23)),
            page(dict(self.upload, name="github-pages-1")),
            page(dict(self.upload, expired=True)),
            page(dict(self.upload, size_in_bytes=0)),
        ):
            with self.subTest(response=response):
                self.api.reset_mock()
                self.api.return_value = response
                with self.assertRaises(RuntimeError):
                    self.wait()
                self.assertEqual(self.api.call_count, 6)
