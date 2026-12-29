# Native SQLite

Borm uses the pure Blood `bsqlite` engine for in-process queries. The workspace
pins Blood 0.0.26. Run `make toolchain` to prepare the
[patched engine](../engine/README.md) on a fresh checkout. Then run `blood test -k bf_sqlite` for the
package tests without a database server. Run `make native` for the full suite,
including the [catalog integration test](../../../examples/products/sqlite_tests.blood).
Run `make sqlite-native` to build and execute the [example](../../../examples/products/local.blood).

The [parameter adapter](../adapter/params.blood) converts ordered `sql.Val`
values for native SQLite. It rejects driver extensions with `sql.Error.Usage`.
For a local Worker binding, see the [D1 harness](../../d1/js/HARNESS.md).

Use [`product_example.expressions.bounded`](../../../examples/products/expressions.blood) for a
range lookup on this engine. It orders the endpoints in Blood and binds three
values. The upstream SQLite example using `BETWEEN MIN(?2, ?3) AND MAX(?4, ?5)`
returns `Unsupported` on this build of `bsqlite`.

## The contract

Every query in this package takes three things: **SQL text, an ordered bind list, and a
positional row shape.**

```blood
let c = Conn.open_memory()?
defer Conn.close(move c)
Conn.script(mut c, "CREATE TABLE donor (id INTEGER PRIMARY KEY, name TEXT, grams)")?

let id = Conn.insert(mut c, """
    INSERT INTO donor (name, grams) VALUES (?1, ?2)
""", [Value.text("unit"), Value.int(4_821)])?

let rows = Conn.all(mut c, "SELECT name, grams FROM donor WHERE id = ?1", [Value.int(id)])?
let row = rows.one()?
assert Row.text(row, 0)? == "unit"          // by position, not by name
assert Row.int(row, 1)? == 4_821
```

- **Placeholders** are `?1`, `?2`, … A bare `?` is accepted and numbered in source order
  against the highest index already used, matching SQLite. `:name`, `@name` and `$name`
  are **refused** with the byte offset that names them, so a statement written for another
  driver fails at scan time instead of binding to the wrong value.
- **Binds** are one `Vec<Value>`, indexed by placeholder number: `binds[i]` fills `?{i+1}`.
  Repeats (`?1 + ?1`) and gaps (`SELECT ?2`) are legal; the list still has to reach the
  highest index, checked as `Error.Arity { expected, given }` before the engine sees it.
- **Rows** are positional. `Row.int/text/real/blob/boolean(row, i)` read cell `i`;
  `Error.Column { at, why }` distinguishes a missing position, a NULL in a required cell,
  a wrong storage class, non-UTF-8 text and — for the numeric readers — an `INTEGER` the
  f64 mantissa cannot hold (`ColumnWhy.LostPrecision`). Column names are carried as
  `Column.name` for diagnostics and for `ResultSet.column_index`, never as a key.
- **Everything runs on native `bsqlite`.** `Conn` is a linear wrapper around
  `bsqlite.Database`, so one owner, one connection, and `changes()` /
  `last_insert_rowid()` stay meaningful on the handle that just wrote.

## Layout

| File | Contents |
| --- | --- |
| [lib.blood](lib.blood) | Namespace, `VERSION`, `SQLITE_VERSION` |
| [error.blood](error.blood) | `Error`, `Kind`, `BindWhy`, `ColumnWhy`, engine mapping, messages |
| [value.blood](bindings/value.blood) | `Value` over the five storage classes, `bsqlite.OwnedVal` conversion |
| [params.blood](bindings/params.blood) | `Plan` / `Slot` — the placeholder scanner and renumberer |
| [sql.blood](bindings/sql.blood) | `Sql` — statement text plus its ordered binds, `Sql.rebind` |
| [row.blood](bindings/row.blood) | `Row`, `Column`, `RowSpec`, `FieldSpec`, positional decoding |
| [result.blood](bindings/result.blood) | `ResultSet`, `one`/`scalar`/`raw`/`map` |
| [dialect.blood](connection/dialect.blood) | `Dialect`, `Caps`, `Flavor`, quoting, placeholders, bind limits |
| [d1.blood](d1.blood) | `D1Difference` table with `Evidence` per row |
| [conn.blood](connection/conn.blood) | `Conn` (linear), `Exec`, transactions, savepoints, engine hatch |
| `*_tests.blood` | Bindings, rows, dialects, connections, streaming, prepared statements and failure handling |

`package.blood` declares `bsqlite` as the only dependency, with caps `Fs, Clock, Stdio,
Env`; tests run under `std.sys.MemFs` except the file-backed one, which uses
`std.r#test.TempDir` (prefix `bf-sqlite`) and deletes it on exit. No test touches a
pre-existing database, and no test needs a server.

