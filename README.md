# Borm

[Documentation](https://skyvis-my.github.io/borm/guides.html) · [Run Blood in your browser](https://skyvis-my.github.io/borm/#playground) · [Interactive benchmarks](https://skyvis-my.github.io/borm/overview.html#benchmarks) · [Quickstart](#run-a-typed-query) · [Compatibility](docs/compatibility.md) · [Typed SQL workflows](docs/typed-workflows.md) · [Adapter performance](docs/adapter-performance.md)

Borm is an experimental database toolkit for **Blood 0.0.25**. Build
typed queries for PostgreSQL, [MySQL 8](mysql/README.md), SQLite and Cloudflare D1, generate binders
and decoders, and review migrations before applying them.

## Upgrading from Bloodflow

Use `bin/borm` and change package references from `bloodflow` to `borm`,
including `bloodflow_codegen` to `borm_codegen`. New projects use `borm.json`
and `BORM_DB_URL`. Existing projects can keep `bloodflow.json` or
`bloodflow.config.json` and their configured `dbEnv`. Borm prefers the new
filenames when both are present in the same directory.

Borm reads legacy snapshots and writes `borm.snapshot`. Upgrade readers before
sharing new snapshots. Keep existing migration tables and SQLite lock files
in place so migration history and locking continue to work.

## Prepared PostgreSQL performance

All nine prepared read cases stayed within the **1% p95 overhead budget**
against raw Blood pg. Across 3.6 million timed reads, the largest median
increase was **+0.36%** and the highest upper bound of the individual 95%
intervals was **+0.67%**.

| PostgreSQL | Key lookup | 10 rows | Branch join |
|---|---:|---:|---:|
| 17.12 | −0.12% | −0.15% | +0.26% |
| 18.7 | +0.17% | −0.02% | +0.20% |
| 19.0 | −0.24% | +0.36% | −0.10% |

These are median paired p95 changes on warm, local pgbench data. Each
client ran the same key on the same connection in alternating order.
See the [paired confidence intervals](comparison/parity.md) and the
[separate comparison with Bun and Drizzle](comparison/results.md).
These figures exclude writes, concurrent traffic, additional codec work
and other database engines.

The [acceptance plan](PLAN.md) tracks the intended surface. The
[compatibility notes](docs/compatibility.md) distinguish tested behavior from targets.
Blood cryptography and TLS are pre-alpha. Use synthetic data and disposable databases.

## Broader workload measurements

The [12-workload suite](benchmarks/README.md) ran 75,600 samples across five
client paths. All equal-work checks passed. The broader latency and rate
diagnostic failed on each PostgreSQL major. [Explore the measurements](benchmarks/results.md)
for inserts, bulk writes, JSONB, transactions and large reads. Use
`make bench-matrix` for PostgreSQL and `make bench-d1` for local D1.

## Run a typed query

Borm supports only Blood 0.0.25. Install it with Clang 16 or later and PostgreSQL with `initdb`, `psql`
and `pg_ctl` on PATH. Run as a regular user. The disposable PostgreSQL harness uses OpenSSL to generate a temporary password.

```sh
blood pkg fetch
make catalog
```

This builds [the native example](examples/catalog/main.blood), creates a fresh
loopback PostgreSQL cluster with a random password, applies DDL from the [Blood schema](examples/catalog/ddl.blood), inserts a row with the [mutation builder](mutations/README.md), reads it back with the [SELECT builder](select/README.md) through the Blood SQL pool and removes the cluster.
It also runs a [parameterized range lookup](examples/catalog/expressions.blood)
with [typed expressions](expressions/README.md). Run `make compound` to execute
the same lookup with SQLite numbered parameters.
Expect `{"id":42,"title":"Welcome","detail":null}`. The example exercises
the underlying driver and derived decoder directly.

## Local verification

```sh
make check
```

Install the SQLite command-line client (3.38 or newer) for the reference checks. The negative compiler test prints an expected type error.
The PostgreSQL and SQLite reference tests execute checked-in migrations from
both Drizzle versions. No Cloudflare credentials are required for those tests.

## Connection recovery

For concurrent reads, see the [pool sizing sweep](benchmarks/README.md#concurrent-pool-sizing) and run `make pool-sweep`.

Run `make chaos` to exercise the supported databases in sequence. It uses
disposable instances and local workerd. Supply `PG17_BIN`, `PG18_BIN`,
`PG19_BIN`, `MYSQL_80_BIN`, `WORKERD` and `BLOOD_WASM_LD` when the binaries
are outside the paths used by the existing test runners. A missing engine
fails the run.

| Target | Connection strategy and fault |
| --- | --- |
| `make chaos-pg` | PostgreSQL 17, 18 and 19 each run all five [benchmark adapters](benchmarks/README.md). Each serial adapter owns a one-slot pool. Eight division-by-zero errors must each be followed by a successful lookup on the original backend. The text adapter keeps its cache empty and the other four keep prepared statements. |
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
the [native driver tests](postgres/README.md) against a fresh database with
test verdict caching disabled. The runner finds
Homebrew and Debian installations or accepts `PG17_BIN`, `PG18_BIN` and
`PG19_BIN`. Each variable names the directory containing that major's
server and client binaries. See [version-aware queries](docs/postgres.md)
for the native API, fallback behavior and concurrency limits.

## Inspect a schema

Use [bf_introspect.pull](introspect/README.md) with the dialect, database URL and schema. Run `make introspection` to test catalog reads, validation
and schema reconstruction against disposable databases.

## Compile static queries

Run `make codegen` to check the committed output, run the generator tests
and execute the [generated email lookup](examples/generated/main.blood)
against disposable PostgreSQL and in-memory SQLite. To change the queries,
edit the [input groups](codegen/fixtures/codegen.json) and run the
[offline generator](codegen/tool/README.md) before committing.

## Import Drizzle snapshots

Use [`bf_snapshots.load`](snapshots/README.md) with a snapshot file or migration
directory. Pass the canonical JSON to `bf_diff.plan`.
Run `make snapshots` to test import, canonical serialization and migration
replay with the [upstream fixtures](fixtures/upstream). The catalog test
covers Kit 0.31.11 and 1.0.0-rc.6 on SQLite and PostgreSQL.

## Plan schema changes

Use [`bf_diff.plan`](diff/README.md) with the result of `bf_introspect.pull` and
a target schema. Each step includes SQL, a reason and a destructive-change
flag. Review the plan before execution. The planner currently covers tables,
columns, keys and indexes. It does not compare views, triggers or sequences.

Run `make schema-diff` for disposable PostgreSQL and SQLite tests.
`make pg-matrix` also checks live plans on each supported PostgreSQL major.

## Apply migrations

Use [the migration engine](migrate/README.md) with a SQLite path, PostgreSQL URL
or [MySQL URL](mysql/README.md#migrations-and-introspection). Run `make migrations` to exercise adoption of an existing
catalog, upgrades, replay, checksum drift and recovery from a failed migration.
Run `make mysql-migrations` for the MySQL CLI workflow, including catalog
introspection and SQL replay on a disposable MySQL 8 server.

## Try the fixtures

Run `make fixtures` for the [onboarding example](testing/README.md) and
seven compile-time rejection checks. The example uses disposable PostgreSQL
and SQLite databases. The D1 stand-in demonstrates why a passing SQLite
test alone cannot establish Worker compatibility.

## Native SQLite

Run `make sqlite-native` for the [SQLite adapter](sqlite/README.md) and the
[in-memory catalog example](examples/catalog/local.blood).
It uses Blood’s `bsqlite` engine and needs no separate SQLite server.

## D1 Worker

Run `make d1-worker` with Node.js, `wasm-ld` and `workerd` on PATH.
The [Worker harness](d1/README.md) exercises a local D1 binding with
disposable data. It requires no Cloudflare credentials.

## D1 administration

Run `make d1-admin` for [D1 migration and catalog checks](d1kit/README.md).
The suite uses disposable SQLite files and a simulated HTTP endpoint.
It does not require Cloudflare credentials.

## Load related rows

Run `make eager` to exercise [eager relations](relations/README.md).
The example loads three levels in three SQL statements and applies a
separate limit to each author's posts.

## Request integration

Run `make host-check` to exercise [request scopes and ordered SQL](integration/README.md)
with synthetic data. The native probe checks tenant isolation, notices,
timeout recovery and query results against a handwritten SQL baseline.

## Compare PostgreSQL clients

Run `make compare-pg` for Borm, raw Blood pg and Drizzle on Bun against
the same pgbench data. See the [method and samples](comparison/README.md)
and [recorded results](comparison/results.md).
Use `make parity-pg` for the [paired p95 gate](comparison/parity.md) on the same connection across PostgreSQL 17, 18 and 19.

## Use the checkout CLI

Start in the checkout root with `sqlite3` and `psql` on PATH. This example uses a temporary SQLite project.

```sh
make cli-build
export PATH="$PWD/bin:$PATH"
cd "$(mktemp -d)"
export BORM_DB_URL=dev.db
borm init --dialect sqlite
borm check
borm generate
borm migrate
borm drift
borm verify
borm studio --query 'SELECT 1 AS probe'
```

Use `borm verify --live` to require a comparison with the configured database.
It exits with code 3 if the connection URL is missing or the comparison fails.
After an interrupted migration publication, rerun `borm generate` with the
same project and directory. Keep the SQL, snapshot, checksums and journal
together when moving or merging generated migrations.

Use `borm studio` to serve the local inspector on loopback. The inspector
handles one request at a time and defaults to read-only queries.
For PostgreSQL, use `init --dialect postgresql`, provide a disposable database
URL through the environment and give `verify --scratch-url` a separate empty
database. PostgreSQL `drift --against replay` creates and drops its own scratch
database, so the role needs `CREATEDB`. The default snapshot comparison
requires no such privilege. Run `make cli-check` in the checkout to test both workflows.

## Transactions

[The transaction examples](transactions/tx_tests.blood) show how to provide
`sql.Db`, `TxState.Live` and `InteractiveTx`, bind values and recover from a failed savepoint.
Provide one `TxState.Live` per database wiring and include `TxState` in helpers
that execute scoped statements or batches. Copies of a scope and queued batches
then reject writes after savepoint cleanup fails. A transaction scope also
expires at commit or rollback, even if the driver reuses its transaction ID.
Start D1 batches on the D1 binding. Exporting a transaction batch loses its
routing and raises `ExportInTx`.
Use the scope from the transaction handle for every statement in the unit of
work. Returning commits the outer transaction and failure triggers rollback.
If savepoint cleanup fails, the transaction must roll back even when the
callback catches the original error. Start a fresh transaction to retry.
D1 uses [batch submission](transactions/d1.blood) and has no interactive scope.

## PostgreSQL value decoding

Use [bf_codecs](codecs/README.md) for validated positional decoding, typed IDs,
exact numeric text, UUIDs, dates, timestamps, binary values, JSON and arrays.


## Website

Run `make site` from the checkout root with Blood 0.0.25 and `wasm-ld` on PATH.
Serve `build/site/` over HTTP. Open the root for the homepage, `guides.html` for the [guides](site/guide.txt) and
the Blood and SQL editors, or `overview.html` for the animated overview and benchmarks.
The older `docs/` URLs redirect to the corresponding guide.

The [browser compiler](site/blood-compiler.js) translates a subset of Blood
0.0.25 directly to WebAssembly in a fresh worker. A public function with
one `i64` argument receives each project's star count from the
[Borm SQLite adapter](site/play/demo.blood). A zero-argument function
runs once without a database. The SQL tab accepts a SELECT on the same sample data.

The browser supports `i64`, `bool`, local bindings, arithmetic, comparisons,
branches, loops and private helper functions declared before use. Use the
full toolchain for packages, strings, structs, effects and standard library calls.
Run `node site/test-play.mjs` after building to exercise the database module,
then `node site/test-compiler.mjs` to compare browser examples with native Blood.

The [Blood generator](site/main.blood) reads the benchmark reports and renders
the [documentation shell](site/docs.html) and [overview](site/template.html).
Verify the headline figures when replacing the reports.

GitHub Pages serves [Borm](https://skyvis-my.github.io/borm/) from the root of
the `gh-pages` branch of [skyvis-my/borm](https://github.com/skyvis-my/borm).
Publish only the static output of a clean `make site` build and `.nojekyll`.
