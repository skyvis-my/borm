# features/generate-queries/codegen/tool

The build-time half of Borm's code generation. It reads JSON descriptions of tables and queries,
compiles each statement against those descriptions only — no database, no reflection — and writes
native Blood: model types, SQL with the placeholder markers baked for each dialect, a specialized
binder, a specialized row decoder, and offline metadata.

The generator is a Blood package named `bf_gen`. The generated code uses the
`borm_codegen` runtime contract for bound parameters, row decoding and offline metadata.

## Running it

All commands run from the repository root.

```sh
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json --check
blood run bf_gen.main -- explain unknown_column
```

`--check` renders everything, writes nothing, and exits nonzero if the committed output no longer
matches its inputs; that is the CI gate. One group can also be built without a config file:

```sh
blood run bf_gen.main -- generate --group blog \
    --tables features/generate-queries/codegen/fixtures/blog.tables.json \
    --queries features/generate-queries/codegen/fixtures/blog.queries.json --out features/generate-queries/codegen/gen/blog
```

| Flag | Effect |
| --- | --- |
| `--check` | report drift, write nothing, exit 2 if there is any |
| `--print NAME` | render one file (`models`, `metadata`, `columns`, or a query name) to stdout and stop |
| `--no-prune` | keep outputs this generator no longer produces |
| `--mysql` | also generate `mysql.blood` with anonymous markers, binders and typed row decoders |
| `--pg-wire` | also generate `pg_wire.blood` with direct positional PostgreSQL row decoders (implies `pg_codecs.blood`) |
| `--on-unknown text` | map an unmappable SQL type to `str` instead of refusing (warns per column) |
| `--json` | diagnostics and the per-group summary as one JSON object on stdout |
| `--quiet` | no summary when there is nothing to report; errors are still printed |

`--json`, `--quiet` and `--on-unknown` work on either side of the subcommand.

| Exit | Meaning |
| --- | --- |
| 0 | inputs compiled, output is current |
| 1 | a diagnostic was raised; nothing was written for the affected group |
| 2 | `--check` found output that does not match its inputs |
| 3 | bad command line, or `explain` was given a code that does not exist |

## Typed table reads

Set `"reads": true` on a config group. The [board group](../fixtures/codegen.json)
uses just a [table declaration](../fixtures/reads/notices.json) and an empty
`queries` list. Run the config command above. This emits `sql.Row` models,
typed columns, [table methods](../gen/board/reads.blood) and [write models](../gen/board/writes.blood). The package compiling
the generated files needs `borm`, `sql`, `bf_mutations`, `bf_select` and the `borm_codegen`
runtime. See the [runtime manifest](../package.blood) for capabilities.