## API surface

Five query shapes, so a caller never picks by name alone:

`Conn.run` (write → `Exec`), `Conn.all` (rows → `ResultSet`), `Conn.first` (`Option<Row>`),
`Conn.scalar` (`Option<Value>`), `Conn.insert` (`i64` rowid). Each has a `_sql` sibling that
takes a pre-scanned `Sql`.

Plus: `Conn.script` for migration files, `Conn.returning` for writes that produce rows,
`Conn.transaction` / `Conn.transaction_immediate` / `Conn.savepoint` for scopes,
`Conn.changes` / `total_changes` / `last_insert_rowid` / `is_in_transaction` /
`is_poisoned` / `was_constraint` for state, `Conn.set_clock` / `set_zone_offset` /
`set_busy_timeout` for the environment, and `Conn.with_engine` as the typed escape hatch.

`Conn.with_engine` hands the body the `bsqlite.Database` itself — for `prepare` and a
statement stepped by hand, or a pragma this wrapper does not name. Blood has no mutable
return type, so it is a scope rather than a borrowed field; the connection is the same one
throughout, and a body run inside `Conn.transaction` runs inside that transaction.
`conn_tests.blood` proves both.

## D1 differences

`D1Difference.list()` returns 15 rows, each with the native behaviour, the D1 behaviour,
an `Evidence` tag and a `gates_api` flag; `D1Difference.find(area)` and
`.gating()` index them. Areas: `bind-placeholders`, `row-shape`, `round-trips`,
`transactions`, `multi-statement`, `foreign-keys`, `booleans`, `not-a-number`,
`large-integers`, `blobs`, `clock`, `file-access`, `write-counters`, `returning`,
`sql-support`.

`Evidence.NativeTested` (11 rows) means a test in this package asserts the native half
against the live engine. `Evidence.UpstreamDocumented` (4 rows: `round-trips`,
`large-integers`, `file-access`, `returning`) means the claim comes from Cloudflare's D1
documentation. The [Worker tests](../../d1/js/HARNESS.md) record separate local
observations for bind limits, numeric precision, BLOBs and atomic batches.

`Dialect.d1()` is the local dialect with the Worker caps off (`has_returning`,
`has_transactions`, `has_savepoints`, `has_multi_statement` false,
`foreign_keys_default_on` true, `is_local` false). `Conn.open_memory_as_d1()` runs against
the same engine with those caps, so a call that a Worker would reject fails with
`Error.Unsupported` locally, before any SQL is sent.

## Measured, not assumed

`dialect_tests.blood` probes the engine rather than trusting this README:

- `SELECT sqlite_version()` → `3.55.0`, matching `SQLITE_VERSION`.
- `RETURNING`, upsert, window functions, `json_extract`, `BEGIN`, `SAVEPOINT` → **yes**.
  `WITH RECURSIVE`, `REGEXP`, `RIGHT`/`FULL JOIN`, `ANALYZE`, `ATTACH` → **no** in this
  build, so the corresponding `Caps` flags are false and are asserted against the probe.
- `PRAGMA foreign_keys` → `0`. `SELECT TRUE, typeof(TRUE)` → `1`, `integer`.
- `SELECT 1; SELECT 2` is **accepted** by `exec`/`Conn.script` and **refused** as a bound
  query. The caps row says so; a migration file and a bound statement are different shapes.
- A read-only `Conn.open_read_only` refuses a write with `Error.Transaction` (the engine's
  read-only code), and its reads still see committed rows.
- NaN binds store SQL NULL (`typeof` → `null`); a real `0.0` does not.
- Non-UTF-8 `TEXT` raises `ColumnWhy.NotUtf8` from `Row.text` while `Row.blob` still
  returns the bytes.
- A stored `INTEGER` outside the 53-bit f64 mantissa raises `ColumnWhy.LostPrecision` from
  `Row.real` and `Row.opt_real` (`value_row_tests.blood`); `std.i64.MIN` is 2^63, so it is
  held exactly and reads as a real.
- A two-statement script reports `changes()` for its **last** statement only
  (`changes == 1`, `total_changes == 2`); `Exec.total_changes` is the number to test.
- A non-ASCII identifier (`"数据 point"`) and a non-ASCII literal round-trip through quoting
  and the live engine; a NUL inside either is refused with `Error.Usage`.
- `Conn.set_clock(1_700_000_000_000_000_000)` pins `datetime('now')` to
  `2023-11-14 22:13:20` across queries, and `date('now', '+1 day')` follows.

