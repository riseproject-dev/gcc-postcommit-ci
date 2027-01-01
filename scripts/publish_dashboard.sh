#!/usr/bin/env bash
# Publish just the generated site and data, even if a PR landed during the build.
set -euo pipefail

if [[ "$GITHUB_REF" != refs/heads/* ]]; then
    echo "::error::Dashboard publishing requires a branch."
    exit 1
fi

git add -A -- dashboard/
if git diff --cached --quiet -- dashboard/; then
    echo "Dashboard is up to date."
    exit 0
fi

export GIT_AUTHOR_NAME='github-actions[bot]'
export GIT_AUTHOR_EMAIL='41898282+github-actions[bot]@users.noreply.github.com'
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

base=$(git rev-parse HEAD)
git commit -m 'CI: Update dashboard with latest runs' -- dashboard/
for attempt in 1 2 3; do
    if git push origin "HEAD:$GITHUB_REF"; then
        exit 0
    fi
    if [[ "$attempt" == 3 ]]; then
        exit 1
    fi

    # Only replay our single commit over unrelated, fast-forward changes.
    git fetch --no-tags --no-recurse-submodules origin "$GITHUB_REF"
    tip=$(git rev-parse FETCH_HEAD)
    if [[ "$tip" == "$base" ]] || ! git merge-base --is-ancestor "$base" "$tip"; then
        echo "::error::Push failed without a branch advance. Check the push log."
        exit 1
    fi
    if ! git diff --quiet "$base" "$tip" -- dashboard/; then
        echo "::error::Dashboard changed upstream. Regenerate it from the latest revision."
        exit 1
    fi
    git rebase --onto "$tip" "$base"
    base=$tip
done
