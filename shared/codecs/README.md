# PostgreSQL value codecs

Add `Dep { name: "bf_codecs" }` to a workspace package. Blood 0.0.25
provides the decimal library. The pg driver is a test dependency only.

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

[Examples and server cross-checks](rows/row_tests.blood) compare decoded text
with the output of PostgreSQL send functions. Binary array output is
checked byte for byte, including a NULL element. Run the focused suite
from the repository root with
`tools/database/with-postgres --tcp tools/verify/test-native -k bf_codecs`.
The three-version matrix runs it uncached via `make pg-matrix`.

This package is opt-in. The generated query example still uses its own
row representation. The prepared-read timing gate excludes these conversions.
