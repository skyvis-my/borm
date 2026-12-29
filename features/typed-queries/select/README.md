# Typed SELECT

See [the catalog read](../../../examples/products/main.blood) for a complete
query using `bf_select` and `borm.sql_driver.select_params`.
The builder keeps the SQL and the ordered bind list separate. Pick
`.Postgres` for numbered dollar placeholders, `.Sqlite` for numbered
question marks or `.Mysql` for anonymous question marks and backtick-quoted
names. MySQL refuses `DISTINCT ON` and `FULL JOIN`; an explicit NULL ordering is rewritten there to a
leading `expr IS [NOT] NULL` sort key, because MySQL 8 has no `NULLS` clause.
See the [MySQL example](../../../examples/mysql/main.blood). Run `make pg-matrix` and `make compound` at the repository root.

For keyset pagination, pass `[created.seek_asc(), id.seek_asc()]` to `seek` with cursor values in the same order. Use `seek_desc()` for descending columns.

## Build a typed query

```blood
let q = bf_select.builder()
let key = q.column<i64>("id")
let query = q.select3(key, q.column<str>("title"), q.column<str>("detail").nulled())
    .from_table("products")
    .r#where(q.compare(key, .Eq, .I64(42)))
let statement = query.render(.Postgres)?
```

Reuse `q` across queries. Each call from `q.select1` through `q.select12`
starts a separate `Select`. The number counts projected expressions.
For example, `q.select2(a, b)` is shorthand for `Select.new(row2(a, b))`.
Use `q.qualified` for a table alias, `q.count_star()` for a count and
`q.all_of` or `q.any_of` to combine predicates. Rendering and execution are
separate steps.

Projection helpers infer tuple shapes for one to twelve expressions.
Declare column types and mark nullable results with `.nulled()`, including
the optional side of an outer join. The driver decodes a separately
declared row type. The compiler does not check that declaration against
a database catalog. Dynamic projections and stars also require caller
supplied types.

Use `query.render_typed(.Postgres)?` to keep the projected row type with
the SQL and binds. Each `Column` reports its position, the name the value
answers under — the alias, or the bare column of a plain identifier — and
whether it can come back `NULL`. Compare the resulting statement with a
decoder's projection using `statement.matches(shape)`, or
`statement.assert_matches(shape)?` to be told which `Mismatch` refused it:
width, a wildcard, nullability, or a name. The compiler rejects a different
row type, including a missing `.nulled()`. A wildcard added with `Select.star`
cannot establish a fixed width, so both checks refuse that query.

Name and order are the facts no row type carries: two `str` columns written in
the other order compile, type-check, and read back swapped — the mistake
`seek_named` exists to avoid in a cursor. `matches` refuses it. A position whose
name only the database can supply, such as a bare `COUNT(*)`, claims no name, so
nothing can contradict it.

Use [`borm.sql_driver.decoder_plan`](../../../shared/sql-adapter/decoder.blood)
to carry a typed statement and expected shape into a codec plan. Supply one
database kind per slot. To do this manually, map each
rendered `Column` onto a `bf_codecs` `Spec` — `name` to `label`, `.Nullable` to
`nullable`, and the type the caller decodes to `kind` — and let `Plan.agrees`
compare it against the columns the driver described. See
[shared codecs](../../../shared/codecs/README.md) for the decoder half; the two
packages stay independent because a `Kind` names a PostgreSQL type this builder
renders for three engines.
Pass `statement.stmt` to an adapter that takes a plain statement.

Use a stable, unique ordering for keyset pagination, with a primary key
as the last tie breaker. Pass the entire ordering to `seek`. Omit separate
ordering and offset clauses. The first page uses an empty cursor.

`seek` reads a cursor by position, so two values of the same type written in
the wrong order pass every check. `seek_named` reads it by name instead:
name each key with `SeekKey.named` and build a `SeekCursor` with one `set`
per name. Values are taken in key order, so the order they were set in
cannot reach the SQL, and an unlabelled key, a repeated label, or a missing
or unused value fails rather than seeking from the wrong column. The page
renders exactly as `seek` does for the equivalent positional cursor.

A `NULL` cursor value is refused unless that key names where `NULL` sorts,
with `SeekKey.asc(c).nulls(.First)` or `.nulls(.Last)`. Such a key carries
the clause into the `ORDER BY` of every page and compares branch by branch
with `IS NULL` tests, because a row-value comparison swallows a `NULL`
component. PostgreSQL defaults to `ASC NULLS LAST` and SQLite to
`ASC NULLS FIRST`, so naming the position is also what makes the engines walk
the same order; MySQL 8 has no `NULLS` clause and renders the placement as a
leading `expr IS [NOT] NULL` key that repeats the expression (and so its
binds) for the real direction. A `NULL` cursor under `.Last` matches nothing
and ends the walk; under `.First` it resumes at every non-null row. Keys
that name no position keep the engine default and must not hold `NULL`.

Use trusted SQL templates only with raw fragments. `Fragment.from_sql`
treats every question mark as a bind marker, including those in strings
and comments. Escape a literal question mark as `??`. Bind application
values separately. The signed SQL adapter rejects unsigned integers above
the signed 64-bit maximum.

### Filtering, ordering and grouped reads

Declare `Field` entries with the public name, column, type, accepted operators and whether sorting is allowed. Build an `Allowlist` once. Use `filtered_by` to add conditions to an existing scope and `ordered_by` to resolve sort keys. PostgreSQL contains searches bind the escaped pattern using `ILIKE`. See [filter examples](filter-and-sort/filtersort_tests.blood).

Use `Grouped.new` with grouping projections, or `Grouped.grand` for one total. Append aggregates such as `count_all`, `sum_of` or `sum_zero`. Choose `sum_zero` only when zero is the intended result for an empty input. The caller declares the output row type and must keep it consistent with the projections.
