# Schema diff and migration planning

`bf_diff` compares JSON schema documents offline and produces ordered SQL for SQLite,
PostgreSQL and MySQL 8. Its planning and rendering functions need no capabilities.

```blood
let changes = bf_diff.plan(before, after, "{\"tables\": {\"user\": \"users\"}}")?
let script = bf_diff.to_sql(changes, "--> statement-breakpoint")?
let counts = bf_diff.summary(changes)?
```

Each plan entry contains `sql`, `destructive`, `reason`, `phase`, `kind` and `table`.
The SQL is a single statement without a trailing semicolon. `bf_diff.message(error)`
formats schema and rename errors.

## Schema documents

```json
{
  "dialect": "sqlite",
  "tables": [
    {
      "name": "users",
      "columns": [
        { "name": "id", "type": "integer", "nullable": false },
        { "name": "email", "type": "text", "default": { "literal": "" } }
      ],
      "primaryKey": ["id"],
      "indexes": [{ "name": "email_unique", "columns": ["email"], "unique": true }]
    }
  ]
}
```

Tables may be a list or an object keyed by table name. Columns may use shorthand
such as `"id integer"`. A foreign key supplies `columns`, `references.table`,
`references.columns` and optional `onDelete` or `onUpdate` actions. If a reference
names a managed table without listing target columns, the planner uses its primary
key. PostgreSQL tables may also specify a `schema`. A MySQL document describes one
database, so tables stay unqualified and only base tables are accepted. A SQLite table may
list `triggers`, either as complete `CREATE TRIGGER` statements or as objects carrying `sql`
keyed by trigger name; the planner reads them to keep a rebuild from losing them.

The parser accepts common aliases including `d1`, `pg`, `notNull`, `dataType`,
column-level `primaryKey` and `unique`, and `autoIncrement` or `identity`.
For defaults, use `{"expr":"now()"}` for SQL and `{"literal":"now()"}` for data.
A plain string under `default` is treated as a SQL expression.

A PostgreSQL column may name an explicit collation with `collation`, qualified by
`collationSchema`. A schema pulled from a database reports both only where the DDL wrote a
`COLLATE` clause, so a column that takes its collation from the type declares neither. An empty
schema and `pg_catalog` name one collation, because PostgreSQL searches `pg_catalog` ahead of every
path entry, so a document that spells a catalog collation unqualified plans no change against a
pulled `pg_catalog` one.

## Renames

Pass `"{}"` or `"null"` for an empty rename map. A rename specification can use
`{"tables":{"old":"new"},"columns":{"new":{"old_column":"new_column"}}}` or a list
of entries with `kind`, `from`, `to` and `table` for column entries. Untyped
list entries also accept qualified column names such as `users.mail` to
`users.email`.

`bf_diff.suggest_renames(before, after, renames)` returns the best candidate for each
unmatched source with its confidence, ambiguity and alternatives. A table score uses
name similarity, column overlap, compatible types and its primary key. Column scores
use names, types, nullability and position. Pass the JSON string `"\"auto\""` to
apply only unambiguous suggestions at or above the confidence threshold of 0.75.
`borm plan` and `borm generate --dry-run` call it with an empty rename map and report
the candidates under `renameSuggestions`; the CLI has no `auto` input, so a suggestion
is applied only by the pairs named with `--rename` or `--renames`.

## Execution order and safety

- `pre` sets SQLite's connection options for table swaps and renames.
- `expand` creates tables and columns and renames objects before later steps refer to them.
- `backfill` copies data into PostgreSQL shadow columns when that mode is enabled.
- `contract` performs type rewrites, removes objects and swaps rebuilt SQLite tables.
- `post` restores constraints, creates indexes and checks referential integrity.

Creation orders parents before children and defers PostgreSQL foreign keys that close
cycles. Drop ordering runs children before parents. PostgreSQL detaches foreign keys
that stand on a column rewrite and restores surviving constraints after the change.

A copy-first SQLite rebuild ends with `DROP TABLE`, and SQLite removes a table's triggers
with it. A table that declares `"triggers"` therefore only rebuilds when the new schema
re-declares each one under the same name; the plan then recreates them in `post`. A trigger
the plan does not recreate fails the plan instead of quietly disappearing.

When a SQLite rebuild retains an `AUTOINCREMENT` key, the staging table inherits
the last allocated ID before rows are copied. This preserves IDs that were allocated
and then deleted, even if the table is empty. SQLite recomputes generated columns
from their expressions during the copy. A missing expression stops SQL generation.

