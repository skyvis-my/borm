# Local verification

```sh
make check
```

Install the SQLite command-line client (3.38 or newer) for the reference checks. The negative compiler test prints an expected type error.
The PostgreSQL and SQLite reference tests execute checked-in migrations from
both Drizzle versions. No Cloudflare credentials are required for those tests.

## Connection recovery

For concurrent reads, see the [pool sizing sweep](../../benchmarks/README.md#concurrent-pool-sizing) and run `make pool-sweep`.

Run `make chaos` to exercise the supported databases in sequence. It uses
disposable instances and local workerd. Supply `PG17_BIN`, `PG18_BIN`,
`PG19_BIN`, `MYSQL_80_BIN`, `WORKERD` and `BLOOD_WASM_LD` when the binaries
are outside the paths used by the existing test runners. A missing engine
fails the run.

| Target | Connection strategy and fault |
| --- | --- |
| `make chaos-pg` | PostgreSQL 17, 18 and 19 each run all five [benchmark adapters](../../benchmarks/README.md). Each serial adapter owns a one-slot pool. Eight division-by-zero errors must each be followed by a successful lookup on the original backend. The text adapter keeps its cache empty and the other four keep prepared statements. |
| `make chaos-sqlite` | Two handles share one temporary file. One holds a write lock while the other gets an immediate busy result, then retries after rollback. |
| `make mysql-native` | One MySQL 8.0 connection alternates rejected statements and successful writes, checks rollback and commit, and compares the isolated server's prepared statement count before and after. |
| `make d1-worker` | One local D1 session survives an atomic batch failure. The harness checks rollback, subsequent writes and bookmark continuation through the Wasm adapter. |

The PostgreSQL target also runs the native pool tests without cached verdicts.
A two-slot test holds one healthy lease while repeatedly exhausting the pool
and replacing the other connection. The cache reuse tests use `Reset.Params`
on dedicated connections. Keep the default full reset for unrelated borrowers.
These sizes match the simultaneous leases in each test. Choose production
capacity from measured concurrency and the server's connection budget.

## PostgreSQL versions

Run `make pg-matrix` to test PostgreSQL 17, 18 and 19. Each major runs
the [native driver tests](../../packages/runtime/postgres/README.md) against a fresh database with
test verdict caching disabled. The runner finds
Homebrew and Debian installations or accepts `PG17_BIN`, `PG18_BIN` and
`PG19_BIN`. Each variable names the directory containing that major's
server and client binaries. See [version-aware queries](../postgres.md)
for the native API, fallback behavior and concurrency limits.

## Try the fixtures

Run `make fixtures` for the [onboarding example](../../testing/README.md) and
seven compile-time rejection checks. The example uses disposable PostgreSQL
and SQLite databases. The D1 stand-in demonstrates why a passing SQLite
test alone cannot establish Worker compatibility.

## Native SQLite

Run `make sqlite-native` for the [SQLite adapter](../../packages/runtime/sqlite/README.md) and the
[in-memory catalog example](../../examples/catalog/local.blood).
It uses Blood’s `bsqlite` engine and needs no separate SQLite server.

## D1 Worker

Run `make d1-worker` with Node.js, `wasm-ld` and `workerd` on PATH.
The [Worker harness](../../packages/runtime/d1/README.md) exercises a local D1 binding with
disposable data. It requires no Cloudflare credentials.

## D1 administration

Run `make d1-admin` for [D1 migration and catalog checks](../../packages/schema/d1kit/README.md).
The suite uses disposable SQLite files and a simulated HTTP endpoint.
It does not require Cloudflare credentials.
