# bf_mutations

Start with [generated inserts and patches](../../typed-queries/borm/README.md#write-a-generated-row) for application code. Use this lower-level builder for dynamic columns, bulk operations or custom conflicts. It checks column names and values against supplied metadata at build time.

Use `.where_eq("id", .Int(42))`, `.where_is_null("nick")` or
`.where_is_not_null("nick")` to add a filter to an update or delete.
Chained filters are joined with `AND`. Finish with `.build_strict(.Postgres)?`
to catch an omitted filter. For upserts, `borm.schema.on_primary_key` takes the
schema table and explicit assignments.

The builder supports insert, update, patch, delete, conflict handling,
returning and bulk writes. Standalone Blood `0.0.26` package, no dependencies, no driver, no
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
- Before splitting a PostgreSQL `ON CONFLICT (cols) DO UPDATE` batch, the builder
  checks for duplicate conflict keys across all rows. A single command that updates
  the same row twice fails with SQLSTATE 21000. Splitting it could let a later chunk
  overwrite an earlier one. `BuildError.DuplicateConflictKeys { row, other, keys }`
  reports the first duplicate pair regardless of chunk size.
- The check treats floating-point NaNs as equal and skips keys with NULL or omitted
  columns. The database resolves named constraints, `NULLS NOT DISTINCT`, collations,
  and numeric coercions. SQLite keeps its existing behavior. MySQL rejects this
  clause as `Unsupported` before the scan.

## API

| File | Surface |
|---|---|
| `value.blood` | `Kind`, `Value` (`Null`…`Json`), `Value.kind`, `Kind.accepts` |
| `dialect.blood` | `Dialect`, `Feature`, `placeholder`, `quote_char`, `params_limit`, `supports`, `default_values`, `quote` |
| `table.blood` | `Column`, `Table`, `lookup`, `qualified_name`, `qualified`, `kind_of` |
| `predicate.blood` | `Op`, `ListOp`, `Predicate`, `cmp`/`list`/`is_null`/`is_not_null`/`and`/`or`/`not`/`raw`, `bind_count` |
| `assign.blood` | `Assigned`, `Assignment.set`/`excluded`/`raw`, `Change`, `Change.keep`/`clear`/`to` |
| `insert.blood` | `InsertMode`, `ConflictTarget`, `Conflict`, `Insert`, `with_rows`, `build`, `build_upto`, `chunks`, `chunks_upto` |
| `insert_select.blood` | `InsertSelect`, `build`, `build_upto` |
| `update.blood` | `Update`, `set`, `patch`, `filter`, `where_eq`, `where_is_null`, `where_is_not_null`, `build`, `build_upto`, `all_rows` |
| `delete.blood` | `Delete`, `filter`, `where_eq`, `where_is_null`, `where_is_not_null`, `build`, `build_upto`, `all_rows` |
| `write_cte.blood` | `WriteStep`, `CteStage`, `CteInsert`, `CteTail`, `WriteCte`, `then`, `build`, `build_upto`, `projection` |
| `strict.blood` | `Update.build_strict`/`build_strict_upto`/`confirm_all_rows`, same on `Delete` |
| `bounds.blood` | `RowBounds`, `Bounded`, `BoundsError`, `Update.expect_rows`/`build_bounded`/`build_bounded_upto`, same on `Delete`, `Bounded.verify`, `RowBounds.check` |
| `concurrency.blood` | `Versioned`, `ApplyError`, `Update.bump_version`/`bump_version_upto`, `Versioned.verify` |
| `query.blood` | `Query`, `Prepared`, `Returning`, `Returning.columns` |
| `bulk_plan.blood` | `Backend`, `BulkLimits`, `BulkMethod`, `Decline`, `CopySpec`, `LoopSpec`, `BulkPlan`, `Insert.plan`/`plan_upto`/`split_plan`/`split_plan_upto`, `round_trips`/`statements`/`queries`/`needs_transaction` |
| `error.blood` | `BuildError` (34 variants) |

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
| Strict update/delete: a predicate is required, `all_rows` opts out | yes | yes | `strict_tests.blood` |
| Affected-row bounds carried with the statement and verified from the count | yes | yes | `bounds_tests.blood` |
| Version guard matches, increments in SQL, and verifies the row count | yes | yes | `concurrency_tests.blood` |
| `= <> < <= > >=`, `IN`/`NOT IN`, `IS [NOT] NULL` | yes | yes | `predicate_tests.blood` |
| A comparison against `NULL`, refused with an operator-specific suggestion | refused (`NullCompare`) | refused | `predicate_tests.blood` |
| A membership list holding `NULL`, refused with the member's index and a per-operator suggestion | refused (`NullListMember`) | refused | `predicate_tests.blood`, `mysql_tests.blood` |
| `AND`/`OR`/`NOT` groups, parenthesised | yes | yes | `predicate_tests.blood` |
| Raw SQL fragment | yes, no placeholders | yes, no placeholders | `predicate_tests.blood`, `insert_tests.blood` |
| `ON CONFLICT ((expr)) [WHERE index-predicate]` | yes | yes | `write_cte_tests.blood` |
| Chained writes `WITH s AS (<write> RETURNING ..) …`, ending in a read of the alias or an `INSERT ... SELECT` from it | yes | refused (`Unsupported`) | `write_cte_tests.blood` |
| `Returning.columns(table)`: a returned list resolved to named, typed columns | yes | yes | `write_cte_tests.blood` |

MySQL 8 (`mysql_tests.blood`) renders the plain path — single, bulk and chunked inserts, updates,
deletes, explicit nulls, an unchecked table — in backticks with one bare `?` per bind, and produces the
same `binds` as the other two dialects for one statement shape. What MySQL cannot spell is refused as
`Unsupported`, never re-spelled: a data-modifying `WITH`, `RETURNING`, `ON CONFLICT` in every shape (`ON DUPLICATE KEY UPDATE`
takes no arbiter and `VALUES(col)` is not `excluded.col`), `ON CONSTRAINT`, and `INSERT OR …`. An
all-defaults row there is an empty column list with an empty value tuple, since MySQL has no
`DEFAULT VALUES` keyword. Raw fragments still fail on a `?`
(`RawPlaceholder`), which matters more under an anonymous marker: a `?` inside a quoted name is part of
the name to the server, so counting marks over finished text is not a bind check.

Negative fixtures cover, per file: unknown column, empty column name, duplicate column, column list
vs row shape, two rows naming the same key tuple (`DuplicateKeys`, across a chunk boundary too), wrong value kind (both kinds named in the error), null into a required column, a
required column left uncovered, empty membership list, empty group, a comparison against null
(`NullCompare` suggests `is_null`, `is_not_null` or a non-null bound, while an assignment may still bind null), a
null member in an `IN`/`NOT IN` list (`NullListMember` names the operator and the member's index, and suggests a
non-null list because a null member matches no row on its own and, under `NOT IN`, takes the rest of the list with
it), bind
ceiling, a row that cannot fit any chunk, and a placeholder smuggled into raw SQL.

Type checking is *not* the compiler's here: `Value` is a closed sum, so the shape of a bind is known
before rendering, and `Kind.accepts` is what rejects a `Text` into an `Int` column. Widening is
deliberately narrow — `Int` to `Float`/`Decimal`, `Text` to `Json`, nothing else.

## Scoped writes

`build` renders what it is given, so `Delete { table }` with no filters is `DELETE FROM "app"."users"`.
`build_strict` is the entry point for statements whose filter list arrives from elsewhere: with no
predicate and no opt-in it fails `BuildError.NoPredicate { table, instead }`, naming the table it would have
cleared. `instead` carries the remedy — both ways out, a predicate or the `confirm_all_rows()` opt-in — so a
caller reading the refusal is told how to scope the statement rather than sent to this file to find the
options. `bump_version` runs the same check, so the guarded path reports the same pair. `all_rows` — a field
on both statements, or `confirm_all_rows()` at the end of a chain — grants permission to emit no `WHERE`. It
is permission only: filters that are present are still rendered, so an opted statement is never broader than
its own predicates. The scope check runs first, before the bind ceiling, the empty SET list and the dialect
capability checks.

A predicate list is not the same as a narrow predicate: `Predicate.raw("1 = 1")` satisfies the strict
rule, because the builder cannot decide what a raw fragment matches. Scoped writes guard against a
filter list that came back empty, not against a caller who writes a tautology.

`RowBounds` closes part of that gap from the other side, on the count rather than the clause.
`expect_rows(RowBounds.exactly(1))` declares how many rows the caller will accept the statement changing,
and `build_bounded` hands back a `Bounded`: the statement `build_strict` renders — no dialect fails a
write on its row count, so bounds are never rendered into SQL — with the bound still attached to it.
Run it inside the transaction, then `Bounded.verify(affected)` on the count the driver reported before
committing: under `at_least` is `BoundsError.Below`, over `at_most` is `Above`, and a count that fits is
returned. `RowBounds.no_more_than`, `no_fewer_than`, `between` and `exactly` say which side is limited;
`between(5, 2)` admits no count, so the statement builds and every count is then refused
(`BoundsError.Unsatisfiable`) rather than the bound being clamped or swapped — a typo rolls back instead of
writing, and `no_more_than(0)` is a legal bound for a write that must find nothing. The scope rule runs
first, because a bound limits how many rows changed, not which rows a statement addresses.

The count is the driver's, and the engines are not interchangeable: PostgreSQL and SQLite report every row
the statement wrote, including a row whose values did not move, while MySQL's `changes` counts only rows
that moved. Read a ceiling against the engine running it, the same count `Versioned.verify` is handed.
`RowBounds.check(table, affected)` is the verification for a caller holding a `Query` and a bound separately.
Inserts carry no bound: their row count is the rows the caller supplied, so a count that disagrees with them
is a bug in the batch, not a predicate that quietly stopped matching.

`Update.bump_version(dialect, column, expected)` composes the two halves of an optimistic-concurrency
write in one statement: `WHERE "rev" = $n` with the version that was read and `SET "rev" = "rev" + 1`.
The increment is arithmetic the server does, so no host-side `expected + 1` can overflow or drift from
what was stored, and the bump is a raw fragment built from the dialect's own quoting, never from caller
text. That quoting goes through the same raw-placeholder rule as any other fragment, so a column whose
name contains `$` or `?` is refused rather than emitted unnumbered. The guard is not a row scope — an update whose only predicate is the version is refused exactly as
`build_strict` refuses it — and a column the table declares is checked like any other.

`Versioned.verify(affected)` closes the loop on the count the driver reports: zero rows is
`ApplyError.Stale`, and more than one is `ApplyError.Ambiguous` for a predicate-scoped bump. A write
scoped to the whole table by opt-in may land any positive count, which `verify` returns. This package
does not run statements, so the count comes from the caller's driver: `pg` reports `rows_affected`,
MySQL reports `changes`. Versions are `i64` only, and a guarded write expects one statement — a retry
loop re-reads and rebuilds.

## Bulk insert plans

`Insert.plan` decides *how* a bulk insert is sent and hands back statements `Insert.chunks_upto`
rendered, so a plan is executable rather than advisory. Each backend has one preferred method, and it is
declined only for a capability that method cannot carry — never silently:

| Backend | Preferred | Declined for | Fallback |
|---|---|---|---|
| PostgreSQL | `COPY ... FROM STDIN` | `RETURNING`, `ON CONFLICT`, an all-defaults row | `MultiValue` chunks |
| MySQL 8 | `INSERT` multi-values | — | — |
| SQLite | prepared loop: one prepare, one bind per row | no row to bind | one `INSERT ... DEFAULT VALUES` |
| D1 | one atomic `batch()` | — | — |

- `COPY` carries no placeholders, so it is the one bulk path not capped by the parameter count: a load
  wider than 65,535 binds stays one statement where the `INSERT` fallback splits.
- A loop's `LoopSpec.rows[r]` is the whole bind list for one execution — the row's cells, then the
  conflict clause's binds repeated, because that clause binds by position. `statement` is the single-row
  shape, so a driver prepares once.
- A D1 batch is the only all-or-nothing multi-statement call it has, so `plan` refuses with
  `BatchTooLarge` when the chunks exceed `limits.statements`; `split_plan` takes the split and
  `needs_transaction` reports it. Chunks stay legal against D1 preflight: numbered `?1..?N`, dense in
  bind order.
- D1 has no reliable `RETURNING`, so a plan for it refuses one as `BackendRefused`. The same insert plans
  through `.Sqlite`, where the text is legal, for a build that answers with rows.
- Chunking an upsert does not move the answer on SQLite or D1 — a later row wins in statement order
  either way — while PostgreSQL's refusal of one command touching a row twice is checked across the whole
  batch. `plan` runs that check before cutting, so it fails on the same rows at any ceiling.
- `BulkLimits` defaults to 65,535 binds on PostgreSQL and MySQL, 32,766 on SQLite, and 99 binds across 100
  statements on D1 — the published hosted bind count, one below what the local workerd build answers for.
  Text-size ceilings (`max_allowed_packet`, D1's per-statement bytes) stay the driver's.

## Write CTE chains

`WriteCte` composes the package's own builders into one PostgreSQL statement:

```blood
WriteCte {
    stages: [CteStage {
        name: "moved"
        step: .Delete(Delete { table: users(), filters: [Predicate.cmp(.Eq, "id", Value.Int(7))], returning: .Only(["id", "email"]) })
    }]
    tail: .Relocate(CteInsert { table: archive(), cols: ["ref", "mail"], from: ["id", "email"] })
}.build(.Postgres)?
// WITH "moved" AS (DELETE FROM "app"."users" WHERE "id" = $1 RETURNING "id", "email")
// INSERT INTO "app"."archive" ("ref", "mail") SELECT "id", "email" FROM "moved"
```

- A stage is an `Insert`, `Update` or `Delete`, rendered by the builder that owns it, so it keeps every
  check it runs standing alone — including `build_strict`'s scope rule for an update or a delete. Each
  stage must carry a `RETURNING` list: a data-modifying CTE writes whether or not anything reads it, so a
  stage with no returned columns is a write the rest of the statement cannot observe (`CteWithoutReturning`),
  and that list is also where the chain learns its column types.
- The `WITH` belongs at the top level, so the final clause is a select over the last alias (`.Read`) or the
  insert of a `Relocate` tail. `INSERT … WITH s AS (DELETE …) SELECT … FROM s` is what PostgreSQL rejects
  (`a data-modifying statement must be at the top level`), which is why `Relocate` names `cols`/`from`
  rather than wrapping an `InsertSelect` as a stage.
- Typing follows the alias. The last stage's `RETURNING` resolves against its table into a `Table` named
  for the alias, so the tail's output list, its filters, and both halves of a `Relocate` map are checked by
  name and kind: a column the stage did not return is `UnknownColumn { table: "moved", column: "nick" }`,
  and `Value.Int` into a returned `Text` is `TypeMismatch`. `projection()` reports the row shape the
  finished statement hands back — the last stage's returned columns narrowed by `output`, or the relocate
  insert's own `RETURNING`.
- Binds stay ordered across the composition. Each stage and the tail is rendered numbered from one, then
  shifted by the binds already committed (`Query.renumbered`), and each is built against the ceiling the
  chain has left (`build_upto`), so the numbers in the finished text are a function of stage order, a
  `BindLimit` names the ceiling in force where it hit, and the total never passes `limit`. `sql` still
  depends on shape only, so one `Prepared` serves every row set of a chain.
- There is no `chunks` for a chain: split apart, a later statement observes an earlier one's writes inside
  the same transaction, so the tail would read a different set of rows than the single statement returns.
  Raise the ceiling with `build_upto`, or push it into a stage's own row list with `Insert.chunks`.
- Only PostgreSQL runs a data-modifying `WITH` (`Feature.WriteCte`); SQLite's `WITH` bodies select and MySQL 8
  has no such clause, so both are refused `Unsupported { feature: .WriteCte }` before the chain is examined.
  An expression conflict target (`Feature.ConflictExpression`) is PostgreSQL and SQLite; MySQL is refused.
  The dialect gate runs first, so a chain that is wrong in other ways still reports the server that cannot
  run it at all.
- An `Expressions` entry is compared to an index definition, not to the rows being bound. Redundant
  parentheses drop out of that comparison on both servers, so an entry that is only a column name still
  infers that column's ordinary unique index — name a column in `Columns`, which is the one arbiter shape
  the `DuplicateConflictKeys` scan reads. An entry no index matches is refused by the server.
- What the builder cannot decide stays the server's: two stages that reach one stored row resolve in
  statement order, sibling stages read the same snapshot rather than each other's writes, and a stage over a
  table with no declared columns leaves its tail unchecked — the same unchecked path every other builder
  takes. Aliases are quoted like any identifier, and `check_raw` refuses a `$` or `?` inside an expression
  entry or index predicate, which bind nothing by construction.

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
`shared/sql-adapter` converts dynamic binds into native SQL values. Decimal and
JSON binds use text and may require explicit casts. The adapter allocates a
new parameter vector and does not establish the static performance target.

Bulk writes cover inserts. Table metadata is still hand-declared. `InsertSelect`
renders `INSERT INTO t (cols) <select>` over an already-built `Query`, and
`WriteCte` chains data-modifying stages under one top-level `WITH`, which only
PostgreSQL runs. SQLite rejects an upsert after DEFAULT VALUES. Use raw fragments
only for trusted SQL constants. Bind application input as values.

### Bulk upserts and guarded changes

Use `BulkUpsert` for rows that share a conflict target and update list. Include every scope column in `keys` when it is part of the unique constraint. Only columns in `take` adopt incoming values. The builder rejects an empty target, key changes and missing input columns. Deduplicate keys before chunking and execute all chunks in one transaction for an atomic result.

PostgreSQL conflict predicates qualify stored columns with the target table name. For optimistic updates, a filtered version bump always expects one affected row, even if the original builder had allowed a whole-table change. Check `Versioned.verify` before committing.
