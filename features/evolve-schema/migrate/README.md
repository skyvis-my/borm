# Borm migrations

The `bf_migrate` package applies ordered, checksummed SQL migrations to SQLite, PostgreSQL and
MySQL 8. It runs the system `sqlite3`, `psql`, or `mysql` client in a dedicated session. Use a
recent SQLite client with JSON functions, a PostgreSQL client compatible with the database, and a
MySQL 8 client.

```blood
let target = bf_migrate.Target.from("sqlite", "app.db")?
let applied = bf_migrate.run("apply", target, "migrations", "{}")?
let report = bf_migrate.run("status", target, "migrations", "{}")?
```

`run` needs `std.sys.Fs`, `std.sys.Process` and `std.sys.Clock`. It accepts a
SQLite path or URI, a PostgreSQL connection URL with the `postgres` or `postgresql` dialect, or a
MySQL URL with the `mysql` dialect. Options and reports are JSON. Match on `bf_migrate.Error` to
handle a particular failure, and use `bf_migrate.message(error)` for its diagnostic.

| Action | Behavior and report |
| --- | --- |
| `apply` | Runs pending files in numeric order. Returns `batch`, `applied`, `skipped`, `lost`, and `elapsed_ms`. |
| `status` | Reports the database identity, history, pending files, drift, out-of-order files, and recovery state. It leaves a missing SQLite database and history table uncreated. |
| `baseline` | Records real checksums for an existing schema without running SQL. The optional `target` is an inclusive migration id. Returns `baselined`, `already`, `pending`, and `target`. |
| `recover` | Takes an `action` of `retry`, `mark_applied`, or `rechecksum` and an optional `migration_id`. Returns the ids it resolved. |

`Target.from` normalizes `postgresql` to `postgres`, the spelling returned by status.
The CLI uses SQLite for local D1 replay. Native targets do not execute remote D1 operations.

Only `lock_timeout` is shared by all operations. Unknown or misplaced keys fail
before database access. In particular, `target` limits baseline only. Apply runs
all pending migrations and rejects `target`, `migration_id` and `action`.

Status includes `recovery` entries with `migration_id`, `action` and `reason`
(under `recovery.choices` in CLI JSON). Inspect committed changes before choosing
an action. Recovery edits history and cannot undo SQL.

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

A `-- borm:` comment sets one directive. The SQL scanner ignores directives inside quoted
constructs and block comments. The scanner also respects quoted semicolons, PostgreSQL
dollar-quoted bodies, and nested block comments.

| Directive | Effect |
| --- | --- |
| `transactional` / `transactional=false` | Apply as a single transaction (the default) or commit each statement separately. |
| `non_transactional` | Commit each statement separately. |
| `concurrent_index` | Apply outside a transaction for PostgreSQL `CREATE INDEX CONCURRENTLY`. |
| `resumable` | Commit one backfill batch at a time until its cursor stops advancing. |
| `timeout=250ms` / `5s` / `2m` | Apply a wall-clock limit to a SQLite or MySQL unit or a PostgreSQL per-statement timeout. |
| `lock_timeout=5s` | Limit lock waits within the file. |
| `max_passes=200` | Cap the number of batches attempted in one call. |
| `cursor=1000` | Start the first backfill batch at this position. |

File-level timeout, lock timeout, and pass limits override the call defaults. Resumable SQL can
refer to `:cursor` and `:migration_id` and writes its next cursor to
`_borm_backfill_progress` itself. The cursor is opaque text. Batch SQL and cursor changes
commit together. The final batch, applied history, and removal of progress commit together.
MySQL binds both names into the statement text and quotes the column as `` `cursor` `` because
the word is reserved there.

Every resumable file must update its cursor in `_borm_backfill_progress`.
The runner rejects missing updates and straightforward self-assignments before
running the file. A comment or string containing an update does not count.

The final pass must leave the cursor unchanged **and** affect no business rows.
If an INSERT, UPDATE, DELETE or REPLACE affects rows without advancing the
cursor, or the progress row disappears, the runner rolls that pass back.
Earlier committed batches remain available for recovery.

## History, locking, and recovery

The existing `_borm_migrations` and `_borm_backfill_progress` tables retain their
schema. MySQL creates them as InnoDB tables, quoting `cursor`. History stores the checksum,
status, kind, attempts, batch, error, durations, and fixed-width UTC timestamps. Applied files
are skipped on replay.

