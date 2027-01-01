#!/usr/bin/env bash
# Resume one immutable Actions artifact and publish the requested ZIP atomically.
set -euo pipefail

# Source snapshots also feed long-running self-hosted jobs. Keep their
# original budget. Hosted Stage2 tests need most of the six-hour job.
case "${1:-}" in
    source) member=cache.zip; transfer=2700 ;;
    stage2) member=stage2.zip; transfer=900 ;;
    *) echo 'Expected source or stage2.' >&2; exit 2 ;;
esac

tmp=$(mktemp -d .artifact-download.XXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
archive="$tmp/artifact.zip"
artifact_id=
archive_size=
archive_digest=
normal_deadline=$((SECONDS + 3 * transfer))
deadline=$normal_deadline

restore() {
    local metadata id size digest name bytes=0 code result=0 remaining
    if [[ -z "$artifact_id" ]]; then
        metadata=$(timeout -k 5s 60s gh api --method GET \
            "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts" -f "name=$ARTIFACT_NAME" \
            --jq '[.artifacts[] | select(.expired == false)] | select(length == 1) | .[0] | [.id,.size_in_bytes,(.digest // "-"),.name] | @tsv') || return 1
        IFS=$'\t' read -r id size digest name <<< "$metadata"
        if [[ "$name" != "$ARTIFACT_NAME" || ! "$id" =~ ^[0-9]+$ || ! "$size" =~ ^[1-9][0-9]*$ ]]; then
            echo "Could not identify one $member artifact for this run." >&2
            return 1
        fi
        artifact_id=$id
        archive_size=$size
        archive_digest=$digest
    fi
    if [[ -f "$archive" ]]; then bytes=$(stat -c %s "$archive"); fi
    if (( bytes < archive_size )); then
        remaining=$((deadline - SECONDS))
        if (( remaining <= 0 )); then return 1; fi
        if (( remaining > transfer )); then remaining=$transfer; fi
        echo "Downloading artifact $artifact_id from byte $bytes of $archive_size."
        # Each request obtains a new signed URL. curl strips Authorization
        # when following the redirect to the storage host.
        code=$(printf 'Authorization: Bearer %s\n' "${GH_TOKEN:?}" | \
            curl --disable --silent --show-error --fail --location \
                --proto '=https' --proto-redir '=https' --header @- \
                --connect-timeout 20 --speed-time 120 --speed-limit 1024 --max-time "$remaining" \
                --continue-at - --output "$archive" --write-out '%{http_code}' \
                "https://api.github.com/repos/$GITHUB_REPOSITORY/actions/artifacts/$artifact_id/zip") || result=$?
        if (( result != 0 )); then
            if (( result == 33 )) || [[ "$code" == 416 ]]; then rm -f -- "$archive"; fi
            # A connection can close after the final byte. Verify it below.
            [[ -f "$archive" && $(stat -c %s "$archive") == "$archive_size" ]] || return 1
        fi
    fi
    bytes=$(stat -c %s "$archive") || return 1
    if (( bytes < archive_size )); then
        echo "Incomplete response ($bytes of $archive_size bytes); retaining it for the next attempt." >&2
        return 1
    fi
    if (( bytes != archive_size )) ||
        { [[ "$archive_digest" != "-" ]] && ! printf '%s  %s\n' "${archive_digest#sha256:}" "$archive" | sha256sum --check --status; } ||
        ! unzip -p "$archive" "$member" > "$tmp/$member" || [[ ! -s "$tmp/$member" ]]; then
        echo "Invalid artifact for $member. Discarding the partial archive." >&2
        rm -f -- "$archive" "$tmp/$member"
        return 1
    fi
    mv -T -- "$tmp/$member" "$member"
}

# Retry a growing partial ZIP without making healthy targets rebuild. Bound
# both the total attempts and consecutive failures without usable progress.
stalls=0
previous=0
for ((attempt = 1; attempt <= 8; attempt++)); do
    if restore; then
        echo "Restored $member in ${SECONDS}s after $attempt attempt(s)."
        exit 0
    fi
    saved=0
    if [[ -f "$archive" ]]; then saved=$(stat -c %s "$archive"); fi
    deadline=$normal_deadline
    if (( saved > previous && saved < archive_size )); then
        stalls=0
        # One extra transfer can finish a slow but growing archive (#901).
        # Anchor the limit to the original start, even across short reads.
        if (( 4 * saved >= 3 * archive_size )); then
            deadline=$((normal_deadline + transfer))
        fi
    else
        stalls=$((stalls + 1))
    fi
    previous=$saved
    delay=$((10 * (stalls + 1)))
    if (( stalls >= 3 || attempt == 8 || SECONDS + delay >= deadline )); then break; fi
    printf '%s download attempt %d failed, retrying from %d bytes.\n' "$member" "$attempt" "$saved" >&2
    sleep "$delay"
done
echo "::error::$member restore failed after $attempt attempts ($saved of ${archive_size:-unknown} bytes saved)." >&2
exit 1
