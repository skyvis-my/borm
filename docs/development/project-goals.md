# Project goals

Borm succeeds when a Blood application can define a schema, write and read
typed data, and upgrade an existing database without losing data or hiding
the cost of a query. Judge that workflow separately for each engine and
version. A passing PostgreSQL run says nothing about MySQL, SQLite or D1.

## How to judge a revision

1. Run `make check` and the [engine checks](verification.md) for the claimed
   scope. Exercise both a fresh database and an upgrade with existing rows.
   Compare returned values, stored rows and migration history with the
   expected state, including after a failure and retry.
2. Report how many promised workflows passed out of the total in scope.
   List failures and unverified cases separately. A workflow passes only
   when all its required checks pass. A skipped engine stays in the total.
   Any unexpected data loss or cross-tenant result blocks a pass.
3. Record the revision, compiler, engine version, environment and commands
   alongside the results. Keep [compatibility evidence](compatibility.md)
   separate from the [original parity targets](PLAN.md). Count an upstream
   feature as covered only when a Borm fixture demonstrates its behavior.
   Track each upstream version separately.

## Subsystem measures

These are success criteria. The Make targets are starting points for
collecting evidence. Record any criterion the tests leave open.

| Subsystem | What counts as success | Run with `make` |
| --- | --- | --- |
| Schema and inspection | After applying DDL and reading the catalog back, the supported schema has no unexplained differences. Repeated snapshots are identical. | `ddl`, `introspection`, `snapshots` |
| Typed queries | Valid projections return the expected values and nulls. Invalid types fail compilation. SQL placeholders match bind order for each dialect. | `check`, `catalog`, `compound` |
| Writes | Only intended rows change. Strict unfiltered writes fail without explicit consent. Bulk writes match the direct driver’s results. | `native`, `bulk-plan` |
| Relation loading | Nested rows, ordering and per-parent limits match the fixture. Increasing parent count within one batch adds no queries. | `eager`, `native` |
| Generated queries | Regenerating unchanged inputs produces identical files. Generated code compiles, binds and decodes the expected values. Invalid inputs produce diagnostics. | `codegen`, `generated-check` |
| Drivers and codecs | Values round-trip without loss. Invalid inputs fail explicitly. A valid query succeeds after a recoverable failure. | `pg-matrix`, `mysql-native`, `sqlite-native`, `chaos` |
| D1 Worker and administration | Failed atomic batches leave no partial writes. Session bookmarks propagate. Administration plans identify the intended database and pending changes. Report local workerd and remote results separately. | `d1-worker`, `d1-admin` |
| Transactions | A rollback leaves no scoped writes. Rolling back a savepoint preserves earlier outer writes on engines that support it. | `native`, `mysql-native` |
| Request scope | Requests preserve tenant identity and honor cancellation. Compare emitted SQL and its order with the application fixture. | `host-check`, `native` |
| Schema evolution | Plans flag destructive changes. Replay applies zero completed migrations. After interruption, recovery reaches the expected schema, rows and history exactly once. | `schema-diff`, `migrations`, `chaos-migrations`, `mysql-migrations`, `mysql-push` |
| CLI and onboarding | A fresh checkout can run the [first query](../../README.md#run-a-typed-query). CLI exit status and diagnostics agree with the database state after success and failure. | `fixtures`, `cli-check` |

## Performance goals

Compare equivalent work against the direct driver, including binds, decoding,
connection state and transaction scope. Verify equal results before timing.
For static queries, count extra round trips and D1 host calls. The target
is zero for both.

The [PostgreSQL targets](PLAN.md#performance-contract) allow at most 0.5%
overhead at p50, 1% at p95 and 2% at p99. Throughput should reach at least
99% of the direct driver’s rate. Report each workload and metric separately
with its confidence interval. If the interval crosses the budget, mark the
result inconclusive. A [prepared-read p95 result](../performance.md) covers
only that metric and workload. See the [benchmark guide](../../benchmarks/README.md)
for reproduction steps.
