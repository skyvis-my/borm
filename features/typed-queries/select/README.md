# Typed SELECT

See [the catalog read](../../../examples/catalog/main.blood) for a complete
query using `bf_select` and `borm.sql_driver.select_params`.
The builder keeps the SQL and the ordered bind list separate. Pick
`.Postgres` for numbered dollar placeholders, `.Sqlite` for numbered
question marks or `.Mysql` for anonymous question marks and backtick-quoted
names. MySQL refuses `DISTINCT ON` and `FULL JOIN`; an explicit NULL ordering is rewritten there to a
leading `expr IS [NOT] NULL` sort key, because MySQL 8 has no `NULLS` clause.
See the [MySQL example](../../../examples/mysql/main.blood). Run `make pg-matrix` and `make compound` at the repository root.

Projection helpers infer tuple shapes for one to twelve expressions.
Declare column types and mark nullable results with `.nulled()`, including
the optional side of an outer join. The driver decodes a separately
declared row type. The compiler does not check that declaration against
a database catalog. Dynamic projections and stars also require caller
supplied types.

Use a stable, unique ordering for keyset pagination, with a primary key
as the last tie breaker. Pass the entire ordering to `seek`. Omit separate
ordering and offset clauses. The first page uses an empty cursor.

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
