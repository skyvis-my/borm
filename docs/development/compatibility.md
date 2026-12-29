# Compatibility evidence

Borm supports only Blood 0.0.26. The workspace pins this version and
the Makefile checks the active compiler before building native targets.
Run `make check` for the library, native examples and database probes.

## Upgrading from Blood 0.0.25

Select Blood 0.0.26, run `make toolchain` to refresh the local SQLite engine,
then run `blood pkg fetch` from the checkout root. Use `--frozen` after the first fetch.

Typed streaming callbacks now require `std.Storable` for decoded values in
PostgreSQL, SQLite, MySQL and D1. PostgreSQL also requires it for the accumulator
and decoder error, and SQLite for the decoder error. Generic callers must carry
these bounds when forwarding values to the streaming APIs.

The SQLite adapter reports an unknown column as `sql.Error.Usage`. A query
that runs successfully but omits a field required by the row decoder still
returns `sql.Error.Decode`.

## What the tests establish

| Surface | Positive case | Negative case | Scope |
| --- | --- | --- | --- |
| Generic dispatch | Typed id and inferred row, one callback per call | Propagates a missing row and rejects a string id | `make native`, `tests/scripts/negative.sh --native` |
| JSON derive | Compiled Notice encoder | No JSON validation claim | `make native` |
| PostgreSQL | Default, null, bound Unicode, returning, update and delete | Duplicate key and required field, recovery via savepoint | `make oracle`, upstream SQL only |
| [MySQL 8](../../drivers/mysql/native/README.md) | Creation DDL, prepared CRUD, rollback, binary and Unicode round trips | Bind-count mismatch and connection reuse | `make mysql-native`, disposable MySQL 8.0 |
| SQLite | Same probes on an in-memory database | Same constraints and recovery | `make oracle`, upstream SQL only |
| D1 | Bound parameters, atomic batches, sessions and bookmarks | Rollback and preflight rejection | `make d1-worker` on local workerd only |

Blood 0.0.25 rejected inference of a fourth generic parameter for a callback
with a polymorphic failure set in the dispatch helper. Returning an inferred
`Result` keeps the same three type parameters for fallible and infallible
callbacks. Generated queries can call a driver directly. The example's
callback is a fixture and does no I/O.

## Upstream inventory

The four JSON files in this directory list named TypeScript exports from
the package root, PostgreSQL, SQLite, query builders, D1, node-postgres,
migrators and the available Kit API entry points. They do not enumerate
every overload or establish parity. Keep the stable pair (ORM 0.45.4 and
Kit 0.31.11) separate from the 1.0.0-rc.6 pair.

To regenerate, create a temporary directory, install TypeScript 5.9.3
there and unpack each named npm tarball under `NAME@VERSION/package`.
Run `node tools/maintenance/inventory.cjs /path/to/temp` from this checkout.
`tools/maintenance/upstream` regenerates both dialect fixtures from the two local
TypeScript schemas after moving aside the old stable and rc directories.
Expect new snapshot UUIDs and timestamps. Stable Kit writes a journal and
table dictionaries. The RC writes a timestamped directory and a flat
array of DDL entities. The SQL differs in explicit primary key nullability
and PostgreSQL index spelling. The behavior probes run both variants.

## Design references

- [Drizzle](https://github.com/drizzle-team/drizzle-orm) and [drizzle-rs](https://github.com/themixednuts/drizzle-rs) inform schema declaration, queries and migrations.
- [Blood](https://github.com/anomalyco/blood) and [workers-rs](https://github.com/cloudflare/workers-rs) inform native capability boundaries and the asynchronous host interface.
- [sqlc](https://github.com/sqlc-dev/sqlc), [SQLx](https://github.com/launchbadge/sqlx) and [Diesel](https://github.com/diesel-rs/diesel) inform ahead-of-time query generation, offline checks and typed projections.
- [Kysely](https://github.com/kysely-org/kysely) motivates explicit SQL escape hatches. [Atlas](https://github.com/ariga/atlas) separates schema comparison from versioned execution. [pgx](https://github.com/jackc/pgx) distinguishes physical connections from pools.

## PostgreSQL compiler probe

On macOS arm64 with PostgreSQL 14.25, Blood 0.0.25
resolved six first-party dependencies, checked and linted
the source, built the native products example and returned the expected row
over a local SCRAM-authenticated connection. This exercises `@derive(sql.Row,
std.Json)`, nullable decoding and the pool. It measures no latency overhead.
