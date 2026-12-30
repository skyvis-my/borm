# Fixture helpers, SQL parity and the D1 boundary

`bf_testing` is a Blood 0.0.27 package under `tests/support/`. It depends on
`sql`, `sql.pg`, `pg`, `bsqlite`, `pool`, `tls` and `crypto`, and on nothing from the other
Borm scopes: the schema it applies is synthetic, so a fixture failure
always points at the fixture layer rather than at a product migration.

## Ordered SQL contract

PostgreSQL statements carry `$1..$n`. SQLite and D1 statements carry
`?1..?n`. Both are dense, ascending and positional: one placeholder per
bind, in bind order.

`sql` renders `$1..$n` for PostgreSQL but a bare `?` for SQLite, so the
SQLite path is normalised here before it is checked. `number_binds` gives
each hole its ordinal in the target backend's syntax and refuses a hole
that disagrees with its own position. `scan_placeholders` skips string
literals, quoted identifiers, line and block comments and PostgreSQL
dollar-quoted bodies, then refuses a bare `?`, `$0`, a repeat, a gap, a
reordered run, a mixed head and an unterminated run. `check_ordered_binds`
adds the bind-count comparison. `render_query` and `render` return a
`Rendered` (text plus binds in order), which is the unit every parity
assertion compares.

## Disposable databases

Use `SqliteFixture.memory()` for an empty SQLite database. To reuse setup,
call `bootstrap()`, insert any seed rows, then call `snapshot()` outside a
transaction. Each `SqliteFixture.memory(image)` opens an independent writable
copy. Its `path` is empty. Close each fixture, including the seed.

```blood
let seed = SqliteFixture.memory()?
defer { SqliteFixture.close(move seed) }
seed.bootstrap()?
let image = seed.snapshot()?
let copy = SqliteFixture.memory(image)?
defer { SqliteFixture.close(move copy) }
assert copy.has_table(USERS)?
```

For persistence and cleanup tests, `SqliteFixture.tempfile(prefix)` creates
a temp directory holding one database file. The file
materialises on the first write and is removed by `close`, including on the
failure path. `SqliteFixture.with` scopes a fixture to a closure so no call
path can leak the handle.

PostgreSQL is opt-in and gated. `BORM_PG_URL` names the only database
this package will write to; it is never defaulted. `assert_disposable_pg`
refuses a URL without a database name, a non-PostgreSQL scheme, and any
database that does not begin with `bf_fixture_` — before a socket is
opened. `pg_plan` makes the same decision from environment text alone, so a
suite can report "not configured" without importing network layers.
Refusals and skip messages carry the host and database name but never a
password: `redact_url` replaces userinfo with `***`.

The [PostgreSQL verification runner](../../tools/verify/postgres) creates `bf_fixture_native`
inside a disposable cluster. The onboarding example gets a separate
`bf_fixture_example` database.

## D1 is not SQLite

D1 accepts `?1` binds and renders through the same `sql.Dialect`, so a
renderer cannot tell the two apart — the fixtures prove that with a
`DialectCaps` comparison. Textual agreement is portability, not evidence
about a Worker binding.

| live run | about Postgres | about Sqlite | about D1 |
| --- | --- | --- | --- |
| SQLite fixture | `NotRun` | `Live` | `SqliteStandIn` |
| PostgreSQL fixture | `Live` | `NotRun` | `NotRun` |

`d1_sqlite_parity` returns `Coverage.SqliteStandIn` even when the two
statements match exactly, `parity_touches_d1` distinguishes a pair that
spans D1 from one that proves it, and `assert_d1_evidence` refuses any
claim about D1 that is not `Coverage.Live`. A real D1 run needs a Worker
binding and a remote or local Miniflare database; it is out of scope here.

## Run the checks

From the workspace root, use these targets.

- `make native` runs the workspace tests, including the 46 fixture cases.
- `make fixtures` checks seven expected compiler diagnostics in a temporary
  workspace, runs the SQLite stand-in demonstration and runs the onboarding
  example against SQLite and a disposable PostgreSQL database.
- `make pg-matrix` runs the fixture and driver suites on PostgreSQL 17, 18
  and 19 without cached verdicts.
- `make d1-worker` exercises [the separate local Worker harness](../../drivers/d1/README.md).

## What this does not cover

Nested block comments and `E'...'` escape strings are scanned with standard
quote rules. Only `Null`, `Bool`, `Int`, `Real` and `Text` reach a
PostgreSQL server as binds; `Bytes` and `Ext` are refused rather than
guessed. Transactions, pool reuse after a server-side close, failover, COPY
and cancellation are not exercised here. `D1` coverage can never be booked
by this package. MySQL and DuckDB placeholders are outside the contract
above.

One toolchain limit is worth knowing: on 0.0.25 a `priv` struct field is
still readable from a sibling namespace inside the same package, so the
connection and temp directory behind `SqliteFixture` are protected by
convention and by tests rather than by the compiler. `priv` functions are
unreachable from outside, which is what `negative/priv_helper.blood` pins.
