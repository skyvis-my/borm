# Tenant-bound application interface

Tenant isolation is opt-in. Ordinary applications can use `sql.Db` directly.
For shared tables, let trusted request wiring choose the authenticated
identity, tenant column and allowed tables. Give repository functions only
[`borm.TenantDb`](request.blood). Blood will reject a direct `notices.find(id)`,
`notices.patch(...)` or raw `sql.Db` call in those functions.

## Wire once per request

```blood
pub fn lookup_for_request(authenticated_id: str, id: i64) -> Option<Notice>
    needs { sql.Db } fails { borm.Error } {
    let app = borm.App.of("tenant_id", .Text(authenticated_id.clone()))?
    provide { borm.TenantDb.For(app, ["notices"]) } {
        find_visible_notice(id)?
    }
}
```

Obtain `authenticated_id` from verified request context. Keep the provider
and table list in trusted code. An empty list grants no tables. Configure
`.deleting("deleted_at")?` when all listed tables use that marker.

| Handler call | Result |
| --- | --- |
| `borm.tenant_all(read)?` | Matching rows in this tenant |
| `borm.tenant_one(read)?` | Exactly one row |
| `borm.tenant_optional(read)?` | Zero or one row |
| `borm.tenant_insert<Notice>(move insert)?` | One inserted row with the tenant supplied by the provider |
| `borm.tenant_update<Notice>(move update)?` | One updated row |
| `borm.tenant_delete<Notice>(move delete)?` | One physically deleted row |

Use a single plain `bf_mutations.Insert` without the tenant column. The
provider refuses caller-supplied identities, conflict clauses, replacement
and bulk rows. Updates cannot assign the tenant. The provider accepts only
structured operations and checks the target before execution.

Use `borm.tenant_upsert<T>` for a single DO UPDATE with an explicit conflict
target including the tenant. The provider supplies the stored-row guard and
rejects caller checks. Use `borm.TenantDb.count(table)` for live rows and
`borm.tenant_load` for a relation plan. Every level must use an allowed,
unqualified table. See [request wiring](../context/README.md).

**Schema contract.** List only tables with the configured non-null tenant
column, using the same type and equality semantics as your identity system.
Use tenant-aware unique constraints and foreign keys, including cascades.
Check triggers, views and database permissions separately. Borm cannot
isolate code granted another database connection or fix an incorrect
identity, schema or provider. Use database-level isolation for those paths.

See the [two-tenant integration tests](../../../../examples/products/notices/app_tests.blood)
and [compile-time checks](../../../../tests/scripts/negative.sh). The lower-level
`App` methods remain available to trusted code with `sql.Db`.

## Construction

| Call | Result |
| --- | --- |
| `App.of("tenant_id", Value.text("t7"))` | the boundary and the identity, both validated |
| `App.from(tenant)` | the same from a `Tenant` that already carries an identity |
| `.deleting("deleted_at")` | a new `App` that shows live rows where `deleted_at IS NULL` |
| `.with_deletion(marker)` | the same, from a `Deletion` the caller built |

`App` holds its `Tenant` in a private field, so outside `namespace borm` there is
no literal, no update and no destructure: the two constructors are the only ways
in, and both refuse an empty boundary — `Error.UnboundTenant` for a
declared-but-unbound `Tenant.on`, `Error.EmptyIdentity` for empty text or bytes.
An unauthenticated request therefore fails at `App.of` rather than producing
`tenant_id = ''`, which is a statement that reads a real tenant.

There is no way to change the tenant afterwards, and no path from here to
`Tenant.scope_within`, the widening used by a principal that spans tenants.
`App.allows`, `App.identity` and `App.contains_tenant_condition` report the boundary without
handing out the `Tenant`. The condition check only detects a matching fragment.
An `OR` branch may still admit other rows. Use the execution and rendering
methods on `App` to enforce the boundary.

## Read through the application's provider

Pass a `borm.Read<T>` from a native or generated table to the tenant helpers. The same shape checks used for rendering run
before execution. The methods preserve caller filters, apply the tenant
guard and hide tombstones when the `App` declares a deletion column.

```blood
pub fn find_visible_notice(id: i64) -> Option<Notice>
    needs { borm.TenantDb } fails { borm.Error } {
    borm.tenant_optional(notices.select().filter(notices.id.eq(id)))?
}
```

Use the rendering methods below in trusted code to inspect SQL and binds
or choose a different `Rows` visibility.

