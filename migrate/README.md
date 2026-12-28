# `migrate/` — the Bloodflow migration engine

Python tooling, standard library only. `apply`, `status`, `baseline` and `recover` run
checksummed `*.sql` migrations against a `sqlite3` connection, or a psycopg 3 connection when
PostgreSQL is wanted. Nothing here opens a database: you hand it a connection and it uses it,
without ever closing it.

```python
import sqlite3
import migrate

conn = sqlite3.connect("app.db")
result = migrate.apply(conn, "migrations")     # runs what is missing, oldest first
print(result.summary())                        # batch 3: applied 2 (0007_x, 0008_y); skipped 6
print(migrate.status(conn, "migrations").summary())
```

Scope 14 of `PLAN.md`: checksummed history, baseline, locking, concurrency, drift, recovery,
PostgreSQL transactional policies, concurrent indexes, timeouts, resumable backfills.

## Entry points

| call | what it does |
| --- | --- |
| `apply(conn, directory, *, transactional=None, timeout=None, lock_timeout=30, allow_drift=False, allow_out_of_order=False, max_passes=None, dialect=None)` | runs every pending file, oldest first; returns an `ApplyResult` |
| `status(conn, directory, *, dialect=None)` | read-only report: applied, pending, failed, interrupted, backfills, drift, out of order. Never creates the history table |
| `baseline(conn, directory, *, target=None, lock_timeout=30)` | records files as applied **without running them**, for a schema that already exists. `target` stops at that id inclusive |
| `recover(conn, directory, *, action, migration_id=None, lock_timeout=30)` | resolves an interrupted or failed run: `retry`, `mark_applied`, `rechecksum` |

`apply` takes over transaction control for the duration of the call and restores the
connection's previous settings afterwards (`isolation_level` and `busy_timeout` on SQLite,
`autocommit` and the `*_timeout` GUCs on PostgreSQL).

Every error derives from `migrate.MigrateError`: `UsageError`, `SourceError`,
`AmbiguousOrderError`, `DriftError` (`ChecksumDriftError`, `MissingFileDriftError`,
`OutOfOrderError`), `LockTimeoutError`, `StatementTimeoutError`, `MigrationFailureError`,
`RecoveryRequiredError`, `BackfillNotConvergedError`.

## Migration files

A file is `<sequence><optional rest>.sql`, for example `0007_add_orders.sql`.

- `sequence` is the leading run of digits, compared numerically — `2` sorts before `10`.
- The migration id is the filename without `.sql`. Ids are forever; renaming a file looks like a
  deleted migration plus a new one.
- Files that do not end in `.sql`, and dotfiles, are ignored. A duplicate sequence is an
  `AmbiguousOrderError`; a file with no leading digits, or one with no executable statement, is a
  `SourceError`.
- Statements are split on semicolons that are actually statement ends: `'...'` (with `''`
  doubling and PostgreSQL `E'...'`), `"..."`, `$$...$$`/`$tag$...$tag$`, `--` lines and nestable
  `/* */` blocks are all respected.
- The checksum is SHA-256 over the file's *normalised text*: CRLF and CR become LF, trailing
  whitespace is removed at unquoted line endings and blank lines at the edges are dropped.
  Spaces inside multiline literals remain significant. **Comments are part of the checksum** — a note in
  an applied file is a deliberate edit and must be accepted with `recover(action='rechecksum')`.
- Inside a resumable file, `:cursor` and `:migration_id` are bound parameters. `:cursor` is the
  last committed position, `:migration_id` is the file id. The engine never parses the cursor
  value: it is a string, and only the file's SQL decides what it means. PostgreSQL's `::` cast
  operator is left alone.

### Directives

A `-- bloodflow:` comment sets policy for the entire file. Use one key per line.
Quoted strings, dollar-quoted bodies and block comments cannot set policy. Dashes and
underscores are interchangeable; an unknown key or an unparseable line is a `SourceError`,
because a silently ignored directive is a silent change of policy.

| directive | effect |
| --- | --- |
| `transactional` / `transactional=false` | run the file as one transaction (default) or let each statement commit alone |
| `non_transactional` | same as `transactional=false` |
| `concurrent_index` | for `CREATE INDEX CONCURRENTLY`: implies non-transactional, and clears an invalid leftover index of the same name first |
| `resumable` | treat the file as a backfill: commit batch after batch, tracking `cursor` in `_bloodflow_backfill_progress`, until the cursor stops moving |
| `timeout=250ms` / `5s` / `2m` | wall-clock limit for one unit (SQLite) or `statement_timeout` (PostgreSQL) |
| `lock_timeout=5s` | limit for waiting on locks in this unit |
| `max_passes=200` | cap on batches for a resumable file |
| `cursor=1000` | starting cursor, when no progress row exists yet |

`timeout` and `lock_timeout` in a file win over the `apply(...)` argument, so a caller can keep a
tight default while one slow file states its own need. `max_passes`: file, then argument, then
10 000.

## What gets recorded

`_bloodflow_migrations` is created on first use:

