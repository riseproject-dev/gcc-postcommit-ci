#!/usr/bin/env bash
# Resume one immutable Actions artifact and publish its source ZIP atomically.
set -euo pipefail

tmp=$(mktemp -d .source-download.XXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
archive="$tmp/artifact.zip"
artifact_id=
archive_size=
archive_digest=

restore() {
    local metadata id size digest name bytes=0 code result=0
    if [[ -z "$artifact_id" ]]; then
        metadata=$(timeout -k 5s 60s gh api --method GET \
            "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts" -f "name=$SOURCE_ARTIFACT" \
            --jq '[.artifacts[] | select(.expired == false)] | select(length == 1) | .[0] | [.id,.size_in_bytes,(.digest // "-"),.name] | @tsv') || return 1
        IFS=$'\t' read -r id size digest name <<< "$metadata"
        if [[ "$name" != "$SOURCE_ARTIFACT" || ! "$id" =~ ^[0-9]+$ || ! "$size" =~ ^[1-9][0-9]*$ ]]; then
            echo 'Could not identify one source artifact for this run.' >&2
            return 1
        fi
        artifact_id=$id
        archive_size=$size
        archive_digest=$digest
    fi
    if [[ -f "$archive" ]]; then bytes=$(stat -c %s "$archive"); fi
    if (( bytes < archive_size )); then
        echo "Downloading artifact $artifact_id from byte $bytes of $archive_size."
        # Each request obtains a new signed URL. curl strips Authorization
        # when following the redirect to the storage host.
        code=$(printf 'Authorization: Bearer %s\n' "${GH_TOKEN:?}" | \
            curl --disable --silent --show-error --fail --location \
                --proto '=https' --proto-redir '=https' --header @- \
                --connect-timeout 20 --speed-time 120 --speed-limit 1024 --max-time 2700 \
                --continue-at - --output "$archive" --write-out '%{http_code}' \
                "https://api.github.com/repos/$GITHUB_REPOSITORY/actions/artifacts/$artifact_id/zip") || result=$?
        if (( result != 0 )); then
            if (( result == 33 )) || [[ "$code" == 416 ]]; then rm -f -- "$archive"; fi
            return 1
        fi
    fi
    bytes=$(stat -c %s "$archive") || return 1
    if (( bytes < archive_size )); then
        echo "Incomplete response ($bytes of $archive_size bytes); retaining it for the next attempt." >&2
        return 1
    fi
    if (( bytes != archive_size )) ||
        { [[ "$archive_digest" != "-" ]] && ! printf '%s  %s\n' "${archive_digest#sha256:}" "$archive" | sha256sum --check --status; } ||
        ! unzip -p "$archive" cache.zip > "$tmp/cache.zip" || [[ ! -s "$tmp/cache.zip" ]]; then
        echo 'Invalid source artifact. Discarding the partial archive.' >&2
        rm -f -- "$archive" "$tmp/cache.zip"
        return 1
    fi
    mv -- "$tmp/cache.zip" cache.zip
}

for attempt in 1 2 3; do
    if restore; then exit 0; fi
    if (( attempt < 3 )); then
        printf 'Source download attempt %d failed; retrying.\n' "$attempt" >&2
        sleep "$((attempt * 10))"
    fi
done
echo 'Source download failed after three attempts.' >&2
exit 1
