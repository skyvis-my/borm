# Borm documentation

Start with the [typed query example](../README.md#run-a-typed-query) or
[try the CLI with SQLite](../apps/cli/README.md#use-the-checkout-cli).

The [project goals](development/project-goals.md) explain how to measure success.
For code changes, see the [design principles](development/architecture.md#design-principles),
[repository map](development/architecture.md#repository-map), and
[package and test map](../AGENTS.md).

## Build an application

[Bind a Bloodline request to one tenant](../features/typed-queries/borm/context/README.md) with generated models and PostgreSQL row-level security.

| Task | Guide | Package references |
| --- | --- | --- |
| Define and query tables | [Typed SQL workflows](typed-workflows.md) | [Facade imports](../features/typed-queries/borm/README.md), [Schema](../features/define-schema/schema/README.md), [expressions](../features/typed-queries/expressions/README.md), [SELECT](../features/typed-queries/select/README.md), [mutations](../features/write-records/mutations/README.md), [generator](../features/generate-queries/codegen/tool/README.md) |
| Load and update related data | [Queries and transactions](runtime.md) | [Relations](../features/load-relations/relations/README.md), [request scope](../features/scope-requests/integration/README.md), [transactions](../features/run-transactions/transactions/scope/tx_tests.blood), [codecs](../shared/codecs/README.md) |
| Change a database | [Schema to migration](schema-workflow.md) | [Introspection](../features/inspect-schema/introspect/README.md), [snapshots](../features/inspect-schema/snapshots/README.md), [diff](../features/evolve-schema/diff/README.md), [migrations](../features/evolve-schema/migrate/README.md), [CLI recovery](../apps/cli/README.md) |
| Choose a driver | [Adapter performance](adapter-performance.md) | [PostgreSQL](../drivers/postgres/native/README.md), [version support](postgres.md), [MySQL](../drivers/mysql/native/README.md), [SQLite](../drivers/sqlite/native/README.md), [D1](../drivers/d1/README.md), [D1 administration](../features/evolve-schema/d1/README.md) |

## Verify and maintain

Use the [empirical research guide](development/empirical-research.md) to test a proposal against existing behavior.

- [Local checks and recovery tests](development/verification.md) cover individual engines.
  [Local certification](development/local-certification.md) explains the matrix and evidence.
- [Compatibility evidence](development/compatibility.md) records tested behavior.
  The [acceptance plan](development/PLAN.md) describes the original scope and targets.
- [Performance results](performance.md) separate prepared reads from broader
  workloads. See [benchmark methods](../benchmarks/README.md) and
  [client comparisons](../comparison/README.md) for reproduction details.
- [Website build and publication](../apps/site/README.md) covers the guides and benchmark reports.

The [Drizzle export inventories](inventory) list upstream symbols. To refresh
them, run `node tools/maintenance/inventory.cjs <root>` from the checkout with TypeScript
installed under `<root>` and unpacked npm packages in `<root>/<name>@<version>/package`.
