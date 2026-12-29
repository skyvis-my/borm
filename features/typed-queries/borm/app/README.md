# Tenant-bound application interface

Run `blood test borm` for the checks on this page. `App` is one request's tenant
as a value that cannot be built without it:
[`app.blood`](app.blood) holds the type and its constructors,
[`shapes.blood`](shapes.blood) the refusals, [`render.blood`](render.blood) the
statement paths.
[`../scope/README.md`](../scope/README.md)
describes the layers this sits on: `Scope`, `Tenant` and `Policy` describe a
visibility rule a caller may apply or skip, and an `App` applies it and renders
in the same step. What is guaranteed here is the statement that comes out, not the
caller's intentions.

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
An `OR` branch may still admit other rows. Always render through `App` for enforcement.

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

No method returns a `Select`, `Update`, `Delete` or `Plan`. An `App` hands back
SQL text and a bind list, so a scoped builder cannot be taken to a renderer that
drops the scope. The guard is minted by one private function that every path
calls, and a read re-checks the assembled `WHERE` still holds it.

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

- Nothing here runs a statement, as in `scope/`. The checks are the rendered text
  and the bind list; no `App` holds a connection.
- Enforcement is at this layer's render. A caller who renders through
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
