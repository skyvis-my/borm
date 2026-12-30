---
name: borm
description: Integrate released Borm packages into a Blood application, choose typed reads or generated table handles, preserve request scope, or verify a Bloodline PostgreSQL starter.
---

# Integrate Borm

Inspect the consuming application's manifest, workspace, lockfile, database
provider and query conventions. Keep existing compatible pins and use the
application's `sql.Db` provider. These examples use Blood 0.0.26 and Borm v0.3.0.
Use the same Borm revision for the runtime, additional Borm packages and codegen.

The development workspace uses Blood 0.0.27. Keep the released example below
on its matching compiler. For a 0.0.27 consumer, select a compatible Borm
revision and qualify root grants with the source of the granted package.
For PostgreSQL, provide `tls.Tls` and `crypto.Crypto` at the application root.

## Standalone Blood application

Merge the following entries into the consuming package. Preserve its name,
dependencies and grants. In a workspace, keep the capability grants at the
workspace level and qualify the path through the consuming member as needed.

```blood
Package {
    name: "consumer"
    grants: [Grant { via: ["borm", "borm.sql_driver"], caps: [.Clock] }]
    deps: [
        Dep { name: "borm", source: .Git { url: "https://github.com/skyvis-my/borm.git", tag: "v0.3.0", path: "features/typed-queries/borm" }, caps: [.Clock] }
        Dep { name: "sql", source: .Blood, caps: [.Clock] }
    ]
}
```

Run `blood pkg lock` after manifest changes. Review the lock diff for unrelated
updates, then run `blood pkg fetch --frozen`, `blood check` and `blood test`
serially. Keep the lockfile with the manifest.

## Choose a query path

- For a simple read, derive `@derive(sql.Row)` on the result struct and call
  `borm.table<Product>("products").primary_key("id").find(id)?` in a function
  with `needs { sql.Db } fails { borm.Error }`. `find` expects exactly one row.
  For zero or one, filter by the key and use `optional()`.
- For named columns, put public row models in a dedicated `models.blood` file.
  From the consuming project, run `/path/to/borm/bin/borm codegen models.blood --read-only`
  using the pinned Borm checkout and Python 3. Commit the model and adjacent
  `models_borm.blood`. Regenerate from the model and repeat the same command
  with `--check` in CI. Keep table and key overrides identical in both commands.
  See the [typed notices example](https://github.com/skyvis-my/borm/blob/v0.3.0/examples/products/notices/table.blood).
- Use typed predicates such as `notices.id.eq(id)` to bind request values.
  Choose table and column identifiers in code. For paginated reads, set a
  stable order and an explicit limit.

## Preserve authorization and write scope

- Keep the request's tenant and authorization filters on every lookup. Call
  `find_by(column, id)` on the already filtered read. For tenant-scoped
  statements, reuse the application's scoped path or use `borm.App` with the
  tenant identity from authenticated request context. Render reads, mutations
  and relation plans through that path. See the [tenant-bound API](https://github.com/skyvis-my/borm/blob/v0.3.0/features/typed-queries/borm/app/README.md).
- Enable generated writes only when needed on PostgreSQL or SQLite, where they
  use `RETURNING`. Generated `patch` and `delete` use only the selected key.
  Confirm a database uniqueness constraint and use an explicitly scoped
  mutation when tenant authorization or a composite key must be checked.
  For insert defaults, omit nullable fields. In patches, omission preserves
  the field. `borm.set(value)` stores a nullable value and `borm.clear()` writes SQL NULL.
- Keep schema changes in the application's migration workflow. Review the SQL
  and target database before applying migrations. Use disposable databases and
  synthetic data for verification. Apply changes to a shared or live database
  only with authorization for that target.

## Check the installed API before using newer helpers

These helpers require v0.3.0. Check the pinned source and regenerate
handles with that same revision before using them.

- For shared tables, bind `borm.TenantDb.For(app, ["notices"])` in trusted
  wiring with an authenticated `App` and the project's table list. Give
  handlers only `needs { borm.TenantDb }`. Keep unrestricted `sql.Db` out
  of their dependencies, even when a helper asks for it.
- Use `borm.tenant_optional(read)?`, `borm.tenant_one(read)?` or
  `borm.tenant_all(read)?`. Let `borm.tenant_insert<Row>` supply the tenant.
  Use a unique filter with `borm.tenant_update<Row>` or `borm.tenant_delete<Row>`.
  Check tenant-aware foreign keys and cascades in the actual schema.
- For global data, use `table.find_optional(id)?` or
  `read.find_by_optional(table.id, id)?` when absence is expected. Propagate
  other errors, including duplicate matches.

## Bloodline

For a new PostgreSQL project, use the framework's `./bloodline-cli new inventory --with borm --db postgres`
from a checkout with the Borm starter. Choose a fresh destination. Inside it,
run `blood pkg fetch --frozen`, `blood check` and `blood test hp`.
Check existing starter pins before adding dependencies. Reuse the existing
`bloodline_borm.Session(pool)` for queries. A direct dependency's `Dep` edge
carrying the required caps is sufficient. Keep the migration CLI revision aligned
with the starter.

## Verify the integration

Run the application's checks serially. Exercise a representative query through
the application's provider on a disposable database with the target engine.
For tenant-scoped changes, include a row belonging to a different tenant and
verify the request cannot read or change it. Report compile-only verification
separately from database results.

For Bloodline v0.3.0 integration follow the [request guide](../../../features/typed-queries/borm/context/README.md).
Keep model policies beside the schema. Never automate `--replace-policy` on a failed regeneration.
