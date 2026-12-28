# fixtures

Everything here is input to the tests. Nothing is generated at test time, and no fixture needs a
database, a network connection, or Node.

Three groups:

| Folder | What it is |
| --- | --- |
| `drizzle/` | Migration folders in Drizzle Kit's own formats — the files the importer has to read. |
| `native/` | Documents in this package's canonical format — the files it emits and re-reads. |
| `invalid/` | Documents and folders that must be rejected, one failure mode each. |

## What is real, and what is not

Every fixture is classified by how it came to exist. Only the first two rows are bytes a Kit wrote.

| Kind | Meaning |
| --- | --- |
| **real** | Produced by a `drizzle-kit generate` run and copied without editing. |
| **real + hand-edited** | Real output with one field completed by hand, noted below. |
| **derived** | Produced by a script in this folder from a real fixture. |
| **hand-authored** | Written to the specification, with no upstream file of that shape available. |

The exact drizzle-kit releases are **not recorded** in this repository. What the files themselves
show is recorded below: snapshot `version`, journal `version`, and whether `footprints` are present
(`footprints` only appear in the 1.x documents, which is how the two generations are told apart
here). The 1.x documents came from a drizzle-kit 1.0.0-rc.6 run reported by the collection step;
that attribution is not independently verifiable from the files.

## `drizzle/`

| Fixture | Layout | Snapshot versions | Dialect | Entries | Provenance |
| --- | --- | --- | --- | --- | --- |
| `pg-v7-features` | journal (v7) | 7 | postgresql | 1 | real — the widest single state: schemas, enums, sequences, roles, views, generated and identity columns, expression indexes |
| `pg-v7-chain` | journal (v7) | 7 | postgresql | 2 | real — two migrations, with `--> statement-breakpoint` SQL |
| `pg-v7-pair` | journal (v7) | 7 | postgresql | 1 | real — the small PostgreSQL database also rendered as `v8-entities-pair` / `v10-entities-pair` |
| `pg-v7-rename` | journal (v7) | 7 | postgresql | 2 | real — and its `_meta` rename maps are **empty**, which is what that Kit wrote |
| `pg-v6-rename` | journal (v6) | 6 | postgresql | 2 | real + hand-edited — entry 1's `_meta.{tables,columns}` were filled in by hand, keyed as Kit's `prepareMigrationKey` writes them (`"public"."posts"`) |
| `pg-v5-features` | journal (v5) | 5 | postgresql | 1 | real — the only fixture whose snapshot spells the dialect `"pg"` |
| `mysql-v5` | journal (v7) | 5 | mysql | 1 | real — `autoincrement` flags, `boolean` columns, a primary key named after its column (`users_id`) |
| `sqlite-v6` | journal (v7) | 6 | sqlite | 2 | real — no schemas, `unique` constraints inline, `_meta` empty maps |
| `v10-entities-chain` | folder | 10 | postgres | 3 | real — base plus two diff documents; carries `footprints` |
| `v10-entities-pair` | folder | 10 | postgres | 1 | real — the `pg-v7-pair` database rendered by Kit 1.x |
| `v8-entities-pair` | folder | 8 | postgres | 1 | derived — rows rebuilt from the real `v10-entities-pair` by undoing `upToV8`/`upToV9` (no `footprints`, no `type`, `renames` list kept), id copied from `pg-v7-pair` |
| `v8-entities-chain` | folder | 8 | postgres | 2 | derived — same treatment for the `pg-v6-rename` database, ids copied so the two chains stay comparable |
| `v8-entities-features` | folder | 8 | postgres | 1 | derived — `v8-entities-chain`'s base state, alone, before its rename migration |
| `v9-entities-features` | folder | 9 | postgres | 1 | derived — `bf_snapshots_fixtures`: the real v10 base with `concurrently` on index rows (the only 9→10 change) |
| `v10-entities-indexdeltas` | folder | 10 | postgres | 2 | derived — `bf_snapshots_fixtures`: a base plus a diff whose operations address index rows |

