# Typed SELECT

See [the catalog read](../examples/catalog/main.blood) for a complete
query using `bf_select` and `bloodflow.sql_driver.select_params`.
The builder keeps the SQL and the ordered bind list separate. Pick
`.Postgres` for numbered dollar placeholders or `.Sqlite` for numbered
question marks. Run `make pg-matrix` and `make compound` at the repository root.

Projection helpers infer tuple shapes for one to four expressions.
Declare column types and mark nullable results with `.nulled()`, including
the optional side of an outer join. The driver decodes a separately
declared row type. The compiler does not check that declaration against
a database catalog. Dynamic projections and stars also require caller
supplied types.

Use a stable, unique ordering for keyset pagination, with a primary key
as the last tie breaker. Pass the entire ordering to `seek`. Omit separate
ordering and offset clauses. The first page uses an empty cursor.

Use trusted SQL templates only with raw fragments. `Fragment.from_sql`
treats every question mark as a bind marker, including those in strings
and comments. Escape a literal question mark as `??`. Bind application
values separately. The signed SQL adapter rejects unsigned integers above
the signed 64-bit maximum.
