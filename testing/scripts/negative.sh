#!/usr/bin/env bash
# Negative compile tests: prove the compiler refuses the fixture mistakes that would otherwise pass.
#
# Each case in negative/ is a source file with an `// expect: <diagnostic>` header. A case is staged
# into src/ one at a time (files there belong to the package, so they resolve bf_testing names), and
# the run asserts three things: `blood check` refuses it, it refuses it with the expected diagnostic
# code, and the package is green again once the case is removed.
#
# Usage: scripts/negative.sh [-v]
set -euo pipefail

cd "$(dirname "$0")/../.."
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
mkdir "$sandbox/testing"
cp -R testing/{src,negative,package.blood} "$sandbox/testing/"
cp package.lock "$sandbox/"
sed 's/^    members:.*/    members: ["testing"]/' workspace.blood > "$sandbox/workspace.blood"
cd "$sandbox/testing"
# Let Blood select the temporary workspace instead of the caller's store.
unset BLOOD_DB
# Keep the pinned versions, dropping dependencies of excluded workspace members.
blood pkg lock --offline
VERBOSE=0
[ "${1:-}" = "-v" ] && VERBOSE=1

STAGE="src/zz_negative_case.blood"
blood check

refused_with() { # $1 = expected diagnostic code, $2.. = output lines
    local want="$1"; shift
    for code in "$@"; do
        [ "$code" = "$want" ] && return 0
    done
    return 1
}

accepted=0
wrong=0
ok=0
for case_file in negative/*.blood; do
    name="$(basename "$case_file" .blood)"
    want="$(sed -n 's|^// expect: \([a-z_]\{1,\}\).*$|\1|p' "$case_file" | head -1)"
    if [ -z "$want" ]; then
        echo "negative/$name: missing \`// expect: <code>\` header" >&2
        wrong=$((wrong + 1))
        continue
    fi

    cp "$case_file" "$STAGE"
    set +e
    out="$(blood check 2>&1)"
    rc=$?
    set -e

    codes=( $(printf '%s\n' "$out" | grep -o 'rejected [a-z_]\{1,\}' | awk '{print $2}' | sort -u || true) )
    if [ $rc -eq 0 ]; then
        echo "ACCEPTED  negative/$name: blood check passed, expected \`$want\`" >&2
        accepted=$((accepted + 1))
    elif refused_with "$want" "${codes[@]:-}"; then
        echo "refused   negative/$name: $want"
        ok=$((ok + 1))
    else
        echo "WRONGCODE negative/$name: expected \`$want\`, got \`${codes[*]:-<none>}\`" >&2
        [ "$VERBOSE" = 1 ] && printf '%s\n' "$out" | head -20 >&2
        wrong=$((wrong + 1))
    fi
    rm -f "$STAGE"
done

set +e
post="$(blood check 2>&1)"
post_rc=$?
set -e
if [ $post_rc -ne 0 ]; then
    echo "negative: package is not green after the cases were removed" >&2
    printf '%s\n' "$post" | head -20 >&2
    exit 1
fi

total=$((accepted + wrong + ok))
echo "negative: ${ok}/${total} cases refused with the expected diagnostic"
[ $accepted -eq 0 ] && [ $wrong -eq 0 ]