## Write through the same boundary

Use a database-enforced unique key within the tenant. Both methods require a
caller filter before adding the tenant and live-row conditions. They reject
`confirm_all_rows()`. A broad filter can still change multiple rows before
the driver checks the result count.

```blood
pub fn publish(id: i64) -> Notice
    needs { borm.TenantDb } fails { borm.Error } {
    let update = bf_mutations.Update { table: .{ name: "notices" } }
        .set("published", .Bool(true)).where_eq("id", .Int(id))
    borm.tenant_update<Notice>(move update)?
}
```

Use `borm.tenant_delete<Notice>(move statement)?` with a filtered
`bf_mutations.Delete` for a **hard delete**. With a deletion marker the provider refuses hard deletion. Use the generated `hide` method for soft deletion.
The single-row helpers use PostgreSQL or SQLite `RETURNING`. When omitted,
the returning columns come from the result model.

## Rendering

| Path | Entry point |
| --- | --- |
| Read | `App.render_select`, `render_select_rows`, `render_typed_select_rows` |
| Update | `App.render_update`, `render_update_rows` |
| Delete | `App.render_delete`, `render_delete_rows` |
| Soft delete | `App.mark` to hide, `App.restore` to undo |
| Eager graph | `App.render_plan` (one joined statement), `App.render_plan_levels` (one per level) |

`Rows` picks visibility at the call site — `Live` (the default on every un-suffixed
path), `WithDeleted` for an audit list, `OnlyDeleted` for a trash view or a purge.
The tenant guard is present in all three; only the hidden-rows default moves.

The rendering methods return SQL text and a bind list. Every path constructs
the guard from the request's tenant, and a read re-checks the assembled `WHERE`
before rendering or executing it.

Bind order follows the scope rules: the caller's own filters first, then the
guard and the hidden-rows test. `mark` binds the deletion stamp ahead of both.

## Refused shapes

A shape whose SQL the guard cannot reach is refused before any text is produced,
with `Error.Unscopeable { clause, why }`:

| `clause` | Why the guard does not reach |
| --- | --- |
| `set operation` | [`../../select/statements/render.blood`](../../select/statements/render.blood) walks one core, then each operand as its own query, so an outer `WHERE` covers only the first arm |
| `WITH` | each CTE body renders as its own query |
| `subquery source`, `literal source` | no column path here to bind |
| `comma join`, `join` | the guard restricts the source it names, not the others; a joined relation read is `render_plan` |
| `nested expression` | a scalar or `EXISTS` subquery in a projection, filter, grouping, ordering or `HAVING` reads rows the guard never sees |
| `raw expression` | use identifiers and binds with supported structural operators and balanced parentheses |
| `SET` | a tenant assignment could move a row, and a raw assignment could query another table |
| `deletion marker` | marking or restoring a row must leave its tenant unchanged |
| `raw predicate` | a `bf_mutations.Predicate.Raw` filter is text, so the tenant it addresses cannot be read back |
| `qualified tenant column` | a write targets one table, so the guard column has to be bare |
| a column name | a table that declares its columns and does not declare the guard's |

`Error.WholeTableWrite` refuses `all_rows`, and `Error.TenantReassigned` refuses a
filter that already constrains the tenant column to a different identity —
structurally, through the `[Ident, Sql(op), Param]` run the builders emit, so
`compare`, `in_values` and hand-built fragments are all read the same way. ANDed
with the guard such a statement matches no row and reports success; refusing names
the tenant the request is bound to. Constraining it to *this* identity is allowed.

## Limits

- `App` uses the caller's database provider for live-row reads, updates and deletes. Use the
  rendering methods with a caller-supplied executor for other statements.
- Enforcement is at this layer's execution and rendering. A caller who renders through
  `bf_select`/`bf_mutations`/`bf_relations` directly keeps that reach — asserted
  by "the unscoped APIs keep their global reach", which is also why the
  `Scope`/`Policy`/`Tenant` surface stays unchanged for global use.
- A refusal is about statement shape, not about tables. An `App` bound to
  `tenant_id` cannot know that some table lacks that column unless the caller
  declared the table's columns in the write's `Table` — with none declared, the
  write builder decides.
- Relation levels are still conjunctions of single-column tests: a plan carrying
  an `Any`, `Not` or `NotIn` guard fails as `Error.Unexpressible` in
  `Scope.to_filters`.
