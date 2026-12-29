# Borm documentation

Start with the [typed query example](../README.md#run-a-typed-query) or
[try the CLI with SQLite](../cli/README.md#use-the-checkout-cli).
For code changes, see the [architecture guide](architecture.md) and the
[package and test map](../AGENTS.md).

## Build an application

| Task | Guide | Package references |
| --- | --- | --- |
| Define and query tables | [Typed SQL workflows](typed-workflows.md) | [Schema](../schema/README.md), [expressions](../expressions/README.md), [SELECT](../select/README.md), [mutations](../mutations/README.md), [generator](../codegen/tool/README.md) |
| Load and update related data | [Queries and transactions](runtime.md) | [Relations](../relations/README.md), [request scope](../integration/README.md), [transactions](../transactions/tx_tests.blood), [codecs](../codecs/README.md) |
| Change a database | [Schema to migration](schema-workflow.md) | [Introspection](../introspect/README.md), [snapshots](../snapshots/README.md), [diff](../diff/README.md), [migrations](../migrate/README.md), [CLI recovery](../cli/README.md) |
| Choose a driver | [Adapter performance](adapter-performance.md) | [PostgreSQL](../postgres/README.md), [version support](postgres.md), [MySQL](../mysql/README.md), [SQLite](../sqlite/README.md), [D1](../d1/README.md), [D1 administration](../d1kit/README.md) |

## Verify and maintain

- [Local checks and recovery tests](verification.md) cover individual engines.
  [Local certification](local-certification.md) explains the matrix and evidence.
- [Compatibility evidence](compatibility.md) records tested behavior.
  The [acceptance plan](PLAN.md) describes the original scope and targets.
- [Performance results](performance.md) separate prepared reads from broader
  workloads. See [benchmark methods](../benchmarks/README.md) and
  [client comparisons](../comparison/README.md) for reproduction details.
- [Website build and publication](../site/README.md) covers the playground and reports.

The [Drizzle export inventories](inventory/) list upstream symbols. To refresh
them, run `node tools/inventory.cjs <root>` from the checkout with TypeScript
installed under `<root>` and unpacked npm packages in `<root>/<name>@<version>/package`.
