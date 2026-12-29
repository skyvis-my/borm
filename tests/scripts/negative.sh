#!/usr/bin/env bash
# Negative compile tests: prove the compiler refuses the fixture mistakes that would otherwise pass.
#
# Each case in negative/ is a source file with an `// expect: <diagnostic>` header. A case is staged
# into src/ one at a time (files there belong to the package, so they resolve bf_testing names), and
# the run asserts three things: `blood check` refuses it, it refuses it with the expected diagnostic
# code, and the package is green again once the case is removed.
#
# Usage: tests/scripts/negative.sh [-v | --native]
set -euo pipefail

cd "$(dirname "$0")/../.."
if [[ ${1:-} == --native ]]; then
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    mkdir "$tmp/examples"
    cp -R features/define-schema/schema features/typed-queries/{borm,select} features/write-records/mutations features/load-relations/relations "$tmp/"
    cp -R shared/{codecs,sql-adapter} "$tmp/"
    cp -R examples/native "$tmp/examples/"
    sed -e 's/\["sql.pg", "tls"\]/["pg", "tls"]/' \
        -e 's/^    members:.*/    members: ["borm", "schema", "select", "mutations", "relations", "codecs", "sql-adapter", "examples\/native"]/' workspace.blood >"$tmp/workspace.blood"
    cd "$tmp"
    # Let Blood select the temporary workspace instead of the caller's store.
    unset BLOOD_DB
    blood pkg lock --offline
    cat >select/decoder_tests.blood <<'BLOOD'
namespace bf_select

test "decoder agrees with the projected nullability" {
    let query = Select.new(row1(column<str>("name").nulled())).from_table("users")
    let stmt = query.render_typed(.Postgres)?
    assert stmt.matches(row1(column<str>("name").nulled()))
}
BLOOD
    blood check
    sed '/stmt.matches/s/\.nulled()//' select/decoder_tests.blood >bad
    mv bad select/decoder_tests.blood
    if blood check >result 2>&1; then
      echo "Required decoder accepted a nullable field" >&2
      exit 1
    fi
    grep -q 'type_mismatch' result
    grep -q 'decoder_tests.blood' result
    rm select/decoder_tests.blood
    cat >borm/key_tests.blood <<'BLOOD'
namespace borm

@derive(sql.Row)
priv struct LookupRow { id: i64 }

priv fn wrong_lookup() needs { sql.Db } fails { Error } {
    let rows = table<LookupRow>("items").primary_key("id")
    let _ = rows.find("wrong")?
}
BLOOD
    if blood check >result 2>&1; then
      echo "Integer lookup accepted a text key" >&2
      exit 1
    fi
    grep -q 'type_mismatch' result
    grep -q 'key_tests.blood' result
    rm borm/key_tests.blood
    cat >borm/field_tests.blood <<'BLOOD'
namespace borm

priv struct Notices {
    pub published: Column<bool> = column<bool>("published")
}

priv fn wrong_filter(notices: Notices) -> bf_select.Fragment {
    notices.published.eq("true")
}
BLOOD
    if blood check >result 2>&1; then
      echo "Boolean column accepted a text filter" >&2
      exit 1
    fi
    grep -q 'type_mismatch' result
    grep -q 'field_tests.blood' result
    rm borm/field_tests.blood
    # The same typed handlers must work with TenantDb and fail if they call
    # the ordinary SQL helpers. Check each direction independently.
    for operation in read write; do
      if [[ $operation == read ]]; then
        scoped='tenant_all(select_from<BoundaryRow>("items"))'
        direct='select_from<BoundaryRow>("items").all()'
      else
        scoped='tenant_delete<BoundaryRow>(move statement)'
        direct='delete_one<BoundaryRow>(move statement)'
      fi
      cat >borm/boundary_tests.blood <<BLOOD
namespace borm
@derive(sql.Row, Copy)
priv struct BoundaryRow { pub id: i64 }

priv fn boundary(move statement: bf_mutations.Delete) needs { TenantDb } fails { Error } {
    let _ = $scoped?
}
BLOOD
      blood check
      sed "s|let _ = .*|let _ = $direct?|" borm/boundary_tests.blood >bad
      mv bad borm/boundary_tests.blood
      if blood check >result 2>&1; then
        echo "Tenant handler accepted an unrestricted $operation" >&2
        exit 1
      fi
      grep -q 'service_wiring' result || { cat result; exit 1; }
      grep -q 'sql.Db' result
      grep -q 'boundary_tests.blood' result
      rm borm/boundary_tests.blood
    done
    sed 's/, 42, lookup)/, "wrong", lookup)/' examples/native/main.blood >bad
    mv bad examples/native/main.blood
    if blood check >result 2>&1; then
      echo "Invalid bind was accepted" >&2
      exit 1
    fi
    cat result
    grep -Eq 'type_mismatch|type_argument' result
    grep -q 'native_example.main' result
    exit
fi

sandbox=$(mktemp -d)
trap 'rm -rf "$sandbox"' EXIT
mkdir "$sandbox/testing"
mkdir "$sandbox/engine"
cp -R drivers/sqlite/engine/{src,package.blood} "$sandbox/engine/"
cp -R tests/support/{src,package.blood} tests/negative "$sandbox/testing/"
cp package.lock "$sandbox/"
sed 's/^    members:.*/    members: ["testing", "engine"]/' workspace.blood > "$sandbox/workspace.blood"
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
