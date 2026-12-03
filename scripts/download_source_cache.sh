#!/usr/bin/env bash
# Retry a large source transfer without reusing a partially extracted cache.
set -euo pipefail

download_dir=$(mktemp -d .source-download.XXXXXX)
trap 'rm -rf -- "$download_dir"' EXIT

for attempt in 1 2 3; do
    destination="$download_dir/$attempt"
    if gh run download "$GITHUB_RUN_ID" --repo "$GITHUB_REPOSITORY" \
            --name "$SOURCE_ARTIFACT" --dir "$destination" &&
            test -s "$destination/cache.zip"; then
        mv -- "$destination/cache.zip" cache.zip
        exit 0
    fi
    rm -rf -- "$destination"
    if (( attempt < 3 )); then
        printf 'Source download attempt %d failed; retrying.\n' "$attempt" >&2
        sleep "$((attempt * 10))"
    fi
done
echo 'Source download failed after three attempts.' >&2
exit 1
