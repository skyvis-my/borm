# Bloodflow migrations

The `bf_migrate` package applies ordered, checksummed SQL migrations to SQLite and PostgreSQL.
It runs the system `sqlite3` or `psql` client in a dedicated session. Use a recent SQLite
client with JSON functions and a PostgreSQL client compatible with the database.

```blood
let applied = bf_migrate.run("apply", "sqlite", "app.db", "migrations", "{}")?
let report = bf_migrate.run("status", "sqlite", "app.db", "migrations", "{}")?
```

`run` needs `std.sys.Fs`, `std.sys.Process`, `std.sys.Env` and `std.sys.Clock`. It accepts a
SQLite path or URI, or a PostgreSQL connection URL with the `postgres` or `postgresql`
dialect. Options and reports are JSON. Match on `bf_migrate.Error` to handle a particular
failure, and use `bf_migrate.message(error)` for its diagnostic.

| Action | Behavior and report |
| --- | --- |
| `apply` | Runs pending files in numeric order. Returns `batch`, `applied`, `skipped`, `lost`, and `elapsed_ms`. |
| `status` | Reports the database identity, history, pending files, drift, out-of-order files, and recovery state. It leaves a missing SQLite database and history table uncreated. |
| `baseline` | Records real checksums for an existing schema without running SQL. The optional `target` is an inclusive migration id. Returns `baselined`, `already`, `pending`, and `target`. |
| `recover` | Takes an `action` of `retry`, `mark_applied`, or `rechecksum` and an optional `migration_id`. Returns the ids it resolved. |

Apply options are `transactional`, `timeout`, `lock_timeout`, `allow_drift`,
`allow_out_of_order`, and `max_passes`. Timeouts are seconds in options JSON. The default
lock timeout is 30 seconds, and the default resumable pass limit is 10,000.

## SQL files

Name files with a numeric prefix such as `0007_add_orders.sql`. The engine rejects duplicate
sequences and files without executable SQL. The migration id is the filename without `.sql`.
Hidden files are ignored. Keep ids stable once applied.

SHA-256 checksums include comments. The engine normalizes line endings and trailing whitespace
outside quoted values. Whitespace inside multiline values is significant. Applied files with
changed checksums, missing files, or newly discovered earlier sequences block apply by default.

A `-- bloodflow:` comment sets one directive. The SQL scanner ignores directives inside quoted
constructs and block comments. The scanner also respects quoted semicolons, PostgreSQL
dollar-quoted bodies, and nested block comments.

| Directive | Effect |
| --- | --- |
| `transactional` / `transactional=false` | Apply as a single transaction (the default) or commit each statement separately. |
| `non_transactional` | Commit each statement separately. |
| `concurrent_index` | Apply outside a transaction for PostgreSQL `CREATE INDEX CONCURRENTLY`. |
| `resumable` | Commit one backfill batch at a time until its cursor stops advancing. |
| `timeout=250ms` / `5s` / `2m` | Apply a wall-clock limit to a SQLite unit or a PostgreSQL per-statement timeout. |
| `lock_timeout=5s` | Limit lock waits within the file. |
| `max_passes=200` | Cap the number of batches attempted in one call. |
| `cursor=1000` | Start the first backfill batch at this position. |

File-level timeout, lock timeout, and pass limits override the call defaults. Resumable SQL can
refer to `:cursor` and `:migration_id` and writes its next cursor to
`_bloodflow_backfill_progress` itself. The cursor is opaque text. Batch SQL and cursor changes
commit together. The final batch, applied history, and removal of progress commit together.

## History, locking, and recovery

The existing `_bloodflow_migrations` and `_bloodflow_backfill_progress` tables retain their
schema. History stores the checksum, status, kind, attempts, batch, error, durations, and
fixed-width UTC timestamps. Applied files are skipped on replay.

PostgreSQL holds the session advisory lock for `bloodflow:migrate` across the run. SQLite
holds a reserved lock on the adjacent `<database>.bloodflow.lock` file across the run, and
uses `BEGIN IMMEDIATE` and SQLite's busy timeout for each unit in the database itself.
Keep the lock file in place while any runner may be active. Status takes neither run lock.

- A failed transactional file rolls back its SQL and is automatically retried by the next
  apply. SQLite table rebuilds run inside a transaction and abort if their
  `PRAGMA foreign_key_check` finds a violation.
- An interrupted or failed non-transactional file leaves its earlier commits in place and
  requires an explicit recovery decision. `retry` clears its attempt so a later apply can
  execute it again. For a concurrent index migration it also removes invalid indexes left by
  interrupted PostgreSQL builds. `mark_applied` records the current state as accepted.
- A backfill resumes from its last committed cursor. Increasing `max_passes` allows a
  stopped backfill to make more progress on the next call.
- `rechecksum` accepts an edited file's new checksum in history. Use it after confirming
  the edit does not change the intended database state.

## Tests

```sh
blood test --engine native -k bf_migrate.sqlite
make migrations
```

SQLite tests use disposable files. The PostgreSQL test uses the disposable database supplied
by `make migrations`, or by `BF_PG_MIGRATE_TEST_URL`, and creates and drops its own schema.
