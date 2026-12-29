# tools/database

Disposable-database harnesses and the `borm prepare` verifier. `bin/borm prepare …` runs
`tools/database/prepare`; `with-postgres`, `with-mysql` and `cert-*` start a private instance
and run one command inside it. Nothing here connects to an application database.

## borm prepare

Compiles every generated query against a disposable database and records what the engine
reported. Statements are prepared and described only — no query returns rows, and no write
commits — so a schema change that breaks SQL fails the check instead of touching data.

```sh
bin/borm prepare --config features/generate-queries/codegen/fixtures/codegen.json \
  --schema features/generate-queries/codegen/fixtures/blog.pg.sql --out build/blog.prepared.json
```

| Option | Effect |
| --- | --- |
| `--engine postgres\|sqlite\|mysql` | disposable database to compile against (default `postgres`) |
| `--config FILE` | generator config whose `--describe` contracts are verified |
| `--schema FILE` | trusted DDL for `--engine`, repeatable, applied in order |
| `--migrate FILE` | trusted migration SQL, rehearsed on the same database after `--schema` |
| `--manifest FILE` | re-check a previous cache against the schema `--schema` plus `--migrate` produces, writing nothing |
| `--out FILE` | cache to write (default `borm.prepared.json`), recording the engine it was verified on |
| `--check` | repeat the live verification and fail if the cache no longer matches |
| `--offline` | compare inputs and cache consistency without a database |

`--config` and `--manifest` are alternatives: the first generates contracts from a config, the
second reuses the queries an earlier run verified. `--migrate` with `--manifest` is the pre-deploy
rehearsal, which names a dropped column, a widened `SELECT *` or a narrowed type before anything
runs in production. A failed run writes no cache, and reusing a cache across engines is refused.

The generator bakes `$n` markers for PostgreSQL, `?n` for SQLite and anonymous `?` for MySQL.
`prepare` rewrites the manifest's PostgreSQL text with the same masking rules as the generator's
scanner, so `$1` inside a string literal or a comment stays data.

## What each engine can check

| Engine | Reports | Cannot check |
| --- | --- | --- |
| PostgreSQL | parameter OIDs, result types, labels, source-column nullability | expression nullability, join behavior |
| SQLite | compile errors, marker slots, labels, declared column text, base-column nullability | expression types, and any value metadata for literals, `NULL` and casts |
| MySQL 8.0 | compile errors through `PREPARE`, marker slots, and labels, types and nullability from `SHOW COLUMNS` on a view over the statement | parameter types, so slots are checked by count and position only |

SQLite and MySQL are matched by declared type name through the generator's own mapping table.
MySQL stores no boolean or uuid, so `tinyint(1)` satisfies `Boolean` and `char(36)` or
`binary(16)` satisfies `Uuid`; `unsigned` and array types map to nothing and are reported rather
than skipped. `RETURNING` fails on MySQL, which is the dialect gap, not a tool gap.

`--engine sqlite` loads libsqlite3 through ctypes, so it needs no harness and no server.
`--engine mysql` runs under `tools/database/with-mysql`, so it needs MySQL 8.0 binaries
(`MYSQL_80_BIN`). Both apply your DDL verbatim: give each engine its own schema file.

## Checks

```sh
tools/verify/test-prepare           # PostgreSQL path
tools/verify/test-prepare-dialects  # SQLite and MySQL, rehearsal and manifest re-checks
```

`make prepare-check` runs both scripts. The dialect script builds its own fixtures under
`/tmp`, asserts the marker rewrite against the SQL the generator emits, and skips its MySQL section
when no 8.0 server binaries are present.
