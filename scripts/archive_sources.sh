#!/usr/bin/env bash
# Run from the toolchain checkout after the persistent cache has been saved.
set -euo pipefail

tmp=$(mktemp -d "$PWD/.source-archive.XXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
if [[ -z ${PREFIX:-} ]]; then
    # Workers need the selected tree and git describe, not the mirror's
    # branches, tags, history or remote configuration. Leave the cache intact.
    revision=$(git -C gcc rev-parse --verify HEAD)
    abbrev=$(git -C gcc rev-parse --short HEAD)
    git init -q --template= "$tmp/gcc"
    git -C "$tmp/gcc" fetch -q --depth=1 --no-tags --no-recurse-submodules \
        --no-write-fetch-head "$PWD/gcc" "$revision"
    git -C "$tmp/gcc" config core.abbrev "${#abbrev}"
    git -C "$tmp/gcc" checkout -q --detach "$revision"
    test "$(git -C "$tmp/gcc" rev-parse HEAD)" = "$revision"
    tree="$tmp"
else
    # Preserve the original checkout for the specialized pipelines.
    tree="$PWD"
fi

# Checkout can cross a second and incorrectly trigger #pragma GCC dependency.
cpp="$tree/gcc/gcc/testsuite/gcc.dg/cpp"
if [[ -f $cpp/_Pragma3.c && -f $cpp/mi1c.h &&
      $cpp/_Pragma3.c -ot $cpp/mi1c.h &&
      ! -L $cpp/mi1c.h && ! -L $cpp/_Pragma3.c &&
      $(realpath "$cpp") == "$cpp" ]]; then
    touch -chm -r "$cpp/mi1c.h" "$cpp/_Pragma3.c"
fi

zip -qr "$tmp/cache.zip" .git binutils dejagnu gdb glibc newlib qemu
(cd "$tree" && zip -qry -n .pack "$tmp/cache.zip" gcc)
mv -- "$tmp/cache.zip" cache.zip
echo "Source snapshot size $(stat -c %s cache.zip) bytes"
