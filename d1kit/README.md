# d1kit — D1 administration and `*.sql` migration tooling (PLAN.md scope 16)

The local runner uses Python’s standard library. D1Client uses HTTPS by
default. Tests inject a local transport and block network access.
Run `make d1-admin` to check migration planning, rollback, recovery and
catalog reads against generated SQL and a Drizzle Kit journal.

## What it does

| Responsibility (scope 16) | Where |
| --- | --- |
| D1 HTTP administration (list/create/get/delete database, query, batch, export) | `d1.py`, `http.py` |
| Local migration planning + execution against a SQLite file | `d1local.py`, `planner.py`, `apply.py` |
| Remote planning + execution over the D1 REST API | `d1.py` (`RemoteD1Database`), `apply.py` |
| Managed files (`NNNN_*.sql` + drizzle `meta/_journal.json`) | `migrations.py`, `journal.py` |
| Application-owned history `_bloodflow_migrations` | `history.py` |
| Atomic failure handling and recovery | `apply.py`, `reconcile.py`, `errors.py` |
| SQL-surface linting for D1 | `sqlsplit.py`, `policy.py` |
| Test doubles | `testing.py` |

## Core surface

```python
from d1kit import (
    load_migrations, MigrationHistory, SqliteDatabase, plan_source, apply_plan,
)

with SqliteDatabase("dev.sqlite") as db:
    history = MigrationHistory(db)                       # owns _bloodflow_migrations
    plan = plan_source(load_migrations("migrations"), history)
    print(plan is not None and apply_plan(plan, db, history).summary())
```

For a remote target, inspect the catalog and plan before applying changes.

```python
import os
from introspect import pull
from d1kit import D1Client, D1Config, RemoteD1Database, UrllibTransport, plan_source, load_migrations, MigrationHistory

config = D1Config(account_id="…", database_id="…", api_token=os.environ["CF_TOKEN"])
client = D1Client(config, transport=UrllibTransport(timeout=30))
db = RemoteD1Database(client)
history = MigrationHistory(db)
snapshot = pull(dialect="sqlite", fetch=client.raw_rows)
plan = plan_source(load_migrations("migrations"), history, for_d1=True)
```

