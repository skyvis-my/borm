---
name: borm
description: Add released Borm packages to a Blood application, set up typed SQL reads, or verify a Bloodline PostgreSQL starter.
---

# Integrate Borm

Inspect the application's package, workspace, lockfile and database adapter first.
Keep existing compatible pins. These examples target Blood 0.0.26 and Borm
v0.2.0. Use the application's existing database provider. A query builder alone
does not provide a connection.

## Standalone Blood application

Merge the following entries into the consuming package. Preserve its name,
dependencies and grants. In a workspace, keep the capability grants at the
workspace level and qualify the path through the consuming member as needed.

```blood
Package {
    name: "consumer"
    grants: [Grant { via: ["borm", "borm.sql_driver"], caps: [.Clock] }]
    deps: [
        Dep { name: "borm", source: .Git { url: "https://github.com/skyvis-my/borm.git", tag: "v0.2.0", path: "features/typed-queries/borm" }, caps: [.Clock] }
        Dep { name: "sql", source: .Blood, caps: [.Clock] }
    ]
}
```

Run `blood pkg lock` after manifest changes. Review the lock diff for unrelated
updates, then run `blood pkg fetch --frozen`, `blood check` and `blood test`
serially. Keep the lockfile with the manifest.

For a model derived with `@derive(sql.Row)`, use
`borm.table<Product>("products").primary_key("id").find(id)?` inside a
function with `needs { sql.Db } fails { borm.Error }`. Preserve tenant and
authorization filters by using the scoped read's `find_by` instead of starting
a new lookup. Key markers do not create constraints.

For direct field access, adapt the [typed notices table](https://github.com/skyvis-my/borm/blob/v0.2.0/examples/products/notices/table.blood).
Keep public row declarations in a dedicated models.blood file. Run the
v0.2.0 checkout launcher with `borm codegen models.blood`, then repeat with
`--check` in CI. Commit the adjacent models_borm.blood. Use `--read-only`
for views or where writes are unnecessary. Only patch or delete by a
database-enforced unique key. Generated writes use RETURNING on PostgreSQL
and SQLite. Omit nullable fields for defaults, use `borm.set(value)` for
values and `borm.clear()` for SQL NULL. Never edit generated output.

Verify at least
one representative query against a disposable database when a provider is
available. Report compile-only verification separately.

## Bloodline

For a new PostgreSQL project, use the framework's `./bloodline-cli new inventory --with borm --db postgres`
from a checkout with the Borm starter. Choose a fresh destination. Inside it,
run `blood pkg fetch --frozen`, `blood check` and `blood test hp`.
Check existing starter pins before adding dependencies. Reuse the existing
`bloodline_borm.Session(pool)` for queries. Do not add a transitive grant
for a direct dependency already granted on its Dep edge. Keep the migration CLI revision aligned
with the starter. Leave live schema changes to a separately authorized task.
