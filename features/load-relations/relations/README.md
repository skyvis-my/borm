# Eager relations

Run `make eager` for a [native PostgreSQL example](../../../examples/products/relations/relations.blood)
and a [SQLite query check](../../../examples/products/relations/ranked.blood). The example
selects authors, the two newest posts for each author and the author of
each post. The three stages share the caller's SQL service.

Use `schema.has_many?` to register both directions of one foreign key. Use `Eager.descending("id").per_parent(2)` to load the two newest posts per author.

For MySQL 8, pass `.Mysql` to `Loader.new` or `Plan.query_at`. Composite keys
use row-value comparisons. Bind each anonymous `?` in the order returned
by `Query.values()`. The native [MySQL adapter](../../../drivers/mysql/native/README.md) exposes
direct execution. The service-based loader requires a separate `sql.Db` provider.

1. Register the tables and one or many edges with `Schema`. Each
   `FieldPair` maps a parent column to a child column.
2. Start with `Plan.new`. Add parent paths before nested paths using
   `eager`. Use `Eager.only` for a narrower projection. The planner
   retains the join keys on both sides.
3. Call `borm.sql_driver.load(plan)?` inside a provided `sql.Db`.
   Use the existing transaction layer when reads need a consistent snapshot.
4. Check `run.stats.by_stage`, `run.audit` and `run.cost`. Use `level` to
   borrow children, or `one` and `many` to get owned results. Accessing an
   unloaded edge returns an error without issuing a query.
5. Read a column with `value`, which gives null for both an SQL NULL and a
   column `Eager.only` left out of the projection. `column` returns an
   option, so the two stay distinct.

The loader skips stages with no matching keys and deduplicates non-null
keys. A capped stage uses a single LIMIT for one parent key and a window
partitioned by the foreign key for multiple keys. Choose an order ending
in a unique tie breaker. Index the foreign key and ordering columns.

## Choosing a strategy

`Plan.strategy` decides how a plan's levels become statements. Both
strategies assemble the same trees, so choosing one changes only what a run
costs. `Plan.with_strategy(.Joined)?` and `eager` refuse a level the joined
statement cannot carry intact, so the choice never silently changes shape.

- `Batched` (default) reads one level per round trip, keyed by the parent
  tuples above it. No row arrives twice.
- `Joined` reads every level in the one statement from `Plan.joined_query`:
  the root, then a `LEFT JOIN` per level in plan order, aliased `bf_0`,
  `bf_1` and so on. `Loader` gives a joined plan one statement slot, and
  `finish` splits the result set back into levels. Child filters stay in each
  `ON` clause so parents with no visible children survive. Root filters
  apply in `WHERE`. Parameters follow SQL order, including a limited root
  subquery. The whole statement must fit the loader's bind budget.

A joined level needs an identity: declare its keys with
`Schema.with_unique_keys`, and give the projection one of them. Repeated
rows collapse to one row per distinct key tuple, in first-appearance order,
and an unmatched level arrives as nulls, which becomes an empty `many` list
or `one` returning none. `Plan.joinable` reports whether a plan fits without
running it. A per-parent row cap (`per_parent_limit`) and an order column the
projection dropped (`order_not_projected`) stay batched-only, so use
`RelationsError.kind_name` to tell `not_joinable` apart from a plan error.

Read the trade with `Plan.cost(rows)` before a run and `run.cost` after it.
`Cost.statements` counts round trips, `Cost.rows_read` result rows, and
`Cost.duplicated` the column values a join sent more than once. A joined
`Audit` expects one trip, so re-running the statement is an offender even
though there is no level to name.

## Limits

The dynamic SQL adapter accepts null, integer, real, boolean and text
values. It rejects binary and extended values. Relation declarations
use unqualified table names and explicit column lists. Model many-to-many
relations through two edges. The loader splits distinct parent keys across
queries after reserving parameters for filters. Each query uses at most
32,766 parameters on SQLite and 65,535 elsewhere. SQLite composite keys
also have a 500-tuple cap to limit expression depth. Use
`Loader.with_bind_limit` for connections with a lower limit.

The adapter combines each stage's results in memory, so keep parent pages
bounded. A joined run holds its one wide result set there as well, and
`Plan.cost` prices an average fan-out rather than measured data. If you
drive the loader directly, concatenate the results of all
queries for a stage and feed them once.
