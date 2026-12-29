# Borm schema checks

Build the CLI with `make cli-build` and run `./build/borm <command> --help`
for command options. Run the examples from a configured project.

## Run a first query

Run `bin/borm quickstart` with Python 3, Make and the pinned Blood toolchain.
It fetches dependencies, inserts a product and looks it up by key in memory
using a Blood model. Use `bin/borm quickstart --generated` to check generated
sources and run the generated SQLite examples.

## Generate typed table handles

Use the checkout launcher with Python 3 and a Blood 0.0.26 project that
depends on `borm` and `sql`. Add the checkout's `bin` directory to PATH.
The standalone `build/borm` binary handles migrations. The launcher handles
`codegen` before building that binary and needs no database connection.

Put one or more public row models in a dedicated `models.blood` file.
Keep functions and other declarations in separate files in the same namespace.

```blood
namespace board

@derive(sql.Row)
pub struct Notice {
    pub id: i64
    pub title: str
    pub detail: Option<str>
    pub published: bool
}
```

Run these commands from the directory containing the file.

```sh
borm codegen
borm codegen --check
blood check
```

Commit `models.blood` and the adjacent `models_borm.blood` together.
The generated file exports `NoticeTable` and a typed constant `notices`.
A caller in the same namespace can now write

```blood
pub fn find(id: i64) -> Notice needs { sql.Db } fails { borm.Error } {
    notices.find(id)?
}

pub fn find_optional(id: i64) -> Option<Notice> needs { sql.Db } fails { borm.Error } {
    notices.find_optional(id)?
}

pub fn latest() -> Vec<Notice> needs { sql.Db } fails { borm.Error } {
    notices.select().filter(notices.published.eq(true))
        .order_by(notices.id.desc()).limit(20).all()?
}
```

The generator reads source directly so it can regenerate missing bindings
before the project compiles. It accepts `//` comments, a derive list containing
`sql.Row` (for example `@derive(sql.Row, std.Json)`), and public fields of type `i64`, `str`, `bool`, `f64`,
`Vec<u8>` or a single `Option` around one of those types. Field names are
SQL column names. Use `notices.detail.is_null()` or `is_not_null()` for
nullable predicates. Run `blood check` to verify the generated names and
types with the rest of the application.

Generated `find` calls use fixed SQL for PostgreSQL, SQLite and MySQL.
Only the key value is bound at runtime. `find_optional` returns `.None` when
the key has no match. Keep a pooled `sql.Db` provider at the application
boundary. In a Bloodline starter, reuse the existing
`bloodline_borm.Session(pool)` and keep every Borm package on the same
revision. A lookup by key does not include authorization predicates.
Use a scoped read for tenant-specific access.

### Names and keys

The default is snake case with a simple English plural suffix, so
`Notice` becomes `notices` and `ProductCategory` becomes `product_categories`.
Override irregular names or a different unique lookup field explicitly.
For example, for a model with a non-null `slug: str` field, run

```sh
borm codegen src/models.blood --table Notice=announcements --key Notice=slug
borm codegen src/models.blood --table Notice=announcements --key Notice=slug --check
```

This writes `src/models_borm.blood` and gives `announcements.find` and
`announcements.find_optional` a `str` argument. Repeat flags for other models.
For one model, the `Notice=` prefix is optional. The table name also names the
constant.
With no `id` or explicit key, the handle has `select()` and `insert()` only.
A key-only model has no patchable fields, so it omits `patch()`.
A key must be non-null. The marker does not enforce uniqueness or add
tenant filters. Call `find_by` or `find_by_optional` on a scoped read to
preserve its filters.

Run `--check` in CI with the same source and overrides. Missing or stale
bindings return exit code 2 without writing. Generation refuses to replace
a file without its generated header. Regenerate after editing a model and
remove the old output if you rename the source file.

### Insert, patch and delete

The same command generates `NoticeInsert` and `NoticePatch` from `Notice`.
Blood infers these types from `.{ ... }`. In a function with
`needs { sql.Db } fails { borm.Error }`, use the same constant for all operations.

