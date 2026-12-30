# Borm schema

Define tables, columns, defaults, keys, indexes, constraints, views, sequences and enums in Blood 0.0.27. Run `make ddl` from the repository root to build the [products example](../../../examples/products/ddl.blood). It writes PostgreSQL and SQLite creation scripts and a JSON snapshot to `build/`. The library requires no host capabilities.

Use `db.ddl(.Mysql)?` for MySQL 8 creation scripts. Use an integer primary
key for auto-incrementing columns. Named enum types, arrays, sequences,
partial indexes and schema-qualified objects are unsupported. The renderer
assumes the default MySQL backslash escaping mode. Run `make mysql-native`
to exercise generated DDL on a disposable server.

## Declare a table

```blood
let s = bf_schema.builder()
let products = s.table("products", [
    s.int("id").primary_key(),
    s.text("title"),
    s.text("detail").optional(),
    s.int("priority").default(0),
    s.timestamp_tz("created_at", 6).default_now()
]).index("products_title", ["title"])
```

Reuse the same builder for multiple tables. Columns are required unless marked `.optional()`. Use `.default(value)` for an
integer literal and `.default_now()` for the database’s current timestamp.
Mark multiple columns with `.primary_key()` to form a composite key in
declaration order. Index columns follow the order in the supplied list.

For other types or defaults, wrap a configured column with
`s.column(c)` in the same list. The result of `s.table` is an
ordinary `Table`, so you can still add constraints and validate the schema
with `Db.validate`. See [declaration.blood](model/declaration.blood).

## Model

| File | Holds |
| --- | --- |
| [table.blood](model/table.blood) | `Table` — columns, keys, indexes, constraints, comment, `unlogged` |
| [column.blood](types/column.blood) | `Column`, `AutoIncrement`, `Generated` |
| [types.blood](types/types.blood) | `ScalarType`, `ColumnType` — the closed type vocabulary |
| [defaults.blood](types/defaults.blood) | `DefaultValue` — one literal, or a screened raw expression |
| [constraints.blood](ddl/constraints.blood) | `PrimaryKey`, `UniqueConstraint`, `ForeignKey`, `CheckConstraint`, `Index`, `IndexColumn`, actions, methods |
| [objects.blood](model/objects.blood) | `EnumType`, `Sequence`, `View`, `CheckOption` |
| [db.blood](ddl/db.blood) | `Db` — the container, creation order, `validate` |
| [dialect.blood](dialect.blood) | `Dialect` and its capability metadata |
| [names.blood](model/names.blood) | identifier rules and the PostgreSQL byte limit |
| [json.blood](model/json.blood) | the export structs and the deterministic encoder |
| [ddl.blood](ddl/ddl.blood) | PostgreSQL and SQLite scripts |
| [error.blood](error.blood) | one `Error`, with a stable `code` |

A value is the whole schema: `Db` owns `Vec`s in declaration order and no map, so equality, ordering and
`std.Json` output are all defined. Nothing is inferred at run time.

`Table.add_column` stores a copy, so a field set on the caller's column after the call never reaches the
table. Apply settings before adding, or name them in the constructor: `Column.optional(name, type)` and
`Column.defaulted(name, type, default)` carry the two that usually need applying.

## Public API

Constructors (`Db.new`, `Table.new`, `Column.new`, `Column.optional`, `Column.defaulted`,
`Index.new`, `ForeignKey.to`, the `ColumnType.*` family, …), the mutators on them, and:

- `Db.validate(dialect) fails { Error }` / `Db.problems(db, dialect) -> Vec<Error>` — every reason the
  schema would be refused, in declaration order
- `Db.ddl(dialect) -> str fails { Error }` / `Db.ddl_with(dialect, opts)` — a whole creation script
- `Db.export() -> ExportSchema`, `Db.export_tables() -> Vec<ExportTable>`
- `Db.to_json()`, `Db.to_tables_json()`, `Db.to_json_pretty()`
- `Db.creation_order()`, `Db.required_schemas()`, `Db.table()`, `Db.table_names()`, `Db.enum_index()`
- `Dialect.*` capability predicates, `Dialect.max_identifier_bytes`, `Dialect.of`
- `Error.code()`, `Error.message()`

Identifier quoting is deliberately **not** public: scope 2 owns that surface. It is used internally here.

## JSON contract

`EXPORT_VERSION` is `1`. `Db.to_tables_json()` is the contracted `tables` array; `Db.to_json()` wraps it in
`{version, tables, schemas?, enums?, sequences?, views?}`.

Every table carries the contracted fields, always present, in this order:

```json
{"name":"t",
 "columns":[{"name":"a","type":"integer","nullable":false,"default":null}],
 "primaryKey":null,
 "indexes":[],
 "foreignKeys":[]}
```

Columns carry `name`, `type`, `nullable`, `default` — `default` is the dialect-neutral SQL fragment or
`null`. Extensions follow and are omitted when empty: `schema`, `uniqueConstraints`, `checkConstraints`,
`comment`, `unlogged` on a table; `defaultKind`, `autoIncrement`, `generated`, `comment` on a column.
Keys are camelCase. `defaultKind` (`null` / `boolean` / `number` / `string` / `raw`) lets a reader rebuild
the typed default without parsing SQL.

`type` comes from a closed grammar: `integer`, `varchar(255)`, `numeric(10,2)`, `timestamptz(6)`,
`enum:<qualified name>`, and a `[]` suffix for a one-dimensional array. See
[`ColumnType.token`](types/types.blood).

### Determinism

Two schemas describing the same database encode to the same bytes.

- sorted: tables, enums, sequences, views, declared schemas (by qualified name); per-table indexes,
  foreign keys and unique constraints (by resolved name); checks (name, then expression)
- declaration order, because it is meaningful: columns, index columns, view columns, enum values
- unnamed keys are named first (`{table}_{columns}_{pk|unique|fk|check}`), then sorted, so a name never
  depends on position
- no `Map` anywhere in the export path, and numbers stay exact decimal text rather than floats

`json_tests.blood` asserts this byte-for-byte, including the same schema assembled in a different order.

## DDL contract

`Db.ddl` validates first, so a feature with no equivalent is **refused** rather than silently dropped.
Statements are separated by a blank line and the script ends with a newline.

PostgreSQL: `CREATE SCHEMA` → `CREATE TYPE … AS ENUM` → `CREATE SEQUENCE` → `CREATE [UNLOGGED] TABLE` in
`creation_order()` → `ALTER TABLE … ADD CONSTRAINT` for keys whose target was not yet created → indexes →
`COMMENT ON` → views. A foreign-key cycle is therefore representable: the key that has no created target
is deferred.

SQLite: optional `PRAGMA foreign_keys = ON`, then tables in `creation_order()`, then indexes, then views.
An `INTEGER` single-column primary key is emitted inline as the rowid alias (`AUTOINCREMENT` for
`Always`), every other key becomes a table-level `CONSTRAINT`. Enum columns get
`CONSTRAINT "<table>_<col>_check" CHECK ("<col>" IN (…))` from the declared `EnumType`. Comments and
sequences have no equivalent, so `validate` refuses them; so does a foreign-key cycle, because SQLite has
no `ADD CONSTRAINT`.

DDL defaults to PostgreSQL 17. For virtual generated columns, pass `DdlOptions { pg_major: 18 }` or `19` to `ddl_with`. SQLite supports virtual generated columns from 3.31. The options `if_not_exists` and `sqlite_foreign_keys_pragma` default to false. With `if_not_exists` a
SQLite view becomes `CREATE VIEW IF NOT EXISTS` instead of a `DROP`/`CREATE` pair; PostgreSQL has no
`IF NOT EXISTS` for `CREATE TYPE`, so types stay unconditional.

## Known limits

- JSON export only. There is no reader for these documents, and no parser turning a `type` token or a
  `default` fragment back into a value — that is scope 12 (compatibility), where the drizzle shapes get
  pinned against real drizzle output.
- Client-side and generated defaults (`$defaultFn`, `$onUpdate`) are not modelled. A default here is a
  server-side SQL fragment; mutation-time behaviour belongs to scope 4.
- Only one-dimensional arrays.
- PostgreSQL `CREATE TYPE` and `ALTER TABLE … ADD CONSTRAINT` have no `IF NOT EXISTS`, so a re-run of an
  `if_not_exists` script can still fail on those two.
- No `CREATE INDEX CONCURRENTLY`, no `NOT VALID` / `VALIDATE CONSTRAINT`, no `DEFERRABLE` on a `CHECK`,
  no table inheritance, no partitioning, no collations, no `ALTER TYPE … ADD VALUE`.
- No diffing and no `ALTER TABLE` generation: this scope emits a creation script only. Versioned migrations run separately.
- Names are screened rather than quoted-and-left-alone: `' " \ ; , ( ) [ ] :` and any `.` are refused,
  and PostgreSQL gets the 63-byte limit. Anything else is passed through and quoted at emit time.
- The [write adapter](../../../shared/schema-adapter/lib.blood) omits computed and always-generated identity columns, including from checked returning lists. Arrays require a separate driver codec.
