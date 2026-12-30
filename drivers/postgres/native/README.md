# bf_postgres

Borm’s `bf_postgres` package uses the Blood 0.0.27 `pg` wire driver and `pool`. It covers
running statements on a connection the caller owns, pooling, the prepared cache, deadlines,
cancellation, cursor streaming, `COPY` and pipelining. Query building, migrations and typed decoding
live in other work areas; this package holds no schema knowledge and does no reflection.

Dependencies come from the released `v0.0.27` tag and are pinned in the [workspace lockfile](../../../package.lock) (`pg`, `pool`, `crypto`, `tls` and transitive `tls.io`). The manifest grants the driver only `.Clock .Fs .Net .Random`, plus the
workspace grant for `pg` to use `tls.io`.

Provide `tls.Tls` at the application root for connection I/O and
`crypto.Crypto` for connection setup, including SCRAM. Disposable plaintext
tests use `tls.Disabled` with `sslmode=disable`. Examples using
`crypto.Unaudited` or `tls.Unaudited` are for development only.
Blood 0.0.27 marks those providers as unaudited and unsuitable for production.

See [Choosing an adapter execution path](../../../docs/adapter-performance.md) for typed cursor reads, binary COPY, adaptive admission and bulk operations.

## Surface

| File | Covers |
| --- | --- |
| `exec.blood` | `connect`, `open`, `exec`/`query` on a `Stmt`, `exec_sql`/`query_sql`, `plan`, `raw`, `exec_once`/`query_once`, `is_usable`, `cached_stmts`, `clear_cache`, `check_idle` |
| `plan.blood` | `$n` scanning (`Plan`, `PlanError`), the prepared-cache key `StmtId`, `Stmt.of`, `Stmt.ordered` and `Stmt.stamped` |
| `bind.blood` | ordered native binds: `null`, `text`, `bytea`, `i64`, `u64`, `i32`, `i16`, `flag`, the `opt_*` forms, `raw` for the driver's rich types |
| `pool.blood` | `Pool` and the linear `Lease` over `pool.Pool<pg.Conn>`, `open`/`open_reset`, `open_checked`/`open_checked_reset`, `acquire`/`release`/`discard`/`with`, `exec`/`query`, `stats`, `evict`, `close` |
| `deadline.blood` | `Deadline`, `set_timeout`, `with_timeout`, `with_deadline` |
| `cancel.blood` | `cancel`, `cancel_on`, `terminate`, `terminate_on` |
| `sqlstate.blood` | `sqlstate_of`, `query_cancelled`, `unique_violation`, `deadlock`, ... and the code constants |
| `codec.blood` | `text_i64`, `text_bool` and `text_str` read required fields by zero-based position from text-format pg rows |
| `stream.blood` | `Cursor.open`/`fetch`/`finish`/`abort`, `CursorOpen`, batch reads off a server-side cursor |
| `typed_stream.blood`, `pool_stream.blood` | `Cursor.read`, `Cursor.read_described`, `Pool.fold` |
| `copy_in_stream.blood`, `export.blood` | `copy_in_stream`, `export_table_stream` |
| `binary.blood`, `copy_frame.blood` | Binary field readers and `copy_out_binary_stream` |
| `adaptive.blood`, `auto_pipeline.blood`, `bulk.blood` | `Adaptive`, `auto_exec`, `auto_query`, `Bulk.insert` |
| `copy.blood` | `copy_in`, `copy_out`, `copy_out_stream`, `copy_rows`, `copy_table` |
| `batch.blood` | `Batch` (linear) with `add_exec`/`add_query`/`add_*_sql`/`add_raw`, `run`, `run_checked`, `affected`, `failed` |

SQL is never rewritten: PostgreSQL already speaks `$1..$n`, and binds are positional, so a plan records
the placeholder count and the cache key only. `raw` stays available on every path, so a typed escape
hatch and an untyped one run on the same connection and inside the same transaction.

## Two call paths