```
migration_id TEXT PRIMARY KEY      checksum     TEXT NOT NULL
status       pending|applied|failed
kind         versioned|baseline|resumable
started_at   TEXT NOT NULL         applied_at   TEXT
duration_ms  INTEGER               attempts     INTEGER
batch        INTEGER               error        TEXT
```

`started_at`/`applied_at` are UTC with a fixed width
(`2026-12-28T09:15:04.123+00:00`) so `ORDER BY started_at` is chronological. `batch` groups one
`apply()` call; it advances only when work is actually done, so replaying an applied directory
does not consume a number. `attempts` counts recorded tries for an id.

Resumable files also use `_bloodflow_backfill_progress(migration_id, cursor, passes, updated_at)`,
which exists only while a backfill is running and is deleted when it finishes.

## How each unit fails

| kind | on failure | what the next `apply` does |
| --- | --- | --- |
| transactional | everything the file did is rolled back, including its `pending` row | retries the whole file |
| non-transactional | committed statements stay committed, and the row is recorded `failed` | refuses: `RecoveryRequiredError` until `recover()` |
| resumable | the batch in flight rolls back, earlier committed batches stay, the `pending` row stays | resumes from the stored cursor |
| concurrent index | an interrupted `CREATE INDEX CONCURRENTLY` leaves an invalid index | `recover(action='retry')` drops it; a re-run also drops it first |

A `pending` row means "a process was here and did not finish". A transactional unit leaves no such
trace — its record committed inside the transaction that rolled back — while a non-transactional
unit commits it on purpose before doing the work, which is what makes the interruption visible.
`recover(action='retry')` deletes the history row (and, for a non-resumable file, its progress
row) and drops invalid concurrent indexes; it runs **no** migration SQL itself.
`recover(action='mark_applied')` accepts the partial work as good. `rechecksum` accepts an edited
applied file by recording the file's current checksum.

`baseline()` writes real checksums, so drift detection keeps working afterwards, and it refuses a
history that has unresolved rows.

## Locking, timeouts, concurrency

- **PostgreSQL** takes a session-level advisory lock for the whole run, keyed by a stable signed
  64-bit hash of the namespace `"bloodflow:migrate"`, with `SET lock_timeout` around the wait. Two
  `apply()` calls cannot overlap at all; a blocked one reports `LockTimeoutError`.
- **SQLite** has no named lock, so exclusion comes from `BEGIN IMMEDIATE` around each unit plus
  `PRAGMA busy_timeout`. Writers serialise per unit instead of per run.
- Either way, the decision "has this file already run?" is re-read *inside* the write transaction,
  after the wait. A worker that arrives second commits nothing and reports the id in
  `ApplyResult.lost`. Each migration therefore executes at most once per apply, however many
  workers race — verified against separate processes as well as threads.
- Before anything runs, `apply()` checks drift and out-of-order files and fails without touching
  the database, so a bad directory never leaves a half-applied schema. `allow_drift` /
  `allow_out_of_order` turn those checks into reports for `status()`.
- Timeouts: SQLite uses `Connection.set_progress_handler` to abort a statement that overruns the
  wall clock; PostgreSQL uses `statement_timeout`/`lock_timeout` set locally inside a unit and at
  session level for the run lock. A timed-out unit is rolled back and recorded as `failed`.

## Tests

```sh
python3 -m unittest discover -s migrate/tests -t .
```

Everything runs against a disposable database under `/tmp`: threads and separate processes
contending on one SQLite file, and `SIGKILL`ed child processes killed inside a transaction, inside
a non-transactional unit, and mid-backfill.

The PostgreSQL suite (`migrate/tests/test_postgres.py`) starts its own cluster with `initdb` in a
fresh `/tmp` directory — its own socket directory, an OS-chosen port, `listen_addresses=''`, trust
auth — and creates one database per test. It is skipped unless both the server binaries and
psycopg 3 are importable, and it never connects to a server that is already running.

Run `make migrations` to include catalog adoption and recovery on both engines.
Run `make pg-matrix` for all three supported majors. The matrix pins
`BLOODFLOW_PG_BIN` to the selected installation for each run.

## Not here yet

- **Schema drift against the live database.** Drift here means "the file changed", not "the schema
  changed underneath us". Comparing a catalog against the schema belongs to scope 13/15.
- **No CLI, no config file, no journal.** `PLAN.md` scope 17 owns the `bloodflow` command surface;
  this module takes a directory path and a connection only.
- **No D1/SQLite-in-the-cloud dialect.** `sqlite3` and psycopg 3 are the two drivers. A hosted D1
  database has no way to take a write lock between statements, so the exactly-once argument here
  does not transfer to it.
- **No down migrations.** Failure handling is retry/accept/rechecksum, not reverse. Rollback means
  "undo the transaction", not "run 0007_down.sql".
- **Resumable files commit their own cursor.** The engine creates the progress row, counts passes,
  and deletes the row on completion, but the *value* of the cursor is written by the file's SQL. A
  resumable file that never updates it converges after one pass and does nothing more.
- **`PRAGMA journal_mode` is not touched.** WAL would make readers concurrent with a migration;
  that is a deployment choice, not something a migration run should decide.
