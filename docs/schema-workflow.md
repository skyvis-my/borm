# From schema to migration

## Inspect a schema

Use [bf_introspect.pull](../features/inspect-schema/introspect/README.md) with the dialect, database URL and schema. Run `make introspection` to test catalog reads, validation
and schema reconstruction against disposable databases.

## Compile static queries

Run `make codegen` to check the committed output, run the generator tests
and execute the [generated email lookup](../examples/generated/main.blood)
against disposable PostgreSQL and in-memory SQLite. To change the queries,
edit the [input groups](../features/generate-queries/codegen/fixtures/codegen.json) and run the
[offline generator](../features/generate-queries/codegen/tool/README.md) before committing.

## Import Drizzle snapshots

Use [`bf_snapshots.load`](../features/inspect-schema/snapshots/README.md) with a snapshot file or migration
directory. Pass the canonical JSON to `bf_diff.plan`.
Run `make snapshots` to test import, canonical serialization and migration
replay with the [upstream fixtures](../tests/fixtures/upstream). The catalog test
covers Kit 0.31.11 and 1.0.0-rc.6 on SQLite and PostgreSQL.

## Plan schema changes

Use [`bf_diff.plan`](../features/evolve-schema/diff/README.md) with the result of `bf_introspect.pull` and
a target schema. Each step includes SQL, a reason and a destructive-change
flag. Review the plan before execution. The planner currently covers tables,
columns, keys and indexes. It does not compare views, triggers or sequences.

Run `make schema-diff` for disposable PostgreSQL and SQLite tests.
`make pg-matrix` also checks live plans on each supported PostgreSQL major.

## Apply migrations

Use [the migration engine](../features/evolve-schema/migrate/README.md) with a SQLite path, PostgreSQL URL
or [MySQL URL](../drivers/mysql/native/README.md#migrations-and-introspection). Run `make migrations` to exercise adoption of an existing
catalog, upgrades, replay, checksum drift and recovery from a failed migration.
Run `make mysql-migrations` for the MySQL CLI workflow, including catalog
introspection and SQL replay on a disposable MySQL 8 server.
