# Borm documentation

Start with the [typed query example](../README.md#run-a-typed-query) or
[try the CLI with SQLite](../packages/tooling/cli/README.md#use-the-checkout-cli).
For code changes, see the [architecture guide](development/architecture.md) and the
[package and test map](../AGENTS.md).

## Build an application

| Task | Guide | Package references |
| --- | --- | --- |
| Define and query tables | [Typed SQL workflows](typed-workflows.md) | [Schema](../packages/query/schema/README.md), [expressions](../packages/query/expressions/README.md), [SELECT](../packages/query/select/README.md), [mutations](../packages/query/mutations/README.md), [generator](../packages/tooling/codegen/tool/README.md) |
| Load and update related data | [Queries and transactions](runtime.md) | [Relations](../packages/query/relations/README.md), [request scope](../packages/runtime/integration/README.md), [transactions](../packages/runtime/transactions/scope/tx_tests.blood), [codecs](../packages/runtime/codecs/README.md) |
| Change a database | [Schema to migration](schema-workflow.md) | [Introspection](../packages/schema/introspect/README.md), [snapshots](../packages/schema/snapshots/README.md), [diff](../packages/schema/diff/README.md), [migrations](../packages/schema/migrate/README.md), [CLI recovery](../packages/tooling/cli/README.md) |
| Choose a driver | [Adapter performance](adapter-performance.md) | [PostgreSQL](../packages/runtime/postgres/README.md), [version support](postgres.md), [MySQL](../packages/runtime/mysql/README.md), [SQLite](../packages/runtime/sqlite/README.md), [D1](../packages/runtime/d1/README.md), [D1 administration](../packages/schema/d1kit/README.md) |

## Verify and maintain

- [Local checks and recovery tests](development/verification.md) cover individual engines.
  [Local certification](development/local-certification.md) explains the matrix and evidence.
- [Compatibility evidence](development/compatibility.md) records tested behavior.
  The [acceptance plan](development/PLAN.md) describes the original scope and targets.
- [Performance results](performance.md) separate prepared reads from broader
  workloads. See [benchmark methods](../benchmarks/README.md) and
  [client comparisons](../comparison/README.md) for reproduction details.
- [Website build and publication](../site/README.md) covers the playground and reports.

The [Drizzle export inventories](inventory) list upstream symbols. To refresh
them, run `node tools/maintenance/inventory.cjs <root>` from the checkout with TypeScript
installed under `<root>` and unpacked npm packages in `<root>/<name>@<version>/package`.
