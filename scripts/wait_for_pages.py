"""Wait for the uploaded site to appear in this run's artifact list."""

import json
import os
from subprocess import check_output
from time import sleep


def wait_for_upload(repo, run, name, upload_id):
    if not upload_id.isdecimal() or int(upload_id) < 1:
        raise ValueError("Pages upload did not return a valid artifact ID")
    endpoint = f"repos/{repo}/actions/runs/{run}/artifacts?name={name}"
    for delay in (0, 2, 4, 8, 16, 30):
        sleep(delay)
        result = json.loads(check_output(["gh", "api", endpoint], timeout=20))
        if result["total_count"] == 1 and len(result["artifacts"]) == 1:
            item = result["artifacts"][0]
            if (
                item["id"] == int(upload_id)
                and item["name"] == name
                and item["expired"] is False
                and item["size_in_bytes"] > 0
            ):
                print(f"Pages artifact {upload_id} is visible in run {run}")
                return
    raise RuntimeError(
        f"Expected one live {name} upload with ID {upload_id} in run {run}"
    )


if __name__ == "__main__":
    wait_for_upload(
        os.environ["GITHUB_REPOSITORY"],
        os.environ["GITHUB_RUN_ID"],
        os.environ["ARTIFACT_NAME"],
        os.environ["UPLOAD_ID"],
    )
