# bf_mutations

Typed mutation builder for PLAN.md scope 4: insert, update, patch, delete, conflict handling,
returning and bulk writes. Standalone Blood `0.0.25` package, no dependencies, no driver, no
runtime service.

```sh
cd mutations
blood test
blood check
blood lint
```

## Output contract

Every build returns a `Query`, where the text and the values are separate:

```blood
pub struct Query {
    pub sql: str        // INSERT INTO "app"."users" ("id", "email") VALUES ($1, $2)
    pub binds: Vec<Value>  // the values, in placeholder order
}
```

- PostgreSQL gets `$1, $2, …`, SQLite gets `?1, ?2, …`, MySQL 8 gets a bare `?` per bind. Numbering
  comes from `binds.len()` at append time, so text and binds cannot drift apart. MySQL has no number
  to repeat, so a value used twice is bound twice and `binds` order is the whole contract there.
- `Query.prepared()` splits the reusable half off: `Prepared { sql, params }`. `sql` is a function
  of statement *shape* only — column list, row count, clauses — never of the values. Two inserts of
  different rows produce equal text with a different bind vector; that is asserted, not assumed.
- Identifiers are always quoted — `"a"` with `"` doubled inside on PostgreSQL and SQLite, `` `a` ``
  with the backtick doubled on MySQL, where a `"` is left alone because it is a string introducer,
  not a name delimiter — so reserved words and mixed case need no caller-side care.
- Binds are capped per dialect: `params_limit(.Postgres) == 65_535` (int16 parameter count),
  `params_limit(.Sqlite) == 32_766` (`SQLITE_MAX_VARIABLE_NUMBER` default), and
  `params_limit(.Mysql) == 65_535` (int16 parameter count of the prepared-statement protocol).
  Exceeding a limit is `BuildError.BindLimit`, never a silently truncated statement.
  `build_upto`/`chunks_upto` take an explicit ceiling for drivers with a lower one.

## API

| File | Surface |
|---|---|
| `value.blood` | `Kind`, `Value` (`Null`…`Json`), `Value.kind`, `Kind.accepts` |
| `dialect.blood` | `Dialect`, `Feature`, `placeholder`, `quote_char`, `params_limit`, `supports`, `default_values`, `quote` |
| `table.blood` | `Column`, `Table`, `lookup`, `qualified_name`, `qualified`, `kind_of` |
| `predicate.blood` | `Op`, `ListOp`, `Predicate`, `cmp`/`list`/`is_null`/`is_not_null`/`and`/`or`/`not`/`raw`, `bind_count` |
| `assign.blood` | `Assigned`, `Assignment.set`/`excluded`/`raw`, `Change`, `Change.keep`/`clear`/`to` |
| `insert.blood` | `InsertMode`, `ConflictTarget`, `Conflict`, `Insert`, `with_rows`, `build`, `build_upto`, `chunks`, `chunks_upto` |
| `update.blood` | `Update`, `set`, `patch`, `filter`, `build`, `build_upto` |
| `delete.blood` | `Delete`, `filter`, `build`, `build_upto` |
| `query.blood` | `Query`, `Prepared`, `Returning` |
| `error.blood` | `BuildError` (19 variants) |

## Feature matrix

Every row is backed by tests in the named file. Fixtures: `fixtures_tests.blood` declares
`users()` — `app.users` with `id Int` required, `email Text` required, `nick Text` nullable,
`score Float` nullable with default, `meta Json` nullable with default — and `anonymous()`, a table
with no declared columns, which exercises the unchecked path.

