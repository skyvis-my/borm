# Borm architecture

Borm organizes code around the operation a caller is trying to perform. Each
directory under [`features/`](../../features) owns a capability. Its packages
keep the implementation, package documentation, and focused tests together.
[`workspace.blood`](../../workspace.blood) lists the compiler entry points.

| Capability | Owns |
| --- | --- |
| [Define schemas](../../features/define-schema) | Table and column definitions, validation, and DDL. |
| [Build typed queries](../../features/typed-queries) | The public facade, expressions, SELECT construction, filtering, grouping, and pagination. |
| [Load relations](../../features/load-relations) | Relation planning, fetching, and assembling loaded rows. |
| [Write records](../../features/write-records) | Inserts, updates, deletes, bulk writes, upserts, and guarded changes. |
| [Run transactions](../../features/run-transactions) | Portable transaction scopes and PostgreSQL-specific transaction handling. |
| [Scope requests](../../features/scope-requests) | Request wiring, tenant scope, cancellation, and request telemetry. |
| [Inspect schemas](../../features/inspect-schema) | Catalog reads and schema snapshots. |
| [Evolve schemas](../../features/evolve-schema) | Schema comparison and applying migrations, including D1 administration. |
| [Generate queries](../../features/generate-queries) | Static query compilation, output publication, and generated fixtures. |

## Boundaries

- [Drivers](../../drivers) own database connections and engine-specific execution.
  [Shared packages](../../shared) contain codecs and adapters reused across features.
- [Apps](../../apps) provide entry points. The CLI dispatches to command slices under
  [its feature directory](../../apps/cli/src/features). Schema pull, schema push,
  and drift detection each have their own command implementation. The CLI's
  process-level tests use a [separate test package](../../apps/cli/tests)
  with the capabilities needed to exercise CLI commands.
- [Examples](../../examples), [acceptance tests](../../acceptance), and
  [testing tools](../../testing) exercise workflows that cross package boundaries.
  [Benchmarks](../../benchmarks) and [comparisons](../../comparison) own measurement code.

Follow the operation when deciding where to make a change. A new filter belongs
with query filtering and its tests. A new schema push safeguard belongs with
schema push and its acceptance tests. Share code across slices when they need
the same contract, such as a database driver or a schema representation.
Use the [verification guide](verification.md) for cross-package checks.