For SQL assembled in placeholder order, `Stmt.ordered(move sql, binds)`
takes ownership of the string and checks that each placeholder occurs
once in sequence. A repeat or permutation returns `PlanError.OutOfOrder`.
Keep using `Stmt.of` for queries that intentionally reuse a parameter.

`exec`/`query` take a planned `Stmt`, and their body is one call into `pg`: the plan's text, its hash
and the driver's own cache policy go straight through, so reusing a `Stmt` skips scanning and hashing the query text. `exec_sql`/`query_sql` scan and hash the text on every call and report a plan
fault as `pg.Error`, which is the price of not holding a `Stmt`.

## Tests

Run these commands from the repository root.

```sh
make native
make pg-matrix
```

The matrix runs the driver tests on PostgreSQL 17, 18 and 19 with verdict caching
disabled. It also runs the [version-aware example](../../../examples/versions/main.blood)
on each major. The runner creates `bf_fixture_driver` in a temporary loopback
cluster, sets `BF_PG_TEST_URL` and removes the cluster at exit. The tests rewrite
tables and cancel or terminate their own test sessions. Use the disposable runner.

## Allocation budgets

[The budget tests](queries/perf_tests.blood) apply the same 17-allocation ceiling to a
single bound key lookup through `pg.Conn.query`, `bf_postgres.query` and
`bf_postgres.query_sql`. A separate eight-iteration planning loop has a zero
heap-growth budget. The instrument can omit short string copies. These tests
establish bounds for those operations only. They do not measure latency,
throughput or total bytes copied.

`Plan.of` tracks up to 1,024 ordered parameters. For larger statements,
`Stmt.stamped` requires a trusted precomputed key and arity and skips validation.

## Gaps

- **Cancellation is SQL-level.** `pg` exposes no `CancelRequest` packet (the per-connection secret key
  stays private to the driver), so `cancel`/`terminate` call `pg_cancel_backend`/`pg_terminate_backend`
  over a second connection. A statement that never reached the backend — a stalled connect or TLS
  handshake — cannot be cut short by this package.
- **Deadlines are server-side.** `with_timeout` writes `SET LOCAL statement_timeout` into the same
  simple query that opens the block; a stuck socket is not bounded by it. The body therefore runs inside
  a transaction the helper owns, and it needs a connection that is currently idle.
- **Streaming is batched.** `Cursor` issues `DECLARE` once and one `FETCH` per batch, so a row arrives
  with its batch, not as a row-level stream; `fetch` is a round trip.
- **No scope-8 codecs.** `bind` covers text, `bytea` in hex, integers, booleans and `NULL`, plus `raw`
  for an explicit OID. Decimal, UUID, timestamps, JSON/JSONB, arrays and enums go through the driver's
  own `to_param` conversions, which this package does not wrap or test.
- **TLS.** The disposable clusters use `sslmode=disable`. The TLS path is untested
  and Blood TLS remains pre-alpha.
- **Performance.** The p50, p95, p99 and throughput gates require separate benchmarks.

## Reading required text-format fields

For a fixed projection, pass each row of a `pg.QueryResult` directly to the
field readers. For example, `text_i64(row, 0)?` parses the first column.
When a large text field is the last value needed, `into_text_str(move row, 1)?`
consumes the row and passes the selected buffer to the UTF-8 decoder.
To transfer several fields from one row, use `take_text_str(mut row, 1)?`.
It leaves other column indexes intact. The selected slot becomes NULL even
if UTF-8 validation fails. Use `text_str` when you need to retain the bytes.
Missing columns, SQL NULL and malformed values raise `pg.Error.Codec`.
Use the described codec path for nullable columns or binary formats.
These readers depend on the caller's knowledge of projection order and
wire format. They skip the intermediate vector of strings. Short signed
integers and PostgreSQL booleans can be read without a heap allocation.

Cursor declarations use the unnamed statement because each cursor name
is unique. Opening a stream leaves the prepared cache available for
reusable statements.

## Pool construction and URL checking

