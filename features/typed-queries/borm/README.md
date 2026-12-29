# borm

The `borm` package is the intended entry point for applications. It provides
execution helpers in [`query.blood`](query.blood) and [`lib.blood`](lib.blood),
typed scopes in [`scope/`](scope/README.md) that hold a request's
visibility rules, and `App` in [`app/`](app/README.md) — one request's tenant
with checked reads, updates and deletes. Builders,
schema helpers and driver bridges still live in their own packages.

Each dotted package has its own manifest. The query helpers use
`borm.sql_driver` to convert binds. Scopes use `bf_select`, `bf_mutations`
and `bf_relations` to apply one visibility policy across reads, writes and
relation loads. The application supplies the database layer.

| Package | Source | Declared as | Provides |
| --- | --- | --- | --- |
| `borm` | [`features/typed-queries/borm`](lib.blood) | `Dep { name: "borm", caps: [.Clock] }` | `query_all`, `query_one`, `query_opt`, `fetch`, `Scope`, `Tenant`, `Policy` in [`scope/`](scope/README.md), and `App` in [`app/`](app/README.md) |
| `bf_select` | [`features/typed-queries/select`](../select/README.md) | `Dep { name: "bf_select" }` | `Select`, `Projection`, `compare`, `render` |
| `bf_expressions` | [`features/typed-queries/expressions`](../expressions/README.md) | `Dep { name: "bf_expressions", caps: [.Clock] }` | fragments, predicates, raw SQL, dialect rendering |
| `borm.sql_driver` | [`shared/sql-adapter`](../../../shared/sql-adapter) | `Dep { name: "borm.sql_driver", caps: [.Clock] }` | `select_params`, `params`, `load` |
| `borm.schema` | [`shared/schema-adapter`](../../../shared/schema-adapter) | `Dep { name: "borm.schema" }` | `writable`, `derive_relations` |
| `borm.sqlite` | [`drivers/sqlite/adapter`](../../../drivers/sqlite/adapter) | `Dep { name: "borm.sqlite", caps: [.Clock, .Fs, .Stdio, .Env] }` | numbered-parameter binding |
| `sql` | Blood standard distribution | `Dep { name: "sql", source: .Blood, caps: [.Clock] }` | `sql.Val`, `sql.Db`, decoding |

`.Clock` on `borm.sql_driver` and `bf_expressions` is the ceiling `sql` declares
for itself. Applications using the typed query helpers declare `borm` with
`.Clock` and add the database layer they install at setup.

## Read a Blood model

Use `@derive(sql.Row)` on the [result struct](../../../examples/products/model/product.blood).
The table reads the names from `T.columns()` and selects those columns in order.
The decoder handles nullable fields. If you already have a [schema table](../../../examples/products/ddl.blood),
pass it directly. The result type selects the decoder.

```blood
let product: Product = borm.find(products, 42i64)?
```

Borm reads the table name and single primary key locally, then runs one SELECT.
A missing, composite or unknown key returns `InvalidPrimaryKey` before execution.
The key must appear in the row model. Supply a value matching the database
column type. The schema is a runtime value, so Blood cannot check that match.
Use a scoped read for tenant filters.

Without a schema declaration, create a typed handle once and reuse it.

```blood
let products = borm.table<Product>("products").primary_key("id")
let product = products.find(42)?
let title = borm.column<str>("title")
let latest = products.select().filter(title.eq("Welcome"))
    .order_by(products.key.desc()).limit(20).all()?
```

Use these calls in a function with `needs { sql.Db } fails { borm.Error }`.
`primary_key` declares an `i64` key. For a text key use
`.typed_key(borm.column<str>("slug"))`. The key must appear in the model.
`find` checks its name before execution and requires exactly one row.
For zero or one row use `products.find_optional(id)?`. With a schema table,
use `let product: Option<Product> = borm.find_optional(products, id)?`.
For a composite key, chain filters for every component.

Blood checks values against the declared handle type. The caller supplies the
column name and type because `sql.Row` exposes names and decoding only.
Borm does not inspect the database to verify types or uniqueness. A key lookup
does not apply tenant filters automatically. Use [scopes](scope/README.md) for
request-specific visibility rules.

