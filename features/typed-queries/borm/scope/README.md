# Typed scopes

Run `blood test borm` for the checks on this page. A scope is one value that says
which rows a request may see, and it reaches every statement path: a `bf_select`
read, a `bf_mutations` update or delete, and each level of a `bf_relations`
eager plan. The same `Scope` feeds all four, so a read that hides deleted rows of
one tenant and an update that stamps them cannot drift apart.

## Shape

[`model/condition.blood`](model/condition.blood) holds `Cond`: a closed tree of a
comparison, a membership list, a null test, and `All` / `Any` / `Not` over
children. Values come from `model/value.blood`, the bind types the three layers
accept in common. Two absences are deliberate:

- No raw-SQL arm. A fragment the scope cannot parse cannot be re-qualified or
  renumbered when it moves to another layer, so a raw condition stays in the
  layer that owns it.
- No null value. `column = NULL` and `column <> NULL` both match no row, so a
  scope holding one would answer "nothing visible" where a caller meant "no
  restriction". `Cond.is_null` and `Cond.is_not_null` spell the real test.

[`model/scope.blood`](model/scope.blood) wraps conditions in named `Part`s with a
strength, and orders them:

| Strength | May be dropped | May be negated | May be OR-ed |
| --- | --- | --- | --- |
| `Part.guard` | no | no | no |
| `Part.default` | by name | yes | yes |

`Scope.and` concatenates parts, `Scope.or` collapses both sides into one `Any`
default part, and `negated`, `dropped` and `renamed` address a part by its name.

## Tenant and deletion

[`model/tenant.blood`](model/tenant.blood) separates declaring a tenant column
from holding an identity. `Tenant.on("tenant_id")` is a declared, unbound
boundary: `cond`, `part`, `scope` and every statement path refuse it with
`Error.UnboundTenant`. `Tenant.of` and `Tenant.bound` fill it in.
`scope_within` widens a boundary to a set of tenants for an aggregate view and
refuses an empty list; a tenant that already has an identity cannot be widened.

[`deletion/policy.blood`](deletion/policy.blood) pairs a `Tenant` with a
`Deletion` — the tombstone column — and answers with scopes:

| Call | Result |
| --- | --- |
| `Policy.visible` | guard, plus `deleted_at IS NULL` as a default |
| `Policy.including_deleted` | guard only: the hidden-rows default dropped by name |
| `Policy.only_deleted` | guard, plus `deleted_at IS NOT NULL` |
| `Policy.marking` | `UPDATE … SET deleted_at = ?` under `visible` |
| `Policy.restoring` | `UPDATE … SET deleted_at = ?` bound to NULL, under `only_deleted` |
| `Policy.purging` | `DELETE` under `visible` |

Hiding is a default, not a guard: an undo list and an audit view are legitimate
reads. The tenant beside it is a guard, so no relaxation path — including
`dropped` — can widen a request past its tenant.

## Rendering

| Path | Entry point |
| --- | --- |
| Read | `Scope.to_fragment`, `to_select`, `render_select`, `render_typed_select` |
| Write | `Scope.to_predicates`, `to_update`, `to_delete`, `to_update_query`, `to_delete_query` |
| Complete graph | `Scope.to_plan` after planning all levels |
| Relation level | `Scope.to_filters`, `to_eager`, `to_eager_named` |
| After the fact | `Scope.covers` |

Each renderer maps the tree into its own layer's builder — a `bf_select`
fragment, a `bf_mutations.Predicate`, a `bf_relations.Filter` — rather than
spelling SQL here, so placeholder numbering stays with the dialect renderer and
no condition is pre-numbered by hand.

Use `to_plan` immediately before loading a graph that shares tenant and deletion column
names. It checks every existing level. Apply a policy separately to each level with
`to_eager_named` when the column names differ. Adding a new level after applying a
scope leaves that new level unfiltered.

Bind order follows emission order.

- Reads: the caller's own filters first, then the scope's parts in part order.
- Writes: the `SET` values first, then the caller's filters, then the parts.
- Batched relation levels bind parent keys, level filters and scope parts in that order.
- Joined loads bind child conditions in JOIN order followed by the root WHERE.
  A limited root uses a subquery and binds first.

`to_update_query` and `to_delete_query` go through `build_strict`, so a scope
with no parts is `BuildError.NoPredicate` rather than a whole-table statement.
`Scope.covers` re-reads an assembled query and reports whether each guard is
still there, including the bound value, for a caller that hands a `Select` on.

## Limits

- A relation level is a conjunction of single-column tests. `Any`, `Not` and a
  `NotIn` membership are refused with `Error.Unexpressible`, naming the part and
  the column, because skipping a condition would hand back rows the parent read
  excluded. `All` flattens into the list.
- Nothing here runs a statement. The checks are the rendered text and the bind
  list; `examples/products/relations/relations.blood` (`make eager`) is where a
  scoped plan meets a live database.
- `renamed` and `to_eager_named` rewrite column paths syntactically. The planner
  and the write builders are what reject a name the table does not declare.
- A `Scope` holds no row count and no page. Combine it with
  [`../../select/README.md`](../../select/README.md) for those.
