# Working on Borm

Run commands from the checkout root. Use Blood 0.0.25 (`make toolchain`),
then `blood pkg fetch` on a fresh checkout. See the [quickstart](README.md#run-a-typed-query)
for prerequisites. Use `blood guide` for language rules, `blood guide std`
for signatures and `blood guide list` for topics.

## Find the change and its check

Read the nearest package README and tests first. Use [workspace.blood](workspace.blood)
for package paths and the local `package.blood` for the compiler name.

| Area | Start in | Focused Make targets |
| --- | --- | --- |
| Public API and query builders | [typed queries](features/typed-queries), [writes](features/write-records), [schema definitions](features/define-schema) | catalog, compound |
| Loading and request scope | `features/load-relations/relations`, `features/scope-requests/integration`, `features/run-transactions/transactions` | eager, host-check, native |
| Drivers and decoding | [drivers](drivers), [codecs](shared/codecs) | native, sqlite-native, mysql-native |
| Worker and administration | `drivers/d1`, `features/evolve-schema/d1` | d1-worker, d1-admin |
| Schema lifecycle | [inspection](features/inspect-schema), [evolution](features/evolve-schema) | introspection, snapshots, schema-diff, migrations |
| Static queries and CLI | [static queries](features/generate-queries), [CLI](apps/cli), `bin` | codegen, cli-check, mysql-migrations, mysql-push |
| Examples and test harnesses | examples, testing, fixtures, acceptance, tools | fixtures, matrix-tests |
| Measurements and website | benchmarks, comparison, apps/site | parity-tests, site |

After Blood edits, run `blood check` and `blood test`. Prefer `make native`
for the full native suite with disposable PostgreSQL, generated DDL and lint.
Run `make check` for cross-package changes. It includes native checks and
an intentional compiler rejection. See [verification](docs/development/verification.md)
for engine-specific checks outside that suite.

## Keep changes scoped

- Group a capability’s implementation and tests together. Put shared code under
  `drivers/` or `shared/` only when it serves multiple capabilities.
- Keep at most nine tracked files directly in each directory. Run `make layout`.

- Use synthetic data and disposable databases. Keep credentials out of fixtures.
- Edit [generator inputs](features/generate-queries/codegen/fixtures/codegen.json) and regenerate via the
  [generator guide](features/generate-queries/codegen/tool/README.md). Verify with `make codegen`.
- Keep package details beside the code. Link cross-package guides from the
  [docs index](docs/README.md). Distinguish planned features from tested behavior.
- Search tracked files with `git grep`. Ignore local output in `build/` and
  `artifacts/`. Check for nested checkouts before cleaning build directories.
