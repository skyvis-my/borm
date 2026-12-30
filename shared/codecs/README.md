# PostgreSQL value codecs

Add `Dep { name: "bf_codecs" }` to a workspace package. Blood 0.0.27
provides the decimal library. The pg driver is a test dependency only.

For text-format inputs use `row.push_text("balance", 1700, "1.10")`. Use `row.push_null("note", 25, .Text)` for SQL NULL. Both preserve the column OID for decoding.

Use a reader directly on the value bytes when the wire format is known,
or populate a `Row` with `Cell.text`, `Cell.binary` and `Cell.nil` using
the column OIDs and formats. The positional readers validate the OID,
format, column index and nullability. A missing column and SQL NULL have
different diagnostics. Optional readers accept NULL. Label lookup for
enums requires the caller to supply the allowed labels.

```blood
let row = bf_codecs.Row.new()
row.push("balance", bf_codecs.Cell.of_text(1700, "100.0100"))
row.push("note", bf_codecs.Cell.nil(25, .Text))
assert row.decimal_text(0)? == "100.0100"
assert row.opt_text(1)?.is_none()
```

Use `decimal_text` to preserve scale and numbers beyond the precision
of Blood's decimal type. `Instant.epoch_micros` returns Unix microseconds.
Text dates require ISO calendar input. BC dates and infinities are rejected.
Keep the source row alive while using borrowed array values.

## Checking a reply against a plan

`Row.described` trusts the server, and `Row.adopt(…, want)` adds one expected
`Kind` per column. A `Plan` is the same call with the other two facts a decoder
needs, checked before any payload moves out of the driver's buffers:

```blood
let plan = bf_codecs.Plan.of([
    bf_codecs.Spec.required("id", .Int32),
    bf_codecs.Spec.required("email", .Text),
    bf_codecs.Spec.optional("title", .Text)
])
plan.agrees(columns)?            // names, order, kinds, formats
let row = plan.bridge(columns, mut values)?   // plus NULL where one is required
```

`Spec.required` refuses a SQL NULL with `Why.NotNull`; `Spec.optional` keeps it
as `Cell.nil` for an `opt_` reader. `Spec.trusted` names nothing, which is what
an unnamed expression — a bare `COUNT(*)`, whose output name the dialect chooses —
has to settle for, and is what `Row.adopt` builds for every column. A non-zero
`Spec.oid` pins the exact type, for a domain or an enum whose values the caller
indexes. `Plan.agrees` reports `Why.Name` when the server named a column
something else, which is the mistake two same-typed columns written in the other
order otherwise leave: every position still type-checks, and the values come back
swapped.

The names come from the query that was written, not from the reply: map each
`bf_select` `Column` from `Select.render_typed` onto a `Spec` — `name` to `label`,
`.Nullable` to `nullable`, and the decoded type to `kind` — so the projection and
the decoder check the same three facts. See
[typed SELECT](../../features/typed-queries/select/README.md) for the projection
half; neither package depends on the other, because a `Kind` names a PostgreSQL
type while `bf_select` renders for three engines.

[Examples and server cross-checks](rows/row_tests.blood) compare decoded text
with the output of PostgreSQL send functions. Binary array output is
checked byte for byte, including a NULL element. Run the focused suite
from the repository root with
`tools/database/with-postgres --tcp tools/verify/postgres native -k bf_codecs`.
The three-version matrix runs it uncached via `make pg-matrix`.

This package is opt-in. The generated query example still uses its own
row representation. The prepared-read timing gate excludes these conversions.