```blood
let draft = notices.insert(.{ id: 42, title: "O'Brien", published: false })?
let edited = notices.patch(draft.id, .{
    published: .Some(true),
    detail: borm.set("First edition")
})?
let saved = notices.find(edited.id)?
let cleared = notices.patch(saved.id, .{ detail: borm.clear() })?
let removed = notices.delete(cleared.id)?
```

Each write binds its values and returns the affected `Notice` with one
`RETURNING` statement on PostgreSQL or SQLite. MySQL 8 lacks this form of
`RETURNING`. Use `--read-only` to omit all write inputs and methods.

- **Insert** requires every non-null field, including the key. A row model
  carries no identity or database-default metadata. Omit nullable fields to
  use their database defaults, or pass `borm.clear()` for explicit SQL NULL.
- **Patch** leaves omitted fields unchanged. Supply `.Some(value)` for
  non-null fields and `borm.set(value)` or `borm.clear()` for nullable fields.
  The input excludes the key. An empty patch fails before execution.
- **Patch and delete** filter only by the chosen key. Use a database-enforced
  unique key. A non-unique predicate can modify multiple rows before a
  returned-row count error. For tenant filters or composite keys use an
  explicitly scoped mutation.

Use the launcher and Borm runtime from the same revision. With an older
read-only runtime, pass `--read-only` for both generation and drift checks.
Use `borm generate` for migrations and the
[static query generator](../../features/generate-queries/codegen/tool/README.md)
for custom SQL binders and schema-based inputs.

## Use the checkout CLI

Start in the checkout root with `sqlite3` and `psql` on PATH. This example uses a temporary SQLite project.

```sh
make cli-build
export PATH="$PWD/bin:$PATH"
cd "$(mktemp -d)"
export BORM_DB_URL=dev.db
borm init --dialect sqlite
borm check
borm generate
borm migrate
borm drift
borm verify
borm studio --query 'SELECT 1 AS probe'
```

Use `borm verify --live` to require a comparison with the configured database.
It exits with code 3 if the connection URL is missing or the comparison fails.
After an interrupted migration publication, rerun `borm generate` with the
same project and directory. Keep the SQL, snapshot, checksums and journal
together when moving or merging generated migrations.

Use `borm studio` to serve the local inspector on loopback. The inspector
handles one request at a time and defaults to read-only queries.
For PostgreSQL, use `init --dialect postgresql`, provide a disposable database
URL through the environment and give `verify --scratch-url` a separate empty
database. PostgreSQL `drift --against replay` creates and drops its own scratch
database, so the role needs `CREATEDB`. The default snapshot comparison
requires no such privilege. Run `make cli-check` in the checkout to test both workflows.

## Preview schema changes before applying

| Goal | Preview | Write |
| --- | --- | --- |
| Create versioned migration files | `borm generate --dry-run` | `borm generate` writes SQL and metadata |
| Apply pending migration files | `borm migrate --dry-run` | `borm migrate` applies SQL and records history |
| Sync the database directly to the project schema | `borm push --dry-run --json` | `borm push` applies the planned SQL |
| Record migration history for an existing schema | `borm baseline --dry-run` | `borm baseline --yes` records the selected files |

Use the same config and database options for preview and apply. Use
`--fail-on-destructive` with `plan`, `diff`, `generate`, `migrate` or `push` to
exit 5 when the command detects destructive changes, including in dry runs.
For a reviewed destructive apply, `--allow-destructive` permits those changes
in `migrate` and `push`. An explicit `--fail-on-destructive` still takes precedence.

## Rename review in previews

`borm plan` and `borm generate --dry-run` list the rename candidates the diff planner
scored under `renameSuggestions`. Each candidate reports its kind, confidence, whether a
tied alternative makes it `ambiguous`, whether `--rename` or `--renames` named that exact
pair (`selected`), and the flag that selects it. Candidates are advice: an unselected
table or column still plans a drop and a create, and an ambiguous pair is never
`recommended`, so no rename reaches a migration without an explicit selection.
`plan --sql-only` and a generation that writes files keep their previous output.

## Snapshot and journal versions

