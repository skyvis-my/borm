# Borm architecture

Borm is a workspace of Blood packages. [`workspace.blood`](../../workspace.blood)
lists the build units. Each package manifest declares its dependencies and
capabilities. The [package map](../../AGENTS.md) lists focused verification targets.

| Responsibility | Code and ownership |
| --- | --- |
| Define tables and build statements | [Schema](../../packages/query/schema/README.md) owns table definitions, [expressions](../../packages/query/expressions/README.md) owns typed expressions, and [select](../../packages/query/select/README.md) and [mutations](../../packages/query/mutations/README.md) build read and write statements. |
| Generate typed query code | [Codegen](../../packages/tooling/codegen/tool/README.md) turns schemas and static queries into binders and decoders. Edit generator inputs or implementation and regenerate the fixtures. |
| Execute and decode | [PostgreSQL](../../packages/runtime/postgres/README.md), [MySQL](../../packages/runtime/mysql/README.md), [SQLite](../../packages/runtime/sqlite/README.md), and [D1](../../packages/runtime/d1/README.md) handle engine behavior. [Codecs](../../packages/runtime/codecs/README.md) handle value decoding. |
| Manage request and transaction scope | [Integration](../../packages/runtime/integration/README.md) supplies request-scoped wiring, [relations](../../packages/query/relations/README.md) loads related rows, and [transactions](../../packages/runtime/transactions/scope/tx.blood) owns portable transaction scopes and their lifecycle. |
| Evolve schemas | [Introspection](../../packages/schema/introspect/README.md) reads live catalogs, [snapshots](../../packages/schema/snapshots/README.md) normalize schema state, [diff](../../packages/schema/diff/README.md) plans changes, and [migrate](../../packages/schema/migrate/README.md) applies migration files and records progress. [D1 administration](../../packages/schema/d1kit/README.md) handles the Worker-specific path. |
| Expose tooling | The [CLI](../../packages/tooling/cli/README.md) handles project discovery, commands, and reporting. The [site](../../site/README.md) assembles guides and the playground. |

## Checkout layout

- `packages/query/` contains public query construction and relation loading.
- `packages/runtime/` contains drivers, adapters, decoding, and transaction scope.
- `packages/schema/` contains introspection, snapshots, diffing, and migrations.
- `packages/tooling/` contains the CLI and code generator.
- `examples/`, `acceptance/`, `testing/`, and `fixtures/` hold executable examples and verification.
- `benchmarks/`, `comparison/`, `site/`, and `docs/` hold measurements and documentation.

## Where changes belong

Keep SQL construction and parameter ordering with the builder that creates the
statement. Keep connection, transaction, and error recovery behavior at the
execution boundary. Keep schema comparison in the diff package and migration
history in the migration runner. The CLI calls those packages and formats their
results. This keeps the same behavior available to callers outside the CLI.

Examples exercise public entry points. Acceptance tests exercise complete
workflows against disposable databases. Start with the package's own tests
when changing its behavior and use [cross-package checks](verification.md)
when a change crosses one of these boundaries.