| Capability | Postgres | SQLite | Test |
|---|---|---|---|
| Single-row insert, column order = bind order | yes | yes | `insert_tests.blood` |
| Multi-tuple bulk insert, dense numbering | yes | yes | `insert_tests.blood`, `query_tests.blood` |
| Chunked bulk write under a bind ceiling | yes | yes | `insert_tests.blood` |
| `DEFAULT VALUES` | yes | yes | `insert_tests.blood` |
| Explicit null into a nullable column | yes | yes | `insert_tests.blood` |
| `INSERT OR REPLACE` / `OR IGNORE` | refused (`Unsupported`) | yes | `insert_tests.blood` |
| `ON CONFLICT DO NOTHING`, bare and targeted | yes | yes | `insert_tests.blood` |
| `ON CONFLICT ON CONSTRAINT` | yes | refused (`Unsupported`) | `insert_tests.blood` |
| `ON CONFLICT DO UPDATE SET … = excluded.…` | yes | yes | `insert_tests.blood` |
| …with a `WHERE` guard, and with `RETURNING` | yes | yes | `insert_tests.blood` |
| Bare `DO UPDATE` | refused (`TargetRequired`) | yes | `insert_tests.blood` |
| `excluded.` outside an upsert | refused (`ExcludedOutsideUpsert`) | refused | `update_tests.blood` |
| `RETURNING *` / named list | yes | yes | `insert_tests.blood`, `update_tests.blood`, `delete_tests.blood` |
| Update with SET list, checked | yes | yes | `update_tests.blood` |
| Patch: absent keeps, null clears, value sets | yes | yes | `update_tests.blood` |
| Patch with nothing to change | refused (`NoAssignments`) | refused | `update_tests.blood` |
| Delete with and without a `WHERE` | yes | yes | `delete_tests.blood` |
| `= <> < <= > >=`, `IN`/`NOT IN`, `IS [NOT] NULL` | yes | yes | `predicate_tests.blood` |
| A comparison against `NULL`, refused with an operator-specific suggestion | refused (`NullCompare`) | refused | `predicate_tests.blood` |
| `AND`/`OR`/`NOT` groups, parenthesised | yes | yes | `predicate_tests.blood` |
| Raw SQL fragment | yes, no placeholders | yes, no placeholders | `predicate_tests.blood`, `insert_tests.blood` |

MySQL 8 (`mysql_tests.blood`) renders the plain path — single, bulk and chunked inserts, updates,
deletes, explicit nulls, an unchecked table — in backticks with one bare `?` per bind, and produces the
same `binds` as the other two dialects for one statement shape. What MySQL cannot spell is refused as
`Unsupported`, never re-spelled: `RETURNING`, `ON CONFLICT` in every shape (`ON DUPLICATE KEY UPDATE`
takes no arbiter and `VALUES(col)` is not `excluded.col`), `ON CONSTRAINT`, and `INSERT OR …`. An
all-defaults row there is an empty column list with an empty value tuple, since MySQL has no
`DEFAULT VALUES` keyword. Raw fragments still fail on a `?`
(`RawPlaceholder`), which matters more under an anonymous marker: a `?` inside a quoted name is part of
the name to the server, so counting marks over finished text is not a bind check.

Negative fixtures cover, per file: unknown column, empty column name, duplicate column, column list
vs row shape, wrong value kind (both kinds named in the error), null into a required column, a
required column left uncovered, empty membership list, empty group, a comparison against null
(`NullCompare` suggests `is_null`, `is_not_null` or a non-null bound, while an assignment may still bind null), bind
ceiling, a row that cannot fit any chunk, and a placeholder smuggled into raw SQL.

Type checking is *not* the compiler's here: `Value` is a closed sum, so the shape of a bind is known
before rendering, and `Kind.accepts` is what rejects a `Text` into an `Int` column. Widening is
deliberately narrow — `Int` to `Float`/`Decimal`, `Text` to `Json`, nothing else.

## Execution and limits

Run `make catalog` from the root to exercise a generated PostgreSQL insert,
typed returning projection and pooled read. Run `make mysql-native` to create
a table, insert two rows, update one inside a transaction, read and delete
them on a live MySQL 8 server through `bf_mysql`, with every statement
rendered here for `.Mysql`; the fixture names a column `select` and binds a
string containing `?` and a backslash, so quoting and the anonymous marker are
actually exercised. MySQL has no `RETURNING`, so a write reports `changes` and
`insert_id` instead of rows, and the driver binds null, boolean, integer, real,
text and bytes (`UnsupportedValue` beyond those). The optional adapter in
`adapters/sql` converts dynamic binds into native SQL values. Decimal and
JSON binds use text and may require explicit casts. The adapter allocates a
new parameter vector and does not establish the static performance target.

Bulk writes cover inserts. Table metadata is still hand-declared. The
builder does not support INSERT SELECT, write CTEs or expression conflict
targets. SQLite rejects an upsert after DEFAULT VALUES. Use raw fragments
only for trusted SQL constants. Bind application input as values.
