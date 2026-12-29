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
| `--print NAME` | render one file (`models`, `metadata`, or a query name) to stdout and stop |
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

## Output

Each output group uses one namespace (`borm_codegen.gen.<group>`). Set
`"query_subdirs": true` in a group config to place query files under
`queries/<initial>/`. The default is a flat output group.

| File | Contents |
| --- | --- |
| `models.blood` | one struct per table, plus `table_meta()` for each |
| `q_<query>.blood` | row struct, both baked `StaticQuery` constants, `bind_<query>()`, `decode_<query>()`, `<query>_meta()` |
| `mysql.blood` | optional MySQL SQL text, binders, column checks and row decoders |
| `pg_codecs.blood` | optional native `Pg<Row>` structs and the cell-based `decode_pg_<query>` readers |
| `pg_wire.blood` | optional `decode_pg_wire_<query>` readers that fill those rows straight from a `DataRow` |
| `metadata.blood` | `schema_meta()` — the whole group, self-describing |
| `manifest.json` | digests of the above, and of the inputs that produced them |

Names are sanitized into legal Blood identifiers (`type` becomes `type_`) and the `name` a driver
sees stays exactly as declared, so a rename never changes what the database returns. Two inputs that
sanitize onto one name are a `name_collision` error, not a silent overwrite.

Every generated struct derives `Eq` and `Show`, and `Copy` too when all of its fields are fixed-width
scalars (`i64`, `bool`, `f64`, nullable or not). A row that carries text owns heap buffers, and
calling that copyable would hide an allocation behind an assignment. Models and query rows both
use the same rule.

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

Every code the tool can raise has a documented remedy, and `explain` prints it:

```sh
blood run bf_gen.main -- explain            # every code, one per line
blood run bf_gen.main -- explain unknown_coumn   # exit 3, with the nearest real codes
```

Positioned diagnostics quote the offending word inside the query's own SQL text, and entry-level ones
name the file and the field. A broken input stops its group before anything is written rather than
emitting half a namespace, and the other groups of a `--config` still get their turn, so one bad file
reports itself instead of hiding whatever the next namespace also needs.
The diagnostic remedies live in `src/diagnostics.blood`.

## Testing

```sh
blood test features/generate-queries/codegen/tool
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json --check
```

The native tests cover SQL scanning, type mapping, compilation and emission for a new schema,
positioned diagnostics, and incremental output in an in-memory filesystem.

Run `make native` for the Blood package tests. Run `make codegen` for the
offline suite, output comparison and [live query probe](../../../../examples/generated/main.blood).
The probe sends the generated SQL and bound email to both native engines
and passes the returned cells through the generated row decoder.

## SQL coverage

The generator accepts static SELECT, INSERT VALUES, UPDATE and DELETE statements,
including supported ON CONFLICT and RETURNING clauses. UPDATE and DELETE require WHERE.
It infers simple derived tables, CTEs and common aggregates. Declare unresolved expressions
explicitly. See [typed SQL workflows](../../../../docs/typed-workflows.md) for optional PostgreSQL
verification, native decoders, and write models. FULL and NATURAL joins report
`unsupported_join`. Decimal, timestamp, UUID and JSON fields use textual Blood representations,
with the logical SQL type preserved in metadata. Type mappings live in `src/types.blood`.
