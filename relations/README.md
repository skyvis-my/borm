# Eager relations

Run `make eager` for a [native PostgreSQL example](../examples/catalog/relations.blood)
and a [SQLite query check](../examples/catalog/ranked.blood). The example
selects authors, the two newest posts for each author and the author of
each post. The three stages share the caller's SQL service.

1. Register the tables and one or many edges with `Schema`. Each
   `FieldPair` maps a parent column to a child column.
2. Start with `Plan.new`. Add parent paths before nested paths using
   `eager`. Use `Eager.only` for a narrower projection. The planner
   retains the join keys on both sides.
3. Call `bloodflow.sql_driver.load(plan)?` inside a provided `sql.Db`.
   Use the existing transaction layer when reads need a consistent snapshot.
4. Check `run.stats.by_stage` and `run.audit`. Use `level` to borrow
   children, or `one` and `many` to get owned results. Accessing an
   unloaded edge returns an error without issuing a query.

The loader skips stages with no matching keys and deduplicates non-null
keys. A capped stage uses a single LIMIT for one parent key and a window
partitioned by the foreign key for multiple keys. Choose an order ending
in a unique tie breaker. Index the foreign key and ordering columns.

## Limits

The dynamic SQL adapter accepts null, integer, real, boolean and text
values. It rejects binary and extended values. Relation declarations
use unqualified table names and explicit column lists. Model many-to-many
relations through two edges. Bound parent page sizes to keep each
stage within the database bind and expression limits. The adapter
currently assembles complete result sets in memory.
