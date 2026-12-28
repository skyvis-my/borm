# D1 administration and migration tooling

`bf_d1kit` plans and applies ordered SQL files to a local SQLite database or to
Cloudflare D1 through its REST API. Both targets implement the `Database`
service. The remote target accepts an `HttpTransport` layer so tests can drive
requests in process with `HttpTransport.FakeD1`.

## Plan and apply locally

```blood
pub fn main() fails { bf_d1kit.Error, std.sys.IoError } {
    provide { std.sys.Host, bf_d1kit.Database.Local("dev.sqlite", false) } {
        let files = bf_d1kit.load_migrations("migrations")?
        let history = bf_d1kit.MigrationHistory {}
        let plan = bf_d1kit.plan_source(files, history)?
        std.sys.Stdio.write_out(bf_d1kit.describe_plan(plan))?
        let report = bf_d1kit.apply_plan(plan, history)?
        std.sys.Stdio.write_out(report.summary())?
    }
}
```

The planner performs reads only. Use `ApplyOptions { dry_run: true }` to collect
planned steps in the report. `build_plan` also accepts history records and
statement builders from an external source.

## Plan against remote D1

```blood
pub fn main() fails { bf_d1kit.Error, std.sys.IoError, NotFound } {
    provide { std.sys.Host } {
        let target = bf_d1kit.D1Config {
            account_id: std.os.env("CF_ACCOUNT_ID")?,
            database_id: std.os.env("CF_DATABASE_ID")?,
            api_token: std.os.env("CF_TOKEN")?
        }
        provide { bf_d1kit.HttpTransport.Curl, bf_d1kit.Database.Remote(target) } {
            let files = bf_d1kit.load_migrations("migrations")?
            let history = bf_d1kit.MigrationHistory {}
            let plan = bf_d1kit.plan_source(files, history, bf_d1kit.PlanOptions { for_d1: true })?
            std.sys.Stdio.write_out(bf_d1kit.describe_plan(plan))?
        }
    }
}
```

The Curl transport invokes `curl` with HTTPS and writes the Authorization header
and request body through stdin. `D1Client` also exposes list, find, create, get,
delete, query, raw positional results, batch and export polling. Request traces
redact credential headers and omit payloads. Safe reads can retry with
exponential backoff, jitter and the server's numeric `Retry-After` delay. Writes
send once per call.

## Files and history

Files load in numeric prefix order with a lexical tie-break. A Drizzle Kit
`meta/_journal.json` supplies order when present, and the loader checks its tags
against the SQL files. The journal reader handles flat Kit layouts and preserves
entry extras. The writer uses a same-directory atomic replacement. Each
migration stores the SHA-256 digest of its original bytes.

Directives are read from the initial comment header. A flag written without a
value is enabled and explicit `false` or `0` turns it off.

| Directive | Effect |
| --- | --- |
| `-- d1kit: group=<slug>` | Apply consecutive pending files in the same group in one batch. |
| `-- d1kit: idempotent` | Allow one replay after the reconciler finds no matching history or schema objects. |
| `-- d1kit: no-transaction` | Execute statements in autocommit and report partial application if one fails. |

Managed ownership creates `_bloodflow_migrations` in the first transaction and
writes each file's row inside that transaction. Application ownership requires
an existing table with `name`, `checksum` and `applied_at`. Additional columns
are preserved and appear in `HistoryRecord.extra`. You can set
`write_rows: false` when application SQL writes its own history. The applier
checks the rows after the run.

Planning blocks edited applied files, out-of-order files, history rows with no
file, oversized batches and D1-incompatible SQL. `PlanOptions` controls drift,
order and statement-size checks. Batch size defaults to 100 statements as a
configurable guard.

## Failure handling

| Result | Behavior |
| --- | --- |
| Statement rejection | Stop at the failing step and probe for history and schema objects. Earlier steps stay committed. |
| Lost response with matching recorded checksums | Record the step as reconciled and continue. |
| Lost response with no observable writes | Replay a fully idempotent step once if enabled. Otherwise stop with `RecoveryRequired`. |
| Any objects without a history row or a subset of the batch's history rows | Stop with an atomicity violation. |
| Non-atomic failure | Record the step as failed with partial or unknown outcomes. |

`reconcile` inspects the history and `sqlite_master` and returns the observed
state for each file. DDL object inspection is best effort. The local layer uses
the repository's `bf_sqlite` engine. Live D1 rollback behavior, service limits,
export timing and signed URL retrieval remain unverified. Concurrent appliers
need external serialization.

## Verification

Run `make d1-admin` for the package tests and catalog parity acceptance using
the upstream Drizzle fixture and generated SQLite DDL. The REST tests wire an
in-process SQLite transport with scripted HTTP failures, timeouts and incomplete
responses. They require no Cloudflare credentials.