Derived 1.x fixtures carry a placeholder `migration.sql` (`-- derived fixture: no SQL was generated
for this snapshot`) instead of invented SQL.

`v9-entities-features` and `v10-entities-indexdeltas` were produced by the Blood fixture generator; the three
`v8-entities-*` folders were assembled the same way in an earlier session from the real nested and
v10 fixtures listed above, and no script for them is kept here. Their shape is pinned by
the canonical digest assertions in `../src/snapshot_tests.blood` instead.

## `native/`

Hand-authored canonical documents — the format this package emits, used to test the reader and
writer against something other than the Drizzle import path.

| Fixture | What it exercises |
| --- | --- |
| `basic.snapshot.json` | The smallest legal document: one table, `id` equal to the origin id, empty `prevIds`, and columns carrying only the four keys that are always written |
| `full.snapshot.json` | Every section, including `policies` (which no supported Kit emits), an explicit composite primary key, RLS on a table, an expression index with `opclass`/`nullsFirst`, a sequence, roles, renames, and a view with `columns`, `using`, `tablespace` and `withNoData` |
| `sqlite.snapshot.json` | `dialect: "sqlite"` with `schema: null` tables, autoincrement columns, and a unique constraint written without `nullsNotDistinct` |
| `mysql.snapshot.json` | `dialect: "mysql"` with `schema: null` tables, inline `enum` and `decimal` types, a stored generated column, a `PRIMARY` key, unique and descending indexes, and `CHECK` clauses in the shape MySQL reports them |

## `invalid/`

43 entries: 32 documents, 10 folders that must fail the chain walk, and 1 folder that must load
with exactly two warnings. Each is asserted by name in `../src/snapshot_tests.blood`.

| Group | Names |
| --- | --- |
| Not readable as any format | `not-an-object.json`, `bad-json.json`, `unknown-format.json`, `unrecognized-document.json`, `newer-format-version.json`, `unsupported-dialect.json` |
| Nested version out of range | `pg-nested-version-{0,9,11}.json`, `sqlite-nested-version-2.json`, `mysql-nested-version-6.json` |
| Malformed nested sections | `nested-table-no-columns.json`, `nested-table-not-an-object.json`, `nested-column-no-type.json`, `nested-fk-no-target.json`, `nested-bad-rename-key.json`, `nested-bad-rename-arity.json` |
| Malformed 1.x rows | `entity-unknown-type.json`, `entity-rows-not-a-list.json`, `duplicate-table.json`, `column-missing-name.json` |
| Bad references | `pk-unknown-column.json`, `fk-undeclared-target.json`, `fk-arity-mismatch.json`, `policy-unknown-table.json` |
| Bad renames | `rename-unknown-kind.json`, `rename-bad-arity.json` |
| Bad delta operations | `delta-unknown-op.json`, `delta-create-collision.json`, `delta-alter-missing-key.json`, `delta-alter-no-set.json`, `delta-not-an-object.json` |
| Chain failures | `chain-parent-collision`, `chain-broken-link`, `chain-dialect-mismatch`, `chain-journal-dialect`, `chain-missing-snapshot`, `chain-ambiguous-sql`, `chain-duplicate-id`, `chain-empty-journal`, `folder-delta-orphan`, `folder-no-snapshot` |
| Chain warnings | `chain-stale-timestamps` (out-of-order `when`, and an `idx` that does not match its position) |

`chain-*` folders are journal layout; `folder-*` are 1.x folder layout.

Regenerate the synthetic fixtures from the repository root.

```sh
blood run bf_snapshots_fixtures.main
```

Pass an output directory and fixture source directory after `--` to generate into a separate
location. The generator writes `invalid/`, `drizzle/v9-entities-features/` and
`drizzle/v10-entities-indexdeltas/` under the output directory. It uses the existing v10 base
under the source directory.
