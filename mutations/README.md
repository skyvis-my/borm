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

- PostgreSQL gets `$1, $2, …`, SQLite gets `?1, ?2, …`. Numbering comes from `binds.len()` at
  append time, so text and binds cannot drift apart.
- `Query.prepared()` splits the reusable half off: `Prepared { sql, params }`. `sql` is a function
  of statement *shape* only — column list, row count, clauses — never of the values. Two inserts of
  different rows produce equal text with a different bind vector; that is asserted, not assumed.
- Identifiers are always quoted (`"a"` with `"` doubled inside), so reserved words and mixed case
  need no caller-side care.
- Binds are capped per dialect: `params_limit(.Postgres) == 65_535` (int16 parameter count),
  `params_limit(.Sqlite) == 32_766` (`SQLITE_MAX_VARIABLE_NUMBER` default). Exceeding a limit is
  `BuildError.BindLimit`, never a silently truncated statement. `build_upto`/`chunks_upto` take an
  explicit ceiling for drivers with a lower one.

## API

| File | Surface |
|---|---|
| `value.blood` | `Kind`, `Value` (`Null`…`Json`), `Value.kind`, `Kind.accepts` |
| `dialect.blood` | `Dialect`, `Feature`, `placeholder`, `params_limit`, `supports`, `quote` |
| `table.blood` | `Column`, `Table`, `lookup`, `qualified_name`, `qualified`, `kind_of` |
| `predicate.blood` | `Op`, `ListOp`, `Predicate`, `cmp`/`list`/`is_null`/`is_not_null`/`and`/`or`/`not`/`raw`, `bind_count` |
| `assign.blood` | `Assigned`, `Assignment.set`/`excluded`/`raw`, `Change`, `Change.keep`/`clear`/`to` |
| `insert.blood` | `InsertMode`, `ConflictTarget`, `Conflict`, `Insert`, `with_rows`, `build`, `build_upto`, `chunks`, `chunks_upto` |
| `update.blood` | `Update`, `set`, `patch`, `filter`, `build`, `build_upto` |
| `delete.blood` | `Delete`, `filter`, `build`, `build_upto` |
| `query.blood` | `Query`, `Prepared`, `Returning` |
| `error.blood` | `BuildError` (18 variants) |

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
| `AND`/`OR`/`NOT` groups, parenthesised | yes | yes | `predicate_tests.blood` |
| Raw SQL fragment | yes, no placeholders | yes, no placeholders | `predicate_tests.blood`, `insert_tests.blood` |

Negative fixtures cover, per file: unknown column, empty column name, duplicate column, column list
vs row shape, wrong value kind (both kinds named in the error), null into a required column, a
required column left uncovered, empty membership list, empty group, bind ceiling, a row that cannot
fit any chunk, and a placeholder smuggled into raw SQL.

Type checking is *not* the compiler's here: `Value` is a closed sum, so the shape of a bind is known
before rendering, and `Kind.accepts` is what rejects a `Text` into an `Int` column. Widening is
deliberately narrow — `Int` to `Float`/`Decimal`, `Text` to `Json`, nothing else.

## Execution and limits

Run `make catalog` from the root to exercise a generated PostgreSQL insert,
typed returning projection and pooled read. The optional adapter in
`adapters/sql` converts dynamic binds into native SQL values. Decimal and
JSON binds use text and may require explicit casts. The adapter allocates a
new parameter vector and does not establish the static performance target.

Bulk writes cover inserts. Table metadata is still hand-declared. The
builder does not support INSERT SELECT, write CTEs or expression conflict
targets. SQLite rejects an upsert after DEFAULT VALUES. Use raw fragments
only for trusted SQL constants. Bind application input as values.