## Filter an integer range

With the [generated products handle](../../../examples/products/model/product_borm.blood),
`between` accepts either endpoint order and includes both ends.

```blood
let rows = products.select()
    .filter(products.title.eq(title))
    .filter(products.id.between(first, last))
    .all()?
```

Borm binds the title once and the lower and upper bounds once each.
Regenerate this read-only handle with
`bin/borm codegen --read-only examples/products/model/product.blood`.

## Use named columns

To declare the fields once, run [borm codegen](../../../apps/cli/README.md#generate-typed-table-handles)
on the [notice model](../../../examples/products/notices/table.blood).
The [generated handles](../../../examples/products/notices/table_borm.blood)
include read and write methods. The handwritten alternative below covers reads. Choose one
approach per table to avoid duplicate constants.

```blood
pub struct Notices {
    pub id: borm.Column<i64> = borm.primary_key(borm.int("id"))
    pub title: borm.Column<str> = borm.text("title")
    pub detail: borm.Column<Option<str>> = borm.optional(borm.text("detail"))
    pub published: borm.Column<bool> = borm.boolean("published")
}

pub const notices: Notices = Notices {}

pub fn Notices.select(_t: Notices) -> borm.Read<Notice> { borm.select_from("notices") }

pub fn Notices.find(t: Notices, id: i64) -> Notice needs { sql.Db } fails { borm.Error } {
    t.select().find_by(t.id, id)?
}
```

```blood
let notice = notices.find(42)?
let latest = notices.select()
    .filter(notices.published.eq(true))
    .order_by(notices.id.desc())
    .limit(20)
    .all()?
```

Blood 0.0.26 requires function calls for these field defaults. In a function
body you can also write `borm.int("id").primary_key()` and
`borm.text("detail").optional()`.

Use `int` for i64, `text` for str and `boolean` for bool. Generic
`borm.column("name")` still infers its type from the field. Use `optional()`
for a nullable handle and filter with `is_null()` or `is_not_null()`.
A nullable handle drops the key marker. Column `primary_key()` records
metadata available through `is_primary_key()`. It creates no database
constraint. The lookup still names its key explicitly.

For offset pagination, apply a stable order before the limit and offset.

```blood
let page = notices.select()
    .filter(notices.published.eq(true))
    .order_by(notices.id.desc())
    .limit(20)
    .offset(20)
    .all()?
```

To keep existing filters, call `find_by` on the filtered read.

```blood
let published = notices.select().filter(notices.published.eq(true))
let notice = published.find_by(notices.id, 42)?
```

`find_by` checks the column against the model before querying and requires
exactly one match. Use `published.find_by_optional(notices.id, 42)?` to return
`.None` when the row is absent or hidden. Multiple matches still fail. Blood checks the argument against the handle type. For
example, `notices.published.eq("true")` fails to compile. Keep handle types
aligned with the model when changing the schema.

Run `blood run product_example.board.main` for the [SQLite example](../../../examples/products/notices/main.blood).

## Enforce a request boundary

For shared tables, [wire TenantDb once per request](app/README.md#wire-once-per-request)
using the authenticated identity and a list of tenant tables. Declare only
`needs { borm.TenantDb }` on handlers. Blood then rejects unrestricted
lookups and writes. Use `borm.tenant_optional(notices.select().filter(notices.id.eq(id)))?`
or build a key read with `borm.lookup<Notice, i64>(schema, id)?`.
Use `borm.tenant_insert`, `borm.tenant_update` and `borm.tenant_delete` for writes.
Keep ordinary `sql.Db` handlers for applications without tenant isolation or
trusted global operations.

## Write a generated row

Run [borm codegen](../../../apps/cli/README.md#insert-patch-and-delete) on the same row model used for reads.
In a function with `needs { sql.Db } fails { borm.Error }`, use its insert and patch types.

```blood
let saved = notices.insert(.{
    id: 42, title: "O'Brien", published: true
})?
let edited = notices.patch(saved.id, .{ detail: borm.set("First edition") })?
let deleted = notices.delete(edited.id)?
```

Blood infers the input struct from the method parameter. The dot in `.{ ... }` is required.
Each call issues one statement with bound values and requires one returned row.
Patch and delete require a database-enforced unique key. Use [scopes](scope/README.md) for
additional authorization filters. A key alone does not enforce tenant isolation.
When you omit `returning`, `borm.insert_one`, `borm.update_one` and
`borm.delete_one` select the result model’s columns automatically.
The lower-level `borm.update_one` and `borm.delete_one` require a filter or
explicit `confirm_all_rows()`. Use a unique predicate. The returned row count
is checked after execution and cannot prevent a broad write.

Supply all non-null fields on insert. Omit a nullable field to use its database default. A patch preserves every omitted field.
For a nullable field, use `detail: borm.set("First edition")` to store a value
or `detail: borm.clear()` to write SQL NULL. Both helpers construct the
nested options expected by the generated input. Existing `.Some(.None)`
and `.Some(.Some(value))` expressions remain valid.
The compiler checks the generated input type. Regenerate when the schema changes.
See the [SQLite and PostgreSQL tests](../../../examples/products/notices/table_tests.blood).

## Read a generated table

Enable [generated reads](../../generate-queries/codegen/tool/README.md#typed-table-reads)
and use the table constant in a function with `needs { sql.Db } fails { borm.Error }`.

```blood
let notices = borm_codegen.gen.board.notices
let notice = notices.find(42)?
let latest = notices.select()
    .filter(notices.published.eq(true))
    .order_by(notices.id.desc())
    .limit(20)
    .all()?
```

Choose the result method by how many rows you expect.
`all()` returns every match,
`one()` requires exactly one, and `optional()` returns `.None` for no match
but still rejects multiple matches. Use `first()` for at most one row and
`order_by` to choose which row. An explicit limit of zero stays zero.
`find` requires exactly one row. Use `find_optional` when absence is valid.
Repeated filters combine with AND. Use `notices.id.in_values([1, 2])` for
a list of bound values. An empty list matches no rows.

To inspect SQL and ordered binds before execution, call
`read.render(.Postgres)?` (or the dialect you want to inspect). The
[running example](../../../examples/generated/reads.blood) uses the same reads
with PostgreSQL and SQLite.

## Execute a typed query

Build a `bf_select.Select<Row>` in application code and pass it to
`borm.query_all`, `borm.query_one` or `borm.query_opt`. Each helper gets the
dialect from the active `sql.Db`, renders the query, converts bound values and
decodes into the requested `sql.Row` type. The type parameters are the decoded
record and the builder's projection shape.

The [product lookup](../../../examples/products/main.blood) runs under
`sql.pg.Pooled` in the PostgreSQL example and under `bf_sqlite_layer.Memory`
in the [SQLite test](../../../examples/products/sqlite_tests.blood). Both call
`product_example.find_product(42)`. MySQL rendering uses the same dispatch when a
MySQL `sql.Db` layer is supplied.

Native applications can install `bf_d1kit.QueryDb` over
`bf_d1kit.Database.Remote` to run the same product lookup through D1 REST.
Use `blood run product_example.d1.main` with `D1_ACCOUNT_ID`,
`D1_DATABASE_ID`, and `D1_API_TOKEN` set and a D1 database that already
contains product 42 under the [Products schema](../../../examples/products/ddl.blood).
The adapter accepts one SELECT at a time. The
[Worker binding](../../../drivers/d1/README.md) uses JavaScript for async execution.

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
and no single one of those packages owns it. Putting it in `borm` makes the
facade depend on the builders it scopes over. Callers name the
package a type comes from (`bf_select.Dialect`, `bf_mutations.Update`,
`bf_relations.Eager`) and hand it to a `Scope`. `App` is the same value with the
render step attached, and owns no type of the builders' either: it returns
statements, never a `Select` or `Update` a caller could take somewhere else.

Adding any other re-export needs a decision on versioning the facade against the
packages it forwards. `Scope` avoids that by owning its own condition tree and
mapping into each layer at the call site.
