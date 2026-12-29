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

## Repository map

Start with the kind of change you want to make. The capability table above
then points to the specific feature.

| What you want to change | Where to look |
| --- | --- |
| Query, schema, or migration behavior | [Features](../../features). Keep focused tests beside the implementation. |
| Database connection, wire protocol, or statement execution | [Drivers](../../drivers), grouped by database engine. Start in the feature if the change is about planning the operation. |
| Codecs or adapters used by multiple features | [Shared packages](../../shared). |
| CLI commands or the public website | [CLI](../../apps/cli/README.md) or [website](../../apps/site/README.md). User-facing command launchers live in [bin](../../bin). |
| A runnable usage example | [Examples](../../examples). |
| An end-to-end library workflow across packages | [Acceptance](../../tests/acceptance). CLI process checks belong in [CLI tests](../../apps/cli/tests). |
| Reusable test helpers, synthetic database setup | [Test support](../../tests/support/README.md). |
| Compiler rejection cases or test orchestration | [Negative cases](../../tests/negative) or [test scripts](../../tests/scripts). |
| Checked-in inputs from upstream projects | [Upstream fixtures](../../tests/fixtures/upstream). Inputs specific to a package live with that package. |
| How contributors run checks, prepare databases, or maintain the repo | [Tools](../../tools), invoked through the [Makefile](../../Makefile). |
| Benchmark workloads or comparisons with other libraries | [Benchmarks](../../benchmarks/README.md) or [comparison](../../comparison/README.md). |
| Guides spanning multiple packages | [Documentation](../README.md). Package-specific usage and contracts live in package READMEs. |
| CI workflows or local agent guidance | [GitHub configuration](../../.github) or [agent skills](../../.agents/skills). |

Use [workspace.blood](../../workspace.blood) for the compiler package paths
and the [focused check table](../../AGENTS.md#find-the-focused-check) for
the corresponding Make targets. Local output goes under `build/` and
`artifacts/`. The website publishing checkout lives under `build/pages/`
when present. Check for it before cleaning build output.

## Design principles

Use these rules when two designs would both work.

- **Check each assumption as soon as it becomes knowable.** Encode a fixed
  projection’s types and nullability in its signature. Validate a dynamic
  projection when its shape is available. Keep a database round trip for
  facts only the driver can confirm, such as returned column names.
- **Keep SQL and its cost visible.** Let callers inspect the statement and
  bound parameters separately before execution. When a relation loader adds
  queries, document how the query count grows with the number of parents.
- **Require explicit intent when a mistake could widen a write.** A missing
  filter and a deliberate whole-table update look identical in SQL. Preserve
  the distinction in the API, as the [strict mutation tests](../../features/write-records/mutations/predicates/strict_tests.blood)
  do with `confirm_all_rows()`.
- **Share behavior only where engines agree.** If an engine cannot honor a
  transaction guarantee, expose the limitation before execution. Keep a
  narrower operation specific to that engine when a fallback could leave
  callers with partially applied changes.
- **Match evidence to the promise.** A rendering test can establish placeholder
  order. A rollback guarantee needs a failing operation on the target engine
  and a check of the rows left behind. Scope [compatibility claims](compatibility.md)
  to the paths those checks exercise.

## Boundaries

- [Drivers](../../drivers) own database connections and engine-specific execution.
  [Shared packages](../../shared) contain codecs and adapters reused across features.
- [Apps](../../apps) provide entry points. The CLI dispatches to command slices under
  [its feature directory](../../apps/cli/src/features). Schema pull, schema push,
  and drift detection each have their own command implementation. The CLI's
  process-level tests use a [separate test package](../../apps/cli/tests)
  with the capabilities needed to exercise CLI commands.
- [Examples](../../examples), [acceptance tests](../../tests/acceptance), and
  [testing tools](../../tests/support) exercise workflows that cross package boundaries.
  [Benchmarks](../../benchmarks) and [comparisons](../../comparison) own measurement code.

Follow the operation when deciding where to make a change. A new filter belongs
with query filtering and its tests. A new schema push safeguard belongs with
schema push and its acceptance tests. Share code across slices when they need
the same contract, such as a database driver or a schema representation.
Use the [verification guide](verification.md) for cross-package checks.