PostgreSQL creates an owned sequence in the table's schema and quotes both names
when looking up or dropping it. The planner creates primary keys and unique indexes
before attaching foreign keys that depend on them.

Drops, narrowing conversions, casts, lost keys and sequence removals carry destructive
flags. Assigning a default or setting `NOT NULL` carries no data-loss flag. A required
column without a default needs the caller to backfill values before enforcement.

A changed column collation is a recast, so PostgreSQL carries it in `contract` with a destructive
flag: `COLLATE` joins the `SET DATA TYPE` statement when the type changes too, and otherwise the
step has kind `alter_column_collation` and restates the type beside the new collation. The stored
bytes stay, but comparison, sort order and the uniqueness an index enforces move to the new
collation, and the rewrite rebuilds every index on the column. A shadow column from an
expand-contract rewrite is created with the target collation, so no separate step follows it.
The plan names a collation and never creates one, so the target database has to provide a user-schema
collation and the schema that holds it before the statement runs.

`bf_diff.plan_with(before, after, renames, expand_contract, min_sqlite_version)` offers
PostgreSQL shadow-column rewrites and lets callers set the lowest SQLite version they
support. For columns with modeled key, index or automatic value dependencies,
PostgreSQL uses an in-place type change so the column retains those dependencies.
Check the lock impact of that operation before applying it to a busy table.
The default uses SQLite 3.35, which supports native column drops.
Native column renames require SQLite 3.25. Older versions use copy-first rebuilds.

## MySQL 8

Set `"dialect": "mysql"`. Types are canonicalized for MySQL, where `integer` becomes `int`
and `boolean` becomes `tinyint(1)`, while a declared `enum(...)` or `set(...)` is kept as
written and an index entry may carry a prefix length. A table takes at most one
`autoIncrement` column: it needs an integer type, is forced `NOT NULL` without a default,
and has to lead the primary key or an index. Views, qualified names and partial indexes are
outside a MySQL document. Planned `CHECK` constraints are enforced from MySQL 8.0.16.

`borm plan`, `borm diff` and `borm generate` accept a MySQL project and emit
MySQL 8 DDL. Review the SQL before running `borm migrate` because MySQL commits
each DDL statement independently. Use custom SQL for functional indexes and
index methods other than BTREE.
`borm push` applies the plan to a live MySQL database with no migration files or history
table. MySQL commits each DDL statement on its own, so a partial failure leaves earlier
changes applied; re-run `borm push --dry-run` before retrying. See
[MySQL](../../../drivers/mysql/native/README.md#direct-push) for validation, `--allow-destructive`, verification
and `--snapshot-out`.

## Apply on SQLite

Before a rebuild starts, `bf_diff_sqlite` also reads `sqlite_master` for triggers the live
database actually holds, so a trigger that arrived through custom SQL blocks the swap too.
If the catalog cannot be read, the rebuild stops. If the embedded driver rejects
the staging rename because other tables have triggers, the applier temporarily
drops those triggers inside the transaction and restores their catalog definitions
immediately after the rename. A failed rename or restoration rolls back the rebuild.

CLI pushes and generated SQLite migrations refuse to replace a table with
live triggers. For SQLite and local D1, `borm push --dry-run --json` checks
the live catalog read-only and reports blocking names in `blockingTriggers`
alongside the planned steps with exit code 5. Use a custom
migration that explicitly drops and recreates them around the swap.

`bf_diff_sqlite.connect(path)` opens a `bf_sqlite.Conn` in autocommit mode.
`bf_diff_sqlite.apply_plan(mut conn, changes)` accepts that connection and the
JSON plan and returns the executed statements. It uses `BEGIN IMMEDIATE`, checks for
orphan rows before committing and restores the caller's foreign-key setting. The
connection engine uses modern rename behavior and may leave the optional legacy
rename setting unavailable. An ordinary plan joins an existing transaction through a savepoint. A table
rebuild requires an autocommit connection so it can change session settings before
beginning. Use `bf_diff_sqlite.message(error)` to format adapter failures.

Views, roles, comments and partitions are outside the diff model, and trigger bodies are
only carried across a rebuild, never created, altered or dropped on their own. Use the
migration runner for lock and migration-history policy.

## Tests

Run `blood test -k bf_diff` from the workspace root. The plan corpus checks exact SQL,
reasons, phases and destructive flags. SQLite adapter tests cover row preservation,
orphan rollback and caller-owned transactions. Run `make schema-diff` to include the
eight live PostgreSQL scenarios against a disposable cluster.