`Pool.open` and `Pool.open_reset` keep the connection string and parse it when
an acquire opens a new connection. A mistyped URL therefore builds a pool and
fails later, on the first `acquire`, as a `pg.Error.Config` alongside the
network failures.

`Pool.open_checked` and `Pool.open_checked_reset` parse the URL first, so the
same `pg.Error.Config` is reported at construction. Nothing else changes: no
name is resolved, no socket is opened, and a well-formed URL for a server that
is down still builds a pool that fails on acquire. Use them where the string
comes from configuration or user input and a bad target should stop a startup
rather than the first query.

## Pool session isolation

`Pool.open` runs `DISCARD ALL` on each healthy return, including after
`Pool.settle`. This adds one round trip. The next borrower gets default
session settings and prepares statements again on demand. A failed reset
retires the connection and increments `reset_failures`.

Use `Pool.open_reset` to opt into a different policy. `Reset.Params` runs
`RESET ALL` and retains prepared statements, temporary objects and role
changes. `Reset.None` leaves session cleanup to the caller. With
`Reset.Custom(sql)`, the caller supplies cleanup SQL and the pool clears
the local prepared cache. Cleanup must leave the connection idle.

### Repeated text binds

Keep one `TextParams` per sequential worker. For a known arity,
`reset_for(count)` reserves parameter slots without exposing old values.
Payload buffers can still grow when you bind larger values. When no buffer is available for reuse,
Borm reserves the text byte length, one byte for a boolean, or enough space
for any signed 64-bit integer. Empty text stays distinct from SQL NULL.
For a variable arity, call `reset()` before each
statement, append values in placeholder order with `push_int`, `push_bool`, `push_text`
and `push_null`, then pass `params()` to `query` or `exec`. The borrowed
slice contains only the current statement's parameters. Pipelines still
need owned parameters. Binding SQL NULL detaches the previous byte buffer.
Each worker retains at most one such spare for the next slot needing storage.
When the first parameter repeats an integer, the worker reuses its decimal
bytes. Binding a different type in that position clears the cached integer.
Reset retains capacity and may retain the first integer and previous bytes. Drop the buffer after an unusually large request or when changing
tenants. Reset does not securely erase data.

### Repeated result sets

If the caller needs only a summary, use
`decode_fold(move rows, initial, step)?`. The callback updates the
accumulator in input order and consumes each row. No vector of typed
records is built. An empty result returns the initial value. On error the
remaining rows and partial accumulator are discarded. Side effects of
earlier callback calls persist. The driver has already buffered the wire
rows. Use a cursor to limit how many wire rows are held at once.

When you also need a total or checksum, use
`decode_fold_into(mut out, move rows, initial, read)?`. The reader updates
the accumulator and returns each typed row in input order. A successful
call returns the final accumulator and stores the complete result in
`out`. An empty input returns the initial value. A decode failure clears
`out` and discards the accumulator.

Use `decode_into<T, E>(mut out, move rows, read)` to replace the contents
of a caller-owned `Vec<T>`. The callback takes ownership of each driver
row and may fail with E. The vector is empty after an error or a zero-row
result. Capacity is retained across calls, so drop the vector when a
large result is unlikely to recur. The driver still buffers its wire rows.

## Checked batches

Queue statements whose parameters are known up front and call
`move batch.run_checked(mut conn)?` for ordered results in one round trip.
The first server error propagates with its SQLSTATE. PostgreSQL skips
remaining statements until Sync. Use `run` to inspect individual slots.

Without transaction control, statements share an implicit transaction.
A client decoding error after Sync cannot undo committed writes. For
validation before commit, start an explicit transaction, check the results,
then commit or roll back. The caller owns that transaction throughout.

## Decode errors

Text and binary readers include the [shared codec code](../../../shared/codecs/bad.blood)
in `pg.Error.Codec` messages. For example, `[invalid_utf8]` identifies invalid
text in either format. Use the code for grouping errors and keep the rest
of the message for troubleshooting.