Catalog reads use [D1 raw queries](https://developers.cloudflare.com/api/d1/methods/raw/)
to preserve column order. Migration steps use the top-level `batch` array
on the [query endpoint](https://developers.cloudflare.com/api/d1/methods/query/).
An incomplete response requires reconciliation.

## Migration files

A source is a directory of ordered `*.sql` files. Order comes from the leading
number in the filename (`0007_add_col.sql`), or from `meta/_journal.json` when
one exists (drizzle-kit shape: `{version, dialect, entries:[{idx, version, when,
tag, breakpoints, folder?}]}`). `load_migrations()` cross-checks the journal
against the files on disk and reports mismatches as problems.

Header-only directives change how a file runs (comments after the first
statement are ignored, so a stray comment cannot silently change atomicity):

| Directive | Effect |
| --- | --- |
| `-- d1kit: idempotent` | Safe to replay: an unknown-outcome request may be replayed once automatically. |
| `-- d1kit: group=<slug>` | Consecutive files with the same group run inside **one** transaction. |
| `-- d1kit: no-transaction` | Run with autocommit (for SQL SQLite refuses inside a transaction). The plan marks the step `atomic=False` and warns. |

A bare flag is enabled; `=false`/`=0` disables it.

## History table: managed vs application-owned

Default name `_bloodflow_migrations` (`d1kit.DEFAULT_HISTORY_TABLE`), columns
`order_no, name, checksum, applied_at, execution_ms, source, statements, group_name`.

| | `ownership="managed"` | `ownership="application"` |
| --- | --- | --- |
| Who creates the table | d1kit (`CREATE TABLE IF NOT EXISTS`, bundled into the first step) | never — d1kit issues no DDL |
| Missing table | created on first apply | planning error from `validate()` |
| Missing `name`/`checksum`/`applied_at` | n/a | `HistorySchemaError` / blocking issue |
| Extra columns | ignored | preserved, exposed as `HistoryRecord.extra` |
| Row writer | d1kit, always | d1kit, or the app's own SQL with `write_rows=False` |
| Custom name | `MigrationHistory(db, table="app_schema_version")`, validated by `quote_identifier` | same |

The table is the *record of what the database accepted*; the files are the spec.
Neither is derived from the other, and `detect_inconsistencies()` reports where
they disagree.

## Atomicity

By default the runner groups a step’s migration SQL, history insert and
initial history table creation in a single local transaction or D1 batch.
The test server rolls back the entire batch on a failed statement. Live
D1 rollback behavior remains unverified. Sequential execution and explicit
non-transactional steps can leave partial changes.

Transaction-control SQL (`BEGIN`/`COMMIT`/`ROLLBACK`/`SAVEPOINT`/`RELEASE`) never
reaches either target: `SqliteDatabase.exec` refuses it, and `check_d1_compatibility`
flags it as an error for `for_d1=True`, because D1 rejects it outright.

### Failure matrix

| What happened | Detected as | Applier behaviour |
| --- | --- | --- |
| Database rejected a statement (definite error) | `TransactionFailed`, `outcome="not_applied"` | step `failed`; probes history + `sqlite_master` to prove nothing survived; earlier steps stay applied |
| Response lost, batch committed | `OutcomeUnknown` → history row present | step `applied`, `reconciled=True`; **never replayed** |
| Response lost, batch did not commit, file is `idempotent` | `OutcomeUnknown` → nothing present | replayed **once**; `replayed=True` |
| Response lost, batch did not commit, file not idempotent | `OutcomeUnknown` → nothing present | step `unknown` → `RecoveryRequiredError`; the run stops |
| Objects exist, no history row | `OutcomeUnknown` → inconsistent | step `failed` with an atomicity violation; no replay over the top |
| `no-transaction` file fails mid-way | `BatchResult(outcome="partial")` | step `failed`, non-atomic; the gap is reported by `detect_inconsistencies()` |
| Step claims success but the row is missing | post-run `_verify_history` | `AtomicityViolation` |
| HTTP 429 / 5xx on a read | retryable | exponential backoff with jitter, honouring `Retry-After` |
| HTTP 429 / 5xx / timeout on a write | not retried | surfaced as `ApiError` or `IndeterminateError` for reconciliation |

`d1kit.reconcile()` is the standalone probe (`committed` / `not_committed` /
`inconsistent` per migration) that the applier uses and that tooling can call
directly.

## Planning rules

`build_plan()` / `plan_source()` never write. Issues carry a code and severity;
errors block `apply()` through `raise_if_blocked()`.

| Code | Severity | Meaning |
| --- | --- | --- |
| `checksum_mismatch` | error | an applied file was edited; the file is not scheduled |
| `history_drift` | error (`allow_drift=True` → warning) | a history row has no file |
| `out_of_order` | error (`allow_out_of_order=True` → allowed) | a new file sorts behind applied ones; not scheduled |
| `batch_too_large` | error | step exceeds `MAX_STATEMENTS_PER_BATCH` |
| `no_transaction` | warning | file opted out of the transaction |
| `transaction_control`, `unsupported_attach/detach/vacuum/reindex`, `statement_too_large` | error | D1 refuses the SQL (`for_d1=True`) |
| `pragma_unsupported` | warning | PRAGMA outside D1's documented set |

## Verified versus unverified

Local tests cover REST envelopes, transaction-control checks, retry decisions,
rollback and ambiguous outcomes using an injected transport.

Not verified in this repository — no live D1 call was made:

- that a real batch never partially commits under load, and the exact batch
  statement ceiling (`MAX_STATEMENTS_PER_BATCH = 100` is a configurable guard,
  not a value confirmed against the API),
- the 100 KB per-statement / 30 s request limits under production conditions
  (`policy.py` lints only what you configure it to check),
- export job timings and `signed_url` handling,
- the Worker binding path (scope 10 owns it; d1kit speaks REST only).

`FakeD1Server` models documented semantics, not measured ones. Treat it as a
contract test, not a D1 emulator.

## Gaps

1. **No CLI.** `bloodflow migrate/plan/status/…` is scope 17.
2. **Backup/restore endpoints not implemented** (`…/backup`, `…/export` is
   implemented; the backup subresource was not reachable in the docs fetched
   here, so it is left out rather than guessed).
3. **`write_rows=False` verification is post-hoc.** When the application writes
   its own history row, d1kit cannot bundle that INSERT atomically; it verifies
   afterwards and raises `AtomicityViolation` if the row is missing.
4. **Remote retry of a lost *response* is reconciliation, not transport-level
   idempotency.** D1 has no idempotency key for `/query`, so a duplicate
   submission inside 30 s is not deduplicated by the API.
5. **Journal `folder` values are read but not resolved to subdirectories** —
   files are loaded from the migrations directory itself, matching drizzle-kit's
   flat layout.
6. **No locking / concurrent-applier guard** (scope 14 owns migration locking).
7. **`apply()` stops at the first failed step** by design; there is no
   continue-and-collect mode, since later files depend on earlier ones.

## Tests

| File | Covers |
| --- | --- |
| `test_sqlsplit.py` | lexer-safe splitting, trigger bodies, D1 policy lint |
| `test_migrations.py` | ordering, directives, journal cross-check, atomic file writes |
| `test_history.py` | managed vs application history, identifier validation, injection refusal |
| `test_planner.py` | issue codes, grouping, batch limits, duck-typed history objects |
| `test_local_apply.py` | **disposable SQLite DB**: rollback on failure, blocked plans, non-atomic opt-out |
| `test_d1_client.py` | **mock HTTP**: request shape, admin ops, export polling, retry policy |
| `test_remote_apply.py` | **mock HTTP**: one batch per step, lost-response recovery matrix |
| `test_parity.py` | identical results on local vs remote, app-written history rows |
| `test_toolkit.py` | transport error mapping, reconcile, local introspection |
| `test_surface.py` | export completeness, stdlib-only imports, no-network guard |

Every test case inherits a socket blocker (`tests/_support.py`), so a real
network call fails the suite loudly instead of silently succeeding.