With `"reads": true`, writes are enabled by default. Set `"write_models": false`
for read-only output. Groups without generated reads can still request standalone
write models with `"write_models": true`. Use inferred literals for writable tables,
such as `products.insert(.{ id: 42, title: "Welcome" })?` in the shop group.
A single primary key enables `products.find_optional(42)?` for zero or one row. For writable models it also enables `products.patch(42, .{ title: .Some("Updated") })?`.
These calls use
`RETURNING` on PostgreSQL and SQLite. MySQL 8 rejects this operation before
execution. Use the generated input's `.statement()` for non-returning writes.
Build failures surface as `borm.Error.Write`. See the [application example](../../../typed-queries/borm/README.md#write-a-generated-row).

Each table gets `select()`. A declared single-column primary key also enables
`find(key)` with the column's scalar type. For composite keys, chain a filter
for each component. Groups using `strong_ids` must keep reads disabled.
Use `eq`, `ne`, `lt`, `le`, `gt` or `ge` with a scalar of the column's type,
and `asc()` or `desc()` for ordering. Database failures retain their
`sql.Error` in `borm.Error.Database`. Rendering failures use `Build`, and
out-of-range parameter conversions use `Overflow`.

## Inputs

`tables` is `[{name, columns}]`, and a column is either
`{name, type, nullable, default}` or the shorthand `"name type [null]"` — words, not colons, because a
SQL type is allowed to contain them, so `"ts timestamp without time zone"` is one non-nullable column
and `"bio text null"` is one nullable one.

`queries` is `[{name, sql, params, columns}]`. `params` and `columns` take the object form or the
shorter `"name:type"`. `columns` exists for the projections the compiler cannot type from the schema
alone — aggregates, expressions, and columns read through a CTE or a subquery. `params` entries are
positional: the *n*th declaration is `$n`.

Either file may be a bare list or the list under its own key (`{"tables": [...]}`), and a `note` on an
entry is documentation for whoever reads the JSON next; it is not read.

A query entry may declare `"all_rows": true` to authorize one write that addresses every row of its
table. It is the way out of both whole-table shapes an UPDATE or DELETE can take — no `WHERE` at all, and
a `WHERE` no row can fail — and it grants nothing else: the statement's own filter still applies, so an
authorized write is never broader than the entry it came from.

Unknown keys inside an entry are ignored. Every key that is recognised is validated, and a bad one is
a diagnostic rather than a silent default.

```json
{
  "name": "count_by_status",
  "sql": "SELECT status, count(id) AS n FROM posts GROUP BY status",
  "params": [],
  "columns": [{ "name": "n", "type": "bigint", "nullable": false }]
}
```

### Annotated `.sql` query inputs

A file named under `queries` (a `--queries` argument or a config group's `"queries"` list) may end in
`.sql`, which keeps the SQL in the file it belongs to. Statements are separated by `;`, and each one is
introduced by a `-- @query NAME` line, so the same entry shape the JSON file writes arrives annotated
instead:

```sql
-- @query published_posts
-- @note both markers bind one argument each, in the order written
-- @param status:text
-- @param 2 min_age:integer
-- @column best:double precision null
SELECT p.id, p.title, max(p.score) AS best FROM posts p JOIN users u ON u.id = p.uid
WHERE p.status = $1 AND u.age >= $2 GROUP BY p.id, p.title;
```

| Line | Means |
| --- | --- |
| `-- @query NAME` | starts an entry; `NAME` is exactly a JSON `name`, and it is unique in the group |
| `-- @param [slot] name:type` | one positional binder argument, in the order the binder fills them |
| `-- @column name:type [null]` | a projection the compiler cannot type from the schema |
| `-- @note text` | documentation for whoever reads the file next; it is not read |

The slot number is optional and, when written, must continue the run — a `@param` that skips or repeats a
slot is a `param_slot_gap` or `duplicate_param` error, positioned at that line. A declaration's type text
keeps every colon and space after the first one, so `level:enum:app.severity` and
`best:double precision null` read as one declaration each, and the trailing word `null` marks a nullable
entry, as in the table shorthand. An annotation line carries its declaration and nothing else, so prose
about a query goes on its own `-- @note` line rather than after the declaration it describes.

Only a `--` comment the SQL scanner reads as a comment can carry an annotation: a `;` or an `-- @query`
inside a string, a quoted identifier or a `$$ … $$` body stays data, and an annotation written *after* its
statement's first token is refused rather than read as SQL. `-- @` annotations are recognised only ahead of
their statement, so a file whose every statement is named reads the same as the equivalent JSON: the same
compiler, the same generated files, and the same digests in `manifest.json`. A `.sql` file named under
`tables` is a `sql_not_tables` error, and a `--config` file is still JSON only.

## Output

Each output group uses one namespace (`borm_codegen.gen.<group>`). The default is a flat output group:
one `q_<query>.blood` beside `models.blood`, which is what `gen/ids` does. A directory may hold at most
nine tracked files, and `make layout` enforces that everywhere in the repository, so a group whose query
modules would pass nine sets `"query_subdirs": true` to place them under `queries/<initial>/` instead —
`gen/blog` and `gen/lite` both do. That is the only difference between the two layouts: the same modules,
namespaces and contract, and `"write_package": true` still writes `package.blood` at the group root.

| File | Contents |
| --- | --- |
| `models.blood` | one struct per table, plus `table_meta()` for each; with `strong_ids`, key fields carry the wrapper |
| `q_<query>.blood` | row struct, both baked `StaticQuery` constants, `bind_<query>()`, `decode_<query>()`, `<query>_meta()`; a slot pinned to one key column is taken and read as that key |
| `mysql.blood` | optional MySQL SQL text, binders, column checks and row decoders |
| `pg_codecs.blood` | optional native `Pg<Row>` structs and the cell-based `decode_pg_<query>` readers |
| `pg_wire.blood` | optional `decode_pg_wire_<query>` readers that fill those rows straight from a `DataRow` |
| `columns.blood` | optional `borm_codegen.ColumnRef` for every declared column, plus one key wrapper per table |
| `metadata.blood` | `schema_meta()` — the whole group, self-describing |
| `manifest.json` | digests of the above, and of the inputs that produced them |

Names are sanitized into legal Blood identifiers (`type` becomes `type_`) and the `name` a driver
sees stays exactly as declared, so a rename never changes what the database returns. Two inputs that
sanitize onto one name are a `name_collision` error, not a silent overwrite. A group with
`"strong_ids": true` claims each `<Table>Id` as well, so a table named `users_id` next to a table named
`users` is refused rather than quietly shadowing the wrapper.

Every generated struct derives `Eq` and `Show`, and `Copy` too when all of its fields are fixed-width
scalars (`i64`, `bool`, `f64`, nullable or not). A key field counts as fixed-width when the scalar its
wrapper holds does, so `PostTagsRow` over two `i64` keys is `Copy` while a row carrying a `str` key is not.
A row that carries text owns heap buffers, and calling that copyable would hide an allocation behind an
assignment. Models and query rows both use the same rule.

Both marker forms are written from one input: `$1` for postgres, `?1` for sqlite, numbered from 1 up to
the declared parameter count with no gap and no zero. A parameter may be used twice or named out of
order (`BETWEEN $2 AND $1`), and a bare `?` takes the next slot; the binder still fills the slots in
declaration order. Strings, quoted identifiers, comments and dollar-quoted bodies are masked before
markers are found, so `'$1'` stays text. With `--mysql`, each real marker becomes an anonymous `?`. The
MySQL binder takes arguments in declaration order and pushes one value per marker in SQL order.
Set `"mysql": true` on a configuration group to enable this output for that group.
Convert each result column to `MysqlField.of(column.label, column.code, column.flags)`.
Use `check_mysql_<query>` once per result set, even when empty, then
`decode_mysql_<query>` for each row. For one row, `read_mysql_<query>` combines
both steps. Decoding consumes the supplied cells.

`--pg-wire` builds on the rows in `pg_codecs.blood`, which the flag turns on for the group, and writes one
`decode_pg_wire_<query>(columns, values)` per query: the payloads a PostgreSQL `DataRow` carried, read by
position into the native row, with no cell built in between. Pass `bf_postgres.codec_columns(result)` for
the descriptor and the result's `Vec<Option<Vec<u8>>>` for one row; each payload is moved out, so the
vector is spent by the call. Every position is checked against the reported OID, format code and
nullability before a byte is read, and a `json` projection is split between the `json` and `jsonb` readers
by the OID the server reported. Set `"pg_wire": true` on a configuration group to enable it per group.
A query is skipped whole — with a `pg_wire_unsupported` warning — when one of its projections has no
pinned wire type, such as a column `--on-unknown text` mapped to `str`; `decode_pg_<query>` still reads
that row through cells, and a group with nothing to read writes no file.

## Column references and strong IDs

Set `"columns": true` on a group to also emit `columns.blood`, and `"strong_ids": true` to wrap each
table's key in its own type. The module is opt-in per group, and there is no command-line flag for it:
a group that never asks for typed columns pays nothing, and `borm_codegen` is where the bridges live.

For each table the file declares one `pub const <table>` holding a `<Table>Columns` struct, with one
`borm_codegen.ColumnRef<T>` per declared column in schema order. `T` is the Blood type the column reads
as, and `table`/`name` keep the database spellings, so `users.type_` still renders `"type"`. Each
reference bridges to both render layers: `projection()` and `nulled()` give `bf_select` a typed
projection (`nulled` moves the slot to nullable, which is how a nullable column reads back), and
`expr()`, `equals()`, `compare_with()`, `is_null()` and `is_not_null()` give `bf_expressions` a
predicate. Every comparison takes both sides as `ColumnRef<T>` with one `T`, so the type parameter is
where the checking happens. A name neither layer can quote — longer than 128 bytes, or with anything
outside `[A-Za-z0-9_]` — is refused as `unquotable_name` instead of emitted, because a reference that
only fails at render time is a reference that will.

With `strong_ids`, a table whose primary key is one column gets `<Table>Id`: a wrapper around the stored
scalar, deriving `Copy` when that scalar is fixed-width, with `of`, `raw`, `bind()` for `bf_select.Bind`
and an `impl bf_expressions.ToExpr` so a key reaches a bind position. A foreign key carries the wrapper of
the table it points at when it names that table's primary key with one column. So `posts.author_id` is a
`ColumnRef<UsersId>` and `tags.id` a `ColumnRef<TagsId>`, both over an `i64` — which is exactly the case a
string-typed column reference cannot catch. Anything the schema does not describe as one table's identity
stays scalar: a composite primary key names no single value, a key pointing at a unique column rather than
the primary one borrows an identity it was not given, and a key pointing at a table this group does not
declare has no wrapper to adopt.

Generated models and decoded rows use the same wrapper. For example, `posts.editor_id` becomes
`Option<UsersId>`. Binders infer the key from direct comparisons in either direction, simple `IN`
lists and `BETWEEN` bounds in the top-level `WHERE`. Each use of a numbered slot must resolve
to the same identity. Nullable key parameters take `Option<UsersId>` and bind SQL NULL for
`.None`. SQL equality with a null parameter still follows SQL null semantics.

Reusing a slot for distinct keys reports `conflicting_key_filter`. A declared type incompatible
with the key reports `strong_param_type_mismatch`. Unknown origins, ambiguous references,
unnumbered markers and expressions without a direct mapping retain the declared scalar.

MySQL resolves keys before replacing numbered markers with `?`. Its binder accepts the same
wrappers as the positional binder and writes values in SQL occurrence order. Its decoder wraps
both required and nullable references after reading the stored values.

Metadata stays in the stored shape on purpose. `ParamMeta` and `ProjectionMeta` record
`LogicalType.BigInt` beside a `UsersId` field, because that is what the server sends and what
`borm_codegen.SchemaMeta.validate` compares a live result against.

The two limits that remain are elsewhere. `bf_expressions.eq`, `ne`, `lt` and friends stay generic over
`ToExpr` on purpose, so an expression built from `.expr()` values is untyped and `ColumnRef` deliberately
implements no `ToExpr`: reaching for the generic operators is visible. And `borm_codegen` now depends on
`bf_select` and `bf_expressions`, so a package that uses the contract has to grant `.Clock` to it.

The keys come from a canonical `bf_schema` export (`"version": 1`): a `primaryKey` object with a
`columns` list, and `foreignKeys` entries naming their `columns`, `referencedTable` and
`referencedColumns`. Both spellings are read — camelCase as the export writes it, snake_case as a
hand-written fixture tends to type it. A key that is present but malformed is a `bad_key` error rather
than a column silently typed as a scalar.

## Table repositories

Enable `"repositories": true` with `"write_models": true` in a group. The generator
emits `repos.blood` with a `Runner` trait. Wrap an existing connection or transaction
in a runner and pass it to `TagsRepo.new`. Use `into_runner` to reclaim it on exit.
The [SQLite runner](../../../../examples/generated/repos_tests.blood) exercises this
lifecycle with a physical column order that differs from the model.

Each table supports `read_all`, `count` and `insert`. Declaring a primary key adds
`by_key`, `patch` and `remove`. Insert and patch use explicit `RETURNING` projections
and fail to build on MySQL. Apply tenant filters through scoped builders when a key
alone does not express the caller's authorization.

## Incremental generation

The unit of incrementality is a file, decided by byte comparison against the render, with
`manifest.json` recording what was written and which inputs produced it:

* a file whose bytes already match is not rewritten, so a build does not dirty the tree or invalidate
  a compiler cache it was not asked to touch;
* a file this generator wrote and no longer renders is deleted, unless `--no-prune` says otherwise;
* a file this generator never wrote is reported as `foreign_output` and left alone;
* a manifest from another contract, or one that cannot be parsed, rewrites the manifest and reports
  the group as drifted, but still does not rewrite identical bytes;
* output carries no timestamps. Repository-relative inputs keep generated headers portable across
  checkouts.

## Diagnostics

Every code the tool can raise has a documented remedy, `explain` prints it, and a diagnostic that has
nothing more specific to say reuses it in its own `hint:` line:

```sh
blood run bf_gen.main -- explain            # every code, one per line
blood run bf_gen.main -- explain unknown_coumn   # exit 3, with the nearest real codes
```

Positioned diagnostics quote the offending word inside the query's own SQL text, and entry-level ones
name the file and the field. In a `.sql` input an annotation mistake is quoted at its own line of the
file, while a complaint about the statement text is still quoted inside that statement, as it is for a
JSON entry. A call site that names the actual scope, alias or slot keeps that hint
instead of the general one, so a diagnostic never prints two competing remedies. A broken input stops its
group before anything is written rather than emitting half a namespace, and the other groups of a `--config`
still get their turn, so one bad file reports itself instead of hiding whatever the next namespace also needs.
The diagnostic remedies live in `src/diagnostics.blood`.

## Testing

```sh
blood test features/generate-queries/codegen/tool
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json --check
blood test features/generate-queries/codegen
features/generate-queries/codegen/negative/negative.sh
```

The native tests cover SQL scanning, type mapping, compilation and emission for a new schema,
positioned diagnostics, and incremental output in an in-memory filesystem. `src/generator_tests.blood`
drives the whole path from inputs to files, and `src/infer_tests.blood` asserts read inference on the
compiled projections only: join widening, `CASE`, `COALESCE`, arithmetic, literals, casts, windows and
the arm rules for `WITH RECURSIVE` and set operations, including the shapes each rule deliberately
refuses.
The column tests cover the
key import, which columns earn a wrapper and which stay scalar, how far that wrapper reaches into a
generated model, row and binder, and the refusals above;
`blood test features/generate-queries/codegen` then compiles and runs the committed output under
`gen/`, so the emitted module is checked as code rather than as text.
`negative/negative.sh` builds a throwaway workspace around `bf_codegen_negative` and stages each case in
`negative/cases/` into its `src/`, asserting `blood check` refuses it with the diagnostic in the case's
`// expect:` header and that the baseline is green again afterwards. That is the only place a mistake the
wrappers are supposed to prevent can be proved unrepresentable, so it is not a package of this workspace:
nothing under `features/generate-queries/codegen` may hold a file that does not compile.

Run `make native` for the Blood package tests. Run `make codegen` for the
offline suite, output comparison and [live query probe](../../../../examples/generated/main.blood).
The probe sends the generated SQL and bound email to both native engines
and passes the returned cells through the generated row decoder.

## SQL coverage

The generator accepts static SELECT, INSERT VALUES, UPDATE and DELETE statements,
including supported ON CONFLICT and RETURNING clauses. UPDATE and DELETE require a `WHERE` that can
still exclude a row. A filter the literals already fix — `WHERE true`, `WHERE NOT false`, `WHERE 1 = 1`,
`WHERE 2 > 1`, `WHERE 'a' = 'a'` — matches every row, so it is refused as `tautological_filter` and the
entry's `"all_rows": true` is the only way to bake it; the same grant covers a write with no `WHERE`.
A tautology inside one `OR` branch counts, one conjunct of an `AND` does not: `id = $1 AND 1 = 1` stays a
scoped write. A required integer compared to itself (`id = id`) also fails this check. A nullable
column can exclude NULL rows, so its self-comparison remains valid. A `"all_rows"` on a SELECT or INSERT
is `unused_all_rows`, and a non-boolean value is `bad_all_rows`.
See [typed SQL workflows](../../../../docs/typed-workflows.md) for optional PostgreSQL
verification, native decoders, and write models. Decimal, timestamp, UUID and JSON fields use textual
Blood representations, with the logical SQL type preserved in metadata. Type mappings live in
`src/compile/types.blood`.

Read inference lives in `src/compile/` and settles a projection's Blood type and nullability from the
declared schema. `compile.blood` walks FROM and JOIN scope, `derived.blood` types derived tables and
CTEs, `inference/recursive.blood` reads a `WITH` entry's arms, `inference/literals.blood` the shapes a
statement types for itself, and `inference/expressions.blood` the shapes below. Anything
they decline falls back to the query's own `columns` entry, which stays the escape hatch.

- **Joins.** `LEFT` loosens the new alias, `RIGHT` loosens every alias before it and `FULL` loosens
  both, so a column of an outer-joined alias is `Option<_>` without being declared, and `SELECT *`
  reads the same widening. `CROSS` and `INNER` loosen nothing. Only `NATURAL` reports
  `unsupported_join`: it pairs columns the tool cannot see.
- **Literals and casts.** A cast names its own result type, so `CAST(expr AS t)` and `expr::t` settle on
  `t` — including `numeric(10, 2)` and `varchar(4)` — and keep the nullability of the value they wrap,
  which is why `CAST(NULL AS bigint)` is a nullable `i64`. A literal typed by its own spelling follows
  the same rule: `'pending'` is text and `DATE '2020-01-01'`, `TIMESTAMP '…'` or `TIMESTAMPTZ '…'` is
  that temporal shape. A whole number past the largest `int4` has no narrower type it could land on, so
  `3000000000` — and `p.id + 3000000000` — is a `bigint` rather than the narrower side. `NULL`, `TRUE`
  and `FALSE` are read as literals, never as column names.
- **Text functions.** Single-argument `lower`, `upper`, `trim`, `ltrim`, `rtrim` and
  three-argument `replace` infer text from typed text inputs. A nullable input makes
  the result nullable. Other arities and implicit conversions require declarations.
- **Expressions.** `NULLIF` makes its first operand nullable when the comparison preserves the
  inferred type. Nested expressions can supply the operands of other calls. For unary minus,
  PostgreSQL preserves integer widths and MySQL widens to BIGINT. Declare narrower inputs
  explicitly where the engines differ, including the literal `-2147483648`.
  `COALESCE` stops being nullable at its first argument that cannot be NULL, `CASE`
  unifies its `THEN`/`ELSE` arms and gains the NULL an absent `ELSE` yields, and `+ - *` widen inside
  one numeric family while propagating NULL from either side. A bare `NULL` arm supplies nullability and
  no type, so `CASE WHEN … THEN NULL ELSE p.id END` is a nullable integer. A `DISTINCT` or `ALL`
  modifier chooses rows, so `min`, `max` and `count` read the same with or without it, and
  `string_agg`/`group_concat` come back as nullable text.
- **Windows.** A rank, percentile or `count` of the partition is always present; `min`, `max`, `lag`,
  `lead` and the frame-value functions may not be. A `lag` or `lead` default covers the missing row, so
  `lag(d.owner, 1, 0)` is present unless the column itself is nullable. The frame decides which rows are
  read, not what comes back, so a named `WINDOW` and an inline `OVER (...)` type alike.
- **Set operations.** A `UNION`/`INTERSECT`/`EXCEPT` chain, including a `WITH RECURSIVE` entry, takes
  its shape from the first arm, and each later arm must project the same column count and a type the
  first can widen into; otherwise `recursive_shape_mismatch` or `recursive_type_mismatch` names the
  arm and column. A recursive entry may reference itself because its anchor is visible to the term, so a
  counter written `WITH RECURSIVE n AS (SELECT CAST(1 AS bigint) UNION ALL SELECT n + 1 …)` needs no
  declaration, while one anchored on a bare `SELECT 1` does.

For double precision inputs, grouped and windowed `sum` and `avg` produce nullable
double precision. For other widths, an outer cast can supply the type. For example,
`CAST(SUM(amount) AS bigint)` stays nullable even for a required column, while
`CAST(COUNT(*) AS bigint)` is required. A cast over an unknown function still needs a
declaration because the cast alone cannot establish nullability.

Integer `/` truncates on PostgreSQL and SQLite
but promotes to decimal on MySQL, and an operand pair with nothing typed on either side — two literals,
or a number beside text — has no single result, so all of those stay declared columns. So does a literal
whose width the engines disagree on: PostgreSQL reads `1` as `integer` where MySQL reads `bigint` and
SQLite answers with one integer type that holds either, so `1`, `1.5`, `true` and `NULL` stay declared.
A cast target this tool has no Blood shape for — `interval`, `time`, an array — declines the whole cast
rather than guessing a shape for it.
