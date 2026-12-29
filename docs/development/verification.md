# Local verification

```sh
make check
```

For a focused check, use `make cli-check` for CLI behavior, `make catalog` for
typed queries, or `make native` for the full Blood suite with disposable PostgreSQL.
Plain `blood test` can omit live database coverage. To filter with a live server,
run `tools/database/with-postgres --tcp tools/verify/postgres native -k bf_migrate`.
Use `make eager` for relation loading, `make fixtures` for onboarding fixtures and
`make cli-check` for the CLI acceptance flow. These targets prepare the required
binaries and disposable databases. Run Blood commands serially in one checkout to avoid superseding another build.

Install the SQLite command-line client (3.38 or newer) for the reference checks. The negative compiler test prints an expected type error.
The PostgreSQL and SQLite reference tests execute checked-in migrations from
both Drizzle versions. No Cloudflare credentials are required for those tests.

Run `make bulk-plan` to compare a [planned bulk insert](../../examples/bulk/main.blood)
with the native PostgreSQL driver on a disposable cluster. The full `make check`
also runs this example.

## Documentation examples

Run `make docs-test` to reproduce the documentation job on pushes and pull requests.
Install Blood 0.0.26, Python 3.10+, PostgreSQL, MySQL 8, SQLite, Node.js, Bun
and Pandoc. The job needs network access to fetch packages. It builds a temporary
checkout and starts disposable database servers.

The [runner](../../tools/verify/docs/check.py) scans Markdown and the website
guide. It runs both sides of the named columns comparison and checks the rendered
examples against their source. It prepares or executes SQL, parses JSON and
syntax-checks JavaScript and shell blocks. Only the comparison's shell commands
run. Plain text and unlabelled output are skipped.

The [fixtures](../../tools/verify/docs/fixtures.py) supply missing context for
Blood fragments and exercise local examples. Remote D1 administration examples
are compiled only. Add a fixture when adding a Blood or SQL example. Unassigned
examples, unknown fence languages and skipped Blood tests fail the job.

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
| `make chaos-migrations` | Terminate the PostgreSQL migration session between two writes, first inside a transaction and then with per-statement commits. Verify rollback, interrupted history, confirmed recovery and replay. |
| `make chaos-sqlite` | Two handles share one temporary file. One holds a write lock while the other gets an immediate busy result, then retries after rollback. |
| `make mysql-native` | One MySQL 8.0 connection alternates rejected statements and successful writes, checks rollback and commit, and compares the isolated server's prepared statement count before and after. |
| `make d1-worker` | One local D1 session survives an atomic batch failure. The harness checks rollback, subsequent writes and bookmark continuation through the Wasm adapter. |

Run `make chaos-migrations` on its own with Python 3 and one local PostgreSQL
installation. The harness creates a temporary cluster and a dedicated fixture
database. A sequence survives rollback and triggers the disconnect only on
the first attempt. No timing delay or external database is required.

The transactional case must roll back the first write and retry cleanly.
The per-statement case must preserve that write, block automatic replay and
refuse unconfirmed recovery. Its first insert is deliberately idempotent.
Inspect committed changes before retrying a real migration. The test reruns
each completed migration and checks that its SQL did not execute again.

The PostgreSQL target also runs the native pool tests without cached verdicts.
A two-slot test holds one healthy lease while repeatedly exhausting the pool
and replacing the other connection. The cache reuse tests use `Reset.Params`
on dedicated connections. Keep the default full reset for unrelated borrowers.
These sizes match the simultaneous leases in each test. Choose production
capacity from measured concurrency and the server's connection budget.

## PostgreSQL versions

Run `make pg-matrix` to test PostgreSQL 17, 18 and 19. Each major runs
the [native driver tests](../../drivers/postgres/native/README.md) against a fresh database with
test verdict caching disabled. The runner finds
Homebrew and Debian installations or accepts `PG17_BIN`, `PG18_BIN` and
`PG19_BIN`. Each variable names the directory containing that major's
server and client binaries. See [version-aware queries](../postgres.md)
for the native API, fallback behavior and concurrency limits.

## Try the fixtures

Run `make fixtures` for the [onboarding example](../../tests/support/README.md) and
seven compile-time rejection checks. The example uses disposable PostgreSQL
and SQLite databases. The D1 stand-in demonstrates why a passing SQLite
test alone cannot establish Worker compatibility.

## Native SQLite

Run `make sqlite-native` for the [SQLite adapter](../../drivers/sqlite/native/README.md) and the
[in-memory products example](../../examples/products/local.blood).
It uses Blood’s `bsqlite` engine and needs no separate SQLite server.

## D1 Worker

Run `make d1-worker` with Node.js, `wasm-ld` and `workerd` on PATH.
The [Worker harness](../../drivers/d1/README.md) exercises a local D1 binding with
disposable data. It requires no Cloudflare credentials.

## D1 administration

Run `make d1-admin` for [D1 migration and catalog checks](../../features/evolve-schema/d1/README.md).
The suite uses disposable SQLite files and a simulated HTTP endpoint.
It does not require Cloudflare credentials.
