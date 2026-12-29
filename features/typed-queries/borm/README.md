# borm

The `borm` package is the intended entry point for applications. It carries three
things: [`lib.blood`](lib.blood) exports `fetch`,
[`scope/`](scope/README.md) exports the typed scopes that hold a request's
visibility rules, and [`app/`](app/README.md) exports `App` — one request's tenant
as a value that cannot be built without it and renders only scoped. Builders,
schema helpers and driver bridges still live in their own packages.

Do not read `borm.sql_driver`, `borm.schema` or `borm.sqlite` as members of this
package. Each dotted name is a separate dependency with its own manifest, and
declaring `borm` does not bring in any of them. The scopes are the exception in
one direction only: `borm` depends on `bf_select`, `bf_mutations` and
`bf_relations` because a scope has to reach all three, so importing `borm` pulls
those builder packages in and still pulls in no adapter. `app/` sits on the same
three and re-exports none of them.

| Package | Source | Declared as | Provides |
| --- | --- | --- | --- |
| `borm` | [`features/typed-queries/borm`](lib.blood) | `Dep { name: "borm" }` | `fetch`, `Scope`, `Tenant`, `Policy` in [`scope/`](scope/README.md), and `App` in [`app/`](app/README.md) |
| `bf_select` | [`features/typed-queries/select`](../select/README.md) | `Dep { name: "bf_select" }` | `Select`, `Projection`, `compare`, `render` |
| `bf_expressions` | [`features/typed-queries/expressions`](../expressions/README.md) | `Dep { name: "bf_expressions", caps: [.Clock] }` | fragments, predicates, raw SQL, dialect rendering |
| `borm.sql_driver` | [`shared/sql-adapter`](../../../shared/sql-adapter) | `Dep { name: "borm.sql_driver", caps: [.Clock] }` | `select_params`, `params`, `load` |
| `borm.schema` | [`shared/schema-adapter`](../../../shared/schema-adapter) | `Dep { name: "borm.schema" }` | `writable`, `derive_relations` |
| `borm.sqlite` | [`drivers/sqlite/adapter`](../../../drivers/sqlite/adapter) | `Dep { name: "borm.sqlite", caps: [.Clock, .Fs, .Stdio, .Env] }` | numbered-parameter binding |
| `sql` | Blood standard distribution | `Dep { name: "sql", source: .Blood, caps: [.Clock] }` | `sql.Val`, `sql.Db`, decoding |

`.Clock` on `borm.sql_driver` and `bf_expressions` is the ceiling `sql` declares
for itself; the builders are pure. A read needs `borm`, `borm.sql_driver` and
`sql` — no driver package, because the driver bridge hands `sql.Val` values to
the host `sql.Db` in scope. `borm` brings `bf_select` with it now, and
`bf_mutations` and `bf_relations` with the scopes. Writes still add
`borm.schema`, and any driver you open yourself.

## `fetch`

```blood
pub fn fetch<C, P, R>(mut conn: C, sql: str, params: P,
    execute: (mut C, str, P) -> R) -> R
```

`fetch` forwards a statement to a caller-supplied executor and returns exactly
what the executor returns. It specializes on the connection, the parameter
shape and the result, so a `fails`-listed executor keeps its error type and the
mutated connection state is visible to the caller afterwards. It adds no caps,
no allocation and no dependency of its own.

It does not open a connection, build SQL, convert binds or decode rows.
[`features/load-relations/relations/README.md`](../../load-relations/relations/README.md)
and the [SELECT guide](../select/README.md) cover those.

## Minimal example

[`examples/facade`](../../../examples/facade/main.blood) declares the four read-path
dependencies above and nothing else, builds a typed three-column SELECT, converts
the binds and dispatches through `fetch` against a stub executor, so it runs
without a database.

```sh
blood build facade_example.main -o build/facade-example
./build/facade-example
```

Expect `{"text":"SELECT \"id\", \"title\", \"detail\" FROM \"notices\" WHERE \"id\" = ?1","binds":1}`.
`main` asserts the PostgreSQL and SQLite text and the bind count on every run;
the test asserts the MySQL rendering. `blood check facade_example`,
`blood lint facade_example` and `blood test facade_example` cover the package on
its own, and workspace `blood check` reaches it through
[`workspace.blood`](../../../workspace.blood).

### A workspace build does not prove the list

Removing `borm.sql_driver` from `deps` here still built and ran: the compiled
workspace already had the bridge, so the name resolved anyway. Two refusals did
appear, and they are the only dependable checks on this list:

- `Dep { name: "borm.sql_driver" }` without `caps: [.Clock]` fails at manifest
  load, on a clean build database, before any source is read.
- Declaring `borm` alone reports `no method '.nulled' on
  'bf_select.Projection<str>'` and names `bf_select` as missing from `deps`.
  Extension methods need the declaration; plain calls may not.

Prove the rest from a project outside this workspace, which is what a consumer
actually has.

## Expanding the facade

Re-exporting `Select`, `Update` or `Loader` under `borm` stays rejected: it fixes
discovery by hiding which package a caller depends on, and the table above is
where that list belongs.

What `borm` did take on is [`scope/`](scope/README.md) and
[`app/`](app/README.md), and the reason is the
exception to that rule. A visibility policy is not a builder — it is one value
that has to reach the read, the write and every eager level of a relation load,
and no single one of those packages owns it. Putting it in `borm` is why the
package now declares three dependencies instead of none: `borm` depends on the
builders it scopes over, and still re-exports none of them. Callers name the
package a type comes from (`bf_select.Dialect`, `bf_mutations.Update`,
`bf_relations.Eager`) and hand it to a `Scope`. `App` is the same value with the
render step attached, and owns no type of the builders' either: it returns
statements, never a `Select` or `Update` a caller could take somewhere else.

Adding any other re-export needs a decision on versioning the facade against the
packages it forwards. `Scope` avoids that by owning its own condition tree and
mapping into each layer at the call site.
