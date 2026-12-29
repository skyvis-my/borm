# Inspect a database

The `bf_introspect` Blood package reads SQLite, PostgreSQL and MySQL 8
catalogs and returns the same JSON model for all three. Add it as a
workspace dependency and provide `std.sys.Process` when reading a
database. The native CLI exposes this reader through `borm pull`.

```blood
let model = bf_introspect.pull("sqlite", "/path/to/database.sqlite", "")?
bf_introspect.assert_valid(model)?
let ddl = bf_introspect.render(model)?
```

Use `sqlite3` 3.38 or later with JSON support for SQLite, `psql` for
PostgreSQL and the `mysql` client against a MySQL 8.0 server. A blank
schema selects SQLite's `main` database, every user schema in
PostgreSQL, or the connected `DATABASE()` in MySQL. Pass a schema name to
limit the read and use `pull_excluding` to exclude additional tables by
name. Pull uses one read-only catalog statement, the `information_schema`
tables for MySQL, and excludes the Borm migration history and
backfill progress tables by default. Pass `true` as the last argument to
`pull_excluding` when the catalog should include Borm bookkeeping.

MySQL takes the `mysql` dialect and a URL of `mysql:///db` for a local
server or `mysql://user@host:port/db` for a remote one. The URL names the
account and endpoint only; it carries no password. Credentials, the
socket and the default port come from the `mysql` client defaults.

Hosts with an existing database connection can execute the SQL from
`sqlite_query`, `postgres_query` or `mysql_query(schema, exclude,
include_bookkeeping = false)` and read the JSON from the `model`
column. This allows a SQLite executor to read an attached database or
inspect uncommitted schema in its own transaction. Run the PostgreSQL query
with `search_path` set to `pg_catalog` and standard-conforming strings
enabled so names in catalog expressions remain qualified and literals are
interpreted consistently. For MySQL 8.0.16 or later, enable `NO_BACKSLASH_ESCAPES` and set
`group_concat_max_len` high enough for the whole model. The CLI uses 16 MiB.

The model contains ordered tables, columns, primary-key names, indexes,
foreign keys and checks. It records names, types, nullability, defaults,
generated-column metadata and sequence options when the catalog provides
them. A null field means the catalog could not report the value. An empty
list means the catalog could report the entries and found none.

Use `validate` to obtain JSON issues with `level`, `path` and `message`.
`assert_valid` fails on errors and allows warnings such as an FK target
outside the selected schema. `render` returns a script and
`render_statements` returns the ordered statements. The `dialect` tag selects
the family, and pull, validate and render accept the same spellings: `sqlite`
or `d1`, `postgres` or `postgresql`, or `mysql`. Pull returns the canonical
tag, so a model whose `dialect` came from project configuration as `d1` or
`postgresql` still validates and renders. SQLite replays stored
CREATE statements, while PostgreSQL rebuilds tables from catalog columns
and constraints. Give the renderer trusted schemas and provision referenced
namespaces, extensions, custom types and custom collations before replay.
PostgreSQL columns whose collation differs from the type default carry
`collation` and `collationSchema`. The renderer qualifies user-defined
collations so a different search path cannot change the sort order.

Run `make introspection` for the offline and disposable database tests.
Run `blood test -k bf_introspect --skip-tag postgres` for the offline and
SQLite checks without a PostgreSQL fixture, or `make pg-matrix` for the
PostgreSQL 17–19 matrix.

## Catalog scope

SQLite keeps CHECK expressions, index predicates and generated expressions in
stored SQL. Pull reads the checks a stored table definition declares into
`checkConstraints`, keeping the clause text as the definition writes it, so a
table without stored SQL and a virtual table report a null list. A SQLite or D1
host executor can use the same catalog query
provided it supports the required SQLite functions and pragmas. The tests
use a local SQLite executable. The model covers table structure and
column-associated sequences. Views, standalone sequences, definitions of
custom types, comments, partition boundaries, and some index options
remain in the original migrations.

MySQL treats a schema as a database, so the pull reads one database's
`TABLES`, `COLUMNS`, `STATISTICS`, `KEY_COLUMN_USAGE`,
`REFERENTIAL_CONSTRAINTS` and `CHECK_CONSTRAINTS` rows from
`information_schema`. Names, types, nullability, column defaults,
generated columns, primary keys, indexes and foreign keys come from those
tables. CHECK constraints are reported only on servers that record and
enforce them, so MySQL 8.0.16 and later.
