# bf_postgres

Borm’s `bf_postgres` package uses the Blood 0.0.25 `pg` wire driver and `pool`. It covers
running statements on a connection the caller owns, pooling, the prepared cache, deadlines,
cancellation, cursor streaming, `COPY` and pipelining. Query building, migrations and typed decoding
live in other work areas; this package holds no schema knowledge and does no reflection.

Dependencies come from the released `v0.0.25` tag and are pinned in the [workspace lockfile](../package.lock) (`pg`, `pool`, and
transitively `tls`/`tls.io`). The manifest grants the driver only `.Clock .Fs .Net .Random`, plus the
`Grant`s `pg` needs for its optional TLS upgrade.

## Surface

| File | Covers |
| --- | --- |
| `exec.blood` | `connect`, `open`, `exec`/`query` on a `Stmt`, `exec_sql`/`query_sql`, `plan`, `raw`, `exec_once`/`query_once`, `is_usable`, `cached_stmts`, `clear_cache`, `check_idle` |
| `plan.blood` | `$n` scanning (`Plan`, `PlanError`), the prepared-cache key `StmtId`, `Stmt.of` and `Stmt.stamped` |
| `bind.blood` | ordered native binds: `null`, `text`, `bytea`, `i64`, `u64`, `i32`, `i16`, `flag`, the `opt_*` forms, `raw` for the driver's rich types |
| `pool.blood` | `Pool` and the linear `Lease` over `pool.Pool<pg.Conn>`, `acquire`/`release`/`discard`/`with`, `exec`/`query`, `stats`, `evict`, `close` |
| `deadline.blood` | `Deadline`, `set_timeout`, `with_timeout`, `with_deadline` |
| `cancel.blood` | `cancel`, `cancel_on`, `terminate`, `terminate_on` |
| `sqlstate.blood` | `sqlstate_of`, `query_cancelled`, `unique_violation`, `deadlock`, ... and the code constants |
| `codec.blood` | `text_i64`, `text_bool` and `text_str` read required fields by zero-based position from text-format pg rows |
| `stream.blood` | `Cursor.open`/`fetch`/`finish`/`abort`, `CursorOpen`, batch reads off a server-side cursor |
| `copy.blood` | `copy_in`, `copy_out`, `copy_rows`, `copy_table` |
| `batch.blood` | `Batch` (linear) with `add_exec`/`add_query`/`add_*_sql`/`add_raw`, `run`, `affected`, `failed` |

SQL is never rewritten: PostgreSQL already speaks `$1..$n`, and binds are positional, so a plan records
the placeholder count and the cache key only. `raw` stays available on every path, so a typed escape
hatch and an untyped one run on the same connection and inside the same transaction.

## Two call paths

`exec`/`query` take a planned `Stmt`, and their body is one call into `pg`: the plan's text, its hash
and the driver's own cache policy go straight through, so reusing a `Stmt` skips scanning and hashing the query text. `exec_sql`/`query_sql` scan and hash the text on every call and report a plan
fault as `pg.Error`, which is the price of not holding a `Stmt`.

## Tests

Run these commands from the repository root.

```sh
make native
make pg-matrix
```

The matrix runs 59 driver tests on PostgreSQL 17, 18 and 19 with verdict caching
disabled. It also runs the [version-aware example](../examples/versions/main.blood)
on each major. The runner creates `bf_fixture_driver` in a temporary loopback
cluster, sets `BF_PG_TEST_URL` and removes the cluster at exit. The tests rewrite
tables and cancel or terminate their own test sessions. Use the disposable runner.

## Allocation budgets

[The budget tests](perf_tests.blood) apply the same 17-allocation ceiling to a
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
Missing columns, SQL NULL and malformed values raise `pg.Error.Codec`.
Use the described codec path for nullable columns or binary formats.
These readers depend on the caller's knowledge of projection order and
wire format. They skip the intermediate vector of strings. Short signed
integers and PostgreSQL booleans can be read without a heap allocation.

Cursor declarations use the unnamed statement because each cursor name
is unique. Opening a stream leaves the prepared cache available for
reusable statements.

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