PostgreSQL holds the session advisory lock for `borm:migrate` across the run. SQLite
holds a reserved lock on the adjacent `<database>.borm.lock` file across the run, and
uses `BEGIN IMMEDIATE` and SQLite's busy timeout for each unit in the database itself. MySQL
holds a named `GET_LOCK` on the session across the run and sets `innodb_lock_wait_timeout`
per unit. Keep the lock file in place while any runner may be active. Status takes neither run lock.

If the MySQL session cannot record a migration failure, a replacement session
must acquire the database lock before writing history. If that also fails,
the diagnostic includes both the migration error and the recording error.
Check `borm status` before retrying a migration that may have committed DDL.

- In managed PostgreSQL and SQLite migrations, let the runner own the transaction.
  Remove explicit transaction boundaries such as `BEGIN` and `COMMIT` from the file.
- A failed transactional file rolls back its SQL and is automatically retried by the next
  apply. SQLite table rebuilds run inside a transaction and abort if their
  `PRAGMA foreign_key_check` finds a violation.
- An interrupted or failed non-transactional file leaves its earlier commits in place and
  requires an explicit recovery decision. `retry` clears its attempt so a later apply can
  execute it again. For a concurrent index migration it also removes invalid indexes left by
  interrupted PostgreSQL builds. `mark_applied` records the current state as accepted.
- An unchanged backfill resumes from its last committed cursor on all three dialects.
  If its checksum changes, restore the original file before retrying. Increase the
  runtime `max_passes` option to allow more work without changing the migration file.
- `rechecksum` accepts an edited file's new checksum in history. Use it after confirming
  the edit does not change the intended database state.

## MySQL

Pass `mysql` as the dialect and either `mysql:///orders` for the local server or
`mysql://bf@db.internal:3306/orders`. The URL never carries a password. The `mysql` client supplies
credentials, port and socket from its own defaults, and a database it cannot reach or authenticate
to fails as `.Database`.

`apply`, `status`, `baseline` and `recover` behave as above: same history table and checksums,
pending files in numeric order, drift and out-of-order blocking, and the same recovery actions.

MySQL migrations run in autocommit mode because DDL commits implicitly. An explicit
`transactional` directive is rejected. A failure can leave earlier
statements applied. Inspect the database before running
`borm recover --migration-id ID --action retry --yes` to clear the
attempt for replay, or use `mark_applied` to accept a manually completed
migration. Neither action undoes committed SQL.

A `resumable` file is the exception. Its batches are transactional DML passes: each one runs
`BEGIN`, the batch SQL, and `COMMIT` on InnoDB, so committed rows always match their stored
cursor and a stopped pass leaves nothing to undo. `:cursor` and `:migration_id` are bound into
the statement text, and the next cursor is written to the backtick-quoted `` `cursor` `` column
of `_borm_backfill_progress`. `cursor`, `max_passes`, and timeout directives behave as
above, and the next `borm migrate` resumes automatically. Keep DDL out of a resumable
file; it commits on its own and breaks the pass. Editing the file while a backfill is
unfinished is reported as drift.

For example, this MySQL migration processes a fixed range of 1,000 IDs per
pass. It assumes a positive integer primary key and a stable set of rows.
The final pass leaves the cursor unchanged, which signals completion.

```sql
-- borm: resumable=true
-- borm: cursor=0
-- borm: max_passes=200
UPDATE accounts SET normalized_email = LOWER(email)
WHERE id > :cursor AND id <= :cursor + 1000;

UPDATE _borm_backfill_progress
SET `cursor` = CAST(:cursor + 1000 AS CHAR)
WHERE migration_id = :migration_id
  AND EXISTS (SELECT 1 FROM accounts WHERE id > :cursor);
```

`concurrent_index` is PostgreSQL-only. Do not mark a MySQL file with it.

The engine sets `NO_BACKSLASH_ESCAPES` for the session so a backslash is ordinary text, which is
already how the scanner reads a file: a quoted value ends only at its matching or doubled quote,
never at `\'`, and semicolons split statements only outside quotes and comments.

## Tests

```sh
blood test --engine native -k bf_migrate.sqlite
make migrations
make mysql-migrations
```

SQLite tests use disposable files. The PostgreSQL test uses the disposable database supplied
by `make migrations`, or by `BF_PG_MIGRATE_TEST_URL`, and creates and drops its own schema.
`make mysql-migrations` exercises the MySQL workflow on a disposable MySQL 8 server.