`borm generate` writes each snapshot as `"format": "borm.snapshot"` with
`"formatVersion": 1`, and stamps every journal entry with journal version `7`.
Those are the only supported versions: the snapshot reader rejects any other
`formatVersion`, and `borm generate` copies the journal header through unchanged,
so a header naming another version keeps circulating.

`borm.json` also carries a `snapshotVersion` key, which `borm init` scaffolds as
the number `7`. All project commands reject other values, including the string
`"7"`. Existing projects may omit this key.

An explicit `--config DIR` looks only in that directory for `borm.json` or
`borm.config.json`. Omit the flag to search parent directories. With `--json`,
usage errors return a JSON object on stdout and exit 2. Combine `--json` with
`--help` or `--version` for a JSON object containing `help` or `version`.
PostgreSQL accepts `postgresql`, `postgres` and `pg`.

`borm check` additionally warns when `_journal.json` keeps a header version other
than `7` while its entries are stamped `7`. Rerunning `borm generate` preserves
that header, so edit it back to `"7"` yourself. The warning does not fail a plain
run; use `borm check --strict` to make it do so.

## SQLite rebuilds

When a project omits both `checkConstraints` and `checks`, `borm push` carries
existing CHECK rules into the replacement table and any requested snapshot.
An explicit list must account for the existing rules. To change the expression
of a named constraint, use its existing name. Use a reviewed custom migration
to remove a rule.

During a table swap, Borm keeps the stored views and checks that they resolve
before committing. If the database contains views, `push --dry-run` rehearses
the rebuild on a temporary database copy. Allow disk space for that copy.
An unrelated broken view can also block a rebuild.

`borm push --json` reports the statements it prepared under `sql`, next to the
plan steps. A preview and an apply report the same script, so automation can
review the `PRAGMA` toggles and view probes that the per-step SQL omits. The
SQLite executor wraps those statements in one transaction; MySQL runs them one
at a time.

## PostgreSQL index recovery

A failed concurrent index build can leave a catalog entry. Run
`borm drift --against schema --json` and review the proposed repair. An
invalid unique index may still enforce uniqueness. Resolve duplicate rows
before rebuilding it and review any destructive steps before approval.

## MySQL drift

`borm drift --against schema` compares the live catalog with the configured
project schema. `borm drift --against snapshot` uses the latest snapshot in
the migration metadata directory and is the default. The command exits
with code 4 on drift. Use `--zero-on-drift` to return 0 while retaining the
report. MySQL rejects `--against replay` with exit code 3.

Use client configuration for credentials and a password-free URL such as
`mysql://root@localhost/example`.

## Verification

Run `make cli-check` for SQLite and PostgreSQL and `make mysql-push` for
the disposable MySQL 8 integration tests.

## Generate tenant models

Place `model.borm.json` beside `model.blood` and run `bin/borm codegen path/to/model.blood`
from the checkout root. See the [working example](../../examples/products/notices/tenant/model.borm.json).

```json
{"tenant":["Project=tenant_id"],"soft_delete":["Project=deleted_at"],"managed":["Project=updated_by"]}
```

The equivalent options are `--tenant Project=tenant_id`, `--soft-delete Project=deleted_at`
and `--managed Project=updated_by`. Omit policies for ordinary models.
Managed fields stay out of generated write inputs. Supply database defaults or
triggers for them. Generation does not migrate the database. Review policy
changes before using `--replace-policy` to override the existing output's
protection against policy removal or replacement.

Add `--repositories` to generate a service and provider per model. For a
`Project` mapped to `projects`, handlers declare `needs { Projects }` and call
`Projects.find(id)?`. The `BormProjects` provider uses the model's configured
database capability. See the [Bloodline starter](../../features/typed-queries/borm/context/README.md#start-a-bloodline-application).

Use `bin/borm policy-sql path/to/model.blood --require-classification` to
print an initial PostgreSQL migration. Declare shared models with
`"global":["Currency"]`. Strict mode rejects missing classifications.
Tenant tables get a composite primary key when the model defines a key,
forced RLS and tenant checks on reads and writes. The migration generator
supports the managed actor field `updated_by`. Review additional constraints,
foreign keys, grants and subsequent migrations separately.
