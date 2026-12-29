#!/usr/bin/env bash
# Negative compile fixture for the generated strong ID types.
#
# `cases/*.blood` each carry an `// expect: <diagnostic>` header and a mistake the typed column module is
# supposed to make unrepresentable. A case is staged into `src/` of a package that is not a workspace
# member, inside a sandbox workspace holding only the packages the generated code needs, and three things
# are asserted: `blood check` refuses the case, it refuses it with the expected diagnostic, and the
# baseline in `src/` is green again once the case is removed.
#
# The sandbox exists because a case has to be a `.blood` file in a compiled directory to be checked, and
# nothing under `features/generate-queries/codegen` may hold a file that does not compile: `borm_codegen`
# owns that tree. `negative/package.blood` carves this subtree out of it, and the workspace written here
# is what pulls the carve-out into a build.
#
# Usage: features/generate-queries/codegen/negative/negative.sh [-v]
set -euo pipefail

root=$(cd "$(dirname "$0")/../../../.." && pwd)
sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
VERBOSE=0
[ "${1:-}" = "-v" ] && VERBOSE=1

cd "$root"
mkdir -p "$sandbox/features/typed-queries" "$sandbox/features/write-records" "$sandbox/shared"
mkdir -p "$sandbox/features/generate-queries" "$sandbox/features/define-schema"
cp -R features/define-schema/schema "$sandbox/features/define-schema/"
cp -R features/typed-queries/select "$sandbox/features/typed-queries/"
cp -R features/typed-queries/expressions "$sandbox/features/typed-queries/"
cp -R features/write-records/mutations "$sandbox/features/write-records/"
mkdir -p "$sandbox/features/load-relations"
cp -R features/load-relations/relations "$sandbox/features/load-relations/"
cp -R features/typed-queries/borm "$sandbox/features/typed-queries/"
cp -R shared/sql-adapter "$sandbox/shared/"
cp -R shared/codecs "$sandbox/shared/"
cp -R features/generate-queries/codegen "$sandbox/features/generate-queries/"
cat >"$sandbox/workspace.blood" <<'WORKSPACE'
Workspace {
    toolchain: "0.0.26",
    members: [
        "features/define-schema/schema",
        "features/typed-queries/select",
        "features/typed-queries/expressions",
        "features/write-records/mutations",
        "shared/codecs",
        "shared/sql-adapter",
        "features/load-relations/relations",
        "features/typed-queries/borm",
        "features/generate-queries/codegen",
        "features/generate-queries/codegen/negative"
    ],
    grants: [
        Grant { via: ["pg", "tls"], caps: [.Fs] }
        Grant { via: ["pg", "tls.io"], caps: [.Fs, .Net] }
    ]
}
WORKSPACE

cd "$sandbox"
# Let Blood select the temporary workspace instead of the caller's store.
unset BLOOD_DB
blood pkg lock --offline

PKG=features/generate-queries/codegen/negative
STAGE="$PKG/src/zz_negative_case.blood"
if ! blood check "$PKG" >/dev/null 2>&1; then
    echo "negative: the baseline in $PKG/src does not compile, so a refusal would prove nothing" >&2
    blood check "$PKG" 2>&1 | head -20 >&2
    exit 1
fi

accepted=0
wrong=0
ok=0
for case_file in "$root/$PKG/cases"/*.blood; do
    name="$(basename "$case_file" .blood)"
    want="$(sed -n 's|^// expect: \([a-z_]\{1,\}\).*$|\1|p' "$case_file" | head -1)"
    if [ -z "$want" ]; then
        echo "negative/$name: missing \`// expect: <code>\` header" >&2
        wrong=$((wrong + 1))
        continue
    fi

    cp "$case_file" "$STAGE"
    set +e
    out="$(blood check "$PKG" 2>&1)"
    rc=$?
    set -e

    codes=( $(printf '%s\n' "$out" | grep -o 'rejected [a-z_]\{1,\}' | awk '{print $2}' | sort -u || true) )
    if [ $rc -eq 0 ]; then
        echo "ACCEPTED  negative/$name: blood check passed, expected \`$want\`" >&2
        accepted=$((accepted + 1))
    elif printf '%s\n' "${codes[@]:-}" | grep -qx "$want"; then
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
post="$(blood check "$PKG" 2>&1)"
post_rc=$?
set -e
if [ $post_rc -ne 0 ]; then
    echo "negative: the baseline is not green after the cases were removed" >&2
    printf '%s\n' "$post" | head -20 >&2
    exit 1
fi

total=$((accepted + wrong + ok))
echo "negative: ${ok}/${total} cases refused with the expected diagnostic"
[ $accepted -eq 0 ] && [ $wrong -eq 0 ]
