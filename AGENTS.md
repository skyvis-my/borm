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
| Public API and query builders | [packages/query](packages/query) | catalog, compound |
| Loading and request scope | `packages/query/relations`, `packages/runtime/integration`, `packages/runtime/transactions` | eager, host-check, native |
| Drivers and decoding | [packages/runtime](packages/runtime) | native, sqlite-native, mysql-native |
| Worker and administration | `packages/runtime/d1`, `packages/schema/d1kit` | d1-worker, d1-admin |
| Schema lifecycle | [packages/schema](packages/schema) | introspection, snapshots, schema-diff, migrations |
| Static queries and CLI | [packages/tooling](packages/tooling), `bin` | codegen, cli-check, mysql-migrations, mysql-push |
| Examples and test harnesses | examples, testing, fixtures, acceptance, tools | fixtures, matrix-tests |
| Measurements and website | benchmarks, comparison, site | parity-tests, site |

After Blood edits, run `blood check` and `blood test`. Prefer `make native`
for the full native suite with disposable PostgreSQL, generated DDL and lint.
Run `make check` for cross-package changes. It includes native checks and
an intentional compiler rejection. See [verification](docs/development/verification.md)
for engine-specific checks outside that suite.

## Keep changes scoped

- Keep at most nine tracked files directly in each directory. Run `make layout`.

- Use synthetic data and disposable databases. Keep credentials out of fixtures.
- Edit [generator inputs](packages/tooling/codegen/fixtures/codegen.json) and regenerate via the
  [generator guide](packages/tooling/codegen/tool/README.md). Verify with `make codegen`.
- Keep package details beside the code. Link cross-package guides from the
  [docs index](docs/README.md). Distinguish planned features from tested behavior.
- Search tracked files with `git grep`. Ignore local output in `build/` and
  `artifacts/`. Check for nested checkouts before cleaning build directories.
