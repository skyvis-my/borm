# Borm architecture

Borm is a workspace of Blood packages. [`workspace.blood`](../workspace.blood)
lists the build units. Each package manifest declares its dependencies and
capabilities. The [package map](../AGENTS.md) lists focused verification targets.

| Responsibility | Code and ownership |
| --- | --- |
| Define tables and build statements | [Schema](../schema/README.md) owns table definitions, [expressions](../expressions/README.md) owns typed expressions, and [select](../select/README.md) and [mutations](../mutations/README.md) build read and write statements. |
| Generate typed query code | [Codegen](../codegen/tool/README.md) turns schemas and static queries into binders and decoders. Edit generator inputs or implementation and regenerate the fixtures. |
| Execute and decode | [PostgreSQL](../postgres/README.md), [MySQL](../mysql/README.md), [SQLite](../sqlite/README.md), and [D1](../d1/README.md) handle engine behavior. [Codecs](../codecs/README.md) handle value decoding. |
| Manage request and transaction scope | [Integration](../integration/README.md) supplies request-scoped wiring, [relations](../relations/README.md) loads related rows, and [transactions](../transactions/tx.blood) owns portable transaction scopes and their lifecycle. |
| Evolve schemas | [Introspection](../introspect/README.md) reads live catalogs, [snapshots](../snapshots/README.md) normalize schema state, [diff](../diff/README.md) plans changes, and [migrate](../migrate/README.md) applies migration files and records progress. [D1 administration](../d1kit/README.md) handles the Worker-specific path. |
| Expose tooling | The [CLI](../cli/README.md) handles project discovery, commands, and reporting. The [site](../site/README.md) assembles guides and the playground. |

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
