# Inspect a database

Use Python 3.13 with the standard library for SQLite or psycopg 3 for
PostgreSQL. Pass an open connection. The caller controls its transaction
and lifetime.

```python
import sqlite3
import introspect

with sqlite3.connect(":memory:") as db:
    db.execute("CREATE TABLE notices (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
    snapshot = introspect.pull(db)
    introspect.assert_valid(snapshot)
    print(introspect.render(snapshot))
```

For PostgreSQL, use `introspect.pull(conn, schema="public")` to scope the
read. A nonempty catalog takes six catalog queries, independent of table
count. Use a consistent transaction snapshot if DDL may change during a
pull. The migration history table is excluded. The renderer expects
referenced namespaces and custom types to exist. Treat DDL produced from
catalog expressions as executable SQL and review it before applying.

The result uses ordered column objects and primary-key column names.
The native schema export includes named constraints and logical types.
[The acceptance test](../acceptance/test_catalog.py) compares columns,
defaults, nullability, primary keys, indexes and foreign keys for the
notice fixture after rendering the logical types for each engine.

Run `make introspection` for the offline and disposable database tests,
or `make pg-matrix` for PostgreSQL 17–19 and the generated catalog checks.
The latter needs the Python dependencies described in the root README.
The PostgreSQL tests rebuild tables in dedicated temporary databases and
verify stored or virtual generated columns against the running major.

## Limits

SQLite relies on stored CREATE statements for details missing from
PRAGMA output. A host can provide `fetch=` for D1-style positional rows.
This does not verify a deployed D1 binding. The table snapshots do not
cover views, standalone sequences, custom type definitions, comments,
partition boundaries or every index option. Keep the original migrations
for objects outside this surface.
