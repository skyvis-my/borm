# Working on Borm

Run commands from the checkout root. Check Blood 0.0.26 with `make toolchain`.
On a fresh checkout, run `blood pkg fetch`. See the [quickstart](README.md#run-a-typed-query)
for prerequisites. Use `blood guide` for language rules, `blood guide std`
for signatures and `blood guide list` for topics.

## Decide what to change

Use the [repository map](docs/development/architecture.md#repository-map)
when you are unsure which directory owns a change. Read the nearest package
README and tests. Find package paths in
[workspace.blood](workspace.blood) and compiler names in each `package.blood`.

- For a new idea, identify the caller’s problem and choose a measurable
  [success criterion with $project-goals](.agents/skills/project-goals/SKILL.md).
  Check whether an existing API already meets it.
- Use the [$design-principles skill](.agents/skills/design-principles/SKILL.md)
  to resolve trade-offs. Preserve explicit write scope, visible query costs
  and engine-specific guarantees.
- When a decision depends on an assumption, use the local
  [$empirical-research skill](.agents/skills/empirical-research/SKILL.md).
  State what would change the decision, then compare the current behavior
  and proposal on the same inputs. Use the smallest check that can settle it.

## Find the focused check

Use `make help` to list these checks and `make <target>` to run one.
Make serializes targets within one invocation. Run separate Make and Blood
commands one at a time per checkout because a new build can supersede an active one.

| Area | Start in | Make targets |
| --- | --- | --- |
| Schema and typed queries | [Schema](features/define-schema), [queries](features/typed-queries) | `ddl`, `catalog`, `compound` |
| Writes and transactions | [Writes](features/write-records), [transactions](features/run-transactions) | `native`, `bulk-plan` |
| Relations and request scope | [Relations](features/load-relations), [requests](features/scope-requests) | `eager`, `host-check` |
| Drivers and decoding | [Drivers](drivers), [codecs](shared/codecs) | `native`, `sqlite-native`, `mysql-native` |
| D1 Worker and administration | [Worker](drivers/d1), [administration](features/evolve-schema/d1) | `d1-worker`, `d1-admin` |
| Schema lifecycle | [Inspection](features/inspect-schema), [evolution](features/evolve-schema) | `introspection`, `snapshots`, `schema-diff`, `migrations` |
| Static queries | [Generator](features/generate-queries) | `codegen`, `generated-check` |
| CLI | [Commands](apps/cli), [launcher](bin) | `cli-check`, `mysql-migrations`, `mysql-push` |
| Examples and test harnesses | `examples`, `tests`, `tools` | `fixtures`, `matrix-tests` |
| Measurements and website | `benchmarks`, `comparison`, `apps/site` | `parity-tests`, `site` |

## Keep changes scoped

- Keep implementation, tests and package guidance together. Drivers own
  engine-specific execution. Move code to `shared/` when multiple capabilities use it.
- Edit [generator inputs](features/generate-queries/codegen/fixtures/codegen.json)
  and regenerate using the [generator guide](features/generate-queries/codegen/tool/README.md).
  Verify with `make codegen`.
- Use synthetic data and disposable databases. Keep credentials out of fixtures.
- Search tracked files with `git grep`. Ignore output in `build/` and `artifacts/`.
  Check for nested checkouts before cleaning either directory.
- Link cross-package guides from the [docs index](docs/README.md). Keep at
  most nine tracked files directly in each directory.

## Verify before handing back

- After Blood edits, run `blood check` and `blood test`. Prefer `make native`
  for the full native suite with disposable PostgreSQL, generated DDL and lint.
  Plain `blood test` can skip live database coverage.
- For cross-package code changes, run `make check`. It includes `native` and
  an intentional compiler rejection. Use the [verification guide](docs/development/verification.md)
  for additional engine and recovery checks.
- Run `make layout` and `git diff --check`. For documentation edits, verify
  changed links, anchors and command names.
- Report what passed, failed or went untested. Scope claims to the engine,
  version and workload exercised. Keep [verified behavior](docs/development/compatibility.md)
  distinct from [planned coverage](docs/development/PLAN.md).