## Performance contract

Scope 9 is where the "no runtime reflection / no extra allocations" lines get their local
evidence:

- `Plan.of` is one byte scan over the SQL text; it records `at`/`end`/`slot` per
  placeholder and produces the rewritten text once. Nothing is re-parsed per execution.
- `Sql` / `Conn.*_sql` separate scanning from execution: one scan, many `Sql.rebind`
  calls, no re-scan (`conn_tests.blood` "a statement scanned once can be run many times").
- A `Plan` with no placeholders is static text (`is_static()`), which is what scope 6
  (codegen) needs to emit a literal statement at build time.
- Rows are decoded straight out of the engine's `OwnedVal` into `Value`; there is no
  name lookup, map or intermediate row object on the positional path.
- `Conn.transaction` issues `BEGIN`/`COMMIT` on the connection the caller already holds —
  no pool checkout, no extra round trip.
- No global state, no implicit cache, no lazy load: a `Conn` is a value.

`blood bench`/`profile` baselines against raw `bsqlite` are **not** in this package yet
(scope 19).

## Blood 0.0.25 compiler notes

- `@derive(Clone, …)` is refused — non-linear types get `Clone` from their fields.
- No `let mut`, no `var`, no `mut` return type (hence `Conn.with_engine` as a scope), no
  byte literals as `u8` in expressions written the old way, no slice patterns
  (`is .Some([])`).
- `needs { … }` must precede `fails { … }`, and both come after `-> T`.
- `$` inside a string literal must be written `$$` — relevant for every SQL example
  containing `$` and for the `json_extract` path probe.
- A closure parameter that can fail needs the explicit row:
  `body: |mut bsqlite.Database| -> T from { body } fails E,`.
- A linear value must be consumed on **every** exit path, including a `?` unwind, so each
  test scopes its `Conn` with `defer Conn.close(move c)`.
- Destructuring a linear struct works only all-at-once:
  `let Conn { db: db, dialect: _ } = move c`; `move c.db` is refused.
- `try expr` collects only the `?` written directly on that call: `f(Sql.of(..)? )` inside
  `try f(...)` still escapes. Build fallible arguments on their own line.
- `x?` inside `assert` is fine in a `test` body but not when the enclosing body returns
  `()`; `let _ = dbg(x)` because `dbg` returns its argument.
- `std.time.Duration` has one private field — use `std.time.seconds(5)`, not a struct
  literal.

## Gaps

1. **No real D1 execution.** The D1 half of every row is documentation or a local
   capability refusal. `Evidence.UpstreamDocumented` rows are unverified, and even the
   `NativeTested` rows verify only the *native* side. Scope 10 owns the Worker harness.
2. **Engine features.** This build reports no recursive CTEs, REGEXP, RIGHT JOIN,
   ANALYZE or ATTACH. Check `Caps` when choosing SQL for local execution.
3. **Planning.** `Plan` scans placeholders. The schema, SELECT, mutation and
   expression packages build statements separately.
4. **No pooling, retries or deadlines.** `Error.is_retryable` exists so a pool (scope 7's
   `pool`) can decide, but nothing here wraps a connection in one, honours
   `set_busy_timeout` with a deadline, or cancels a running statement.
5. **Transactions are deferred, not isolated.** `Conn.transaction` issues `BEGIN` (deferred)
   and `Conn.transaction_immediate` issues `BEGIN IMMEDIATE`; there is no
   `BEGIN` with an isolation level or a read-only transaction, and no cross-connection
   deadlock detection. `Conn.savepoint` nests but is not tracked at compile time, so scope
   11's "compile-time capabilities" are still open.
6. **No migration or introspection surface.** `Conn.script` runs a file of statements;
   catalog reads, `PRAGMA table_info` decoding and drift detection belong to scopes 14
   and 15.
7. **Materialized and streamed reads.** `Conn.all` retains the whole result.
   Use `Conn.stream` or `Conn.stream_sql` to visit one row at a time. Return
   `Flow.Stop` to release the statement early. The connection owns the cursor.
8. **`Exec.rows` is zero on the bound-write path.** The engine returns a change count for
   `exec_params`, not a row count, so only `Conn.script` and the read paths fill it.
   Documented on the struct; a caller must test `changes` after a bound write.
9. **No negative compile tests.** Refusals are runtime `Error` values asserted in tests;
   there is no test that a *mis-shaped* call fails to compile, which is scope 20's job.
10. **No benchmarks.** The performance claims above are structural (scan once, positional
    decode, no reflection) and are verified by tests that fail if the work is repeated, not
    by timings. Scope 19 owns the gates in docs/PLAN.md.
