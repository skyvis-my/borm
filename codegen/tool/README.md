# codegen/tool

The build-time half of Bloodflow's code generation. It reads JSON descriptions of tables and queries,
compiles each statement against those descriptions only — no database, no reflection — and writes
native Blood: model types, SQL with the placeholder markers baked for each dialect, a specialized
binder, a specialized row decoder, and offline metadata.

Python here is a build tool. It uses the standard library only and is not needed at run time, so a
released program carries no interpreter, no schema cache, and no query planner.

## Running it

All commands run from the repository root.

```sh
python3 codegen/tool/gen.py generate --config codegen/fixtures/codegen.json
python3 codegen/tool/gen.py generate --config codegen/fixtures/codegen.json --check
python3 codegen/tool/gen.py explain unknown_column
```

`--check` renders everything, writes nothing, and exits nonzero if the committed output no longer
matches its inputs; that is the CI gate. One group can also be built without a config file:

```sh
python3 codegen/tool/gen.py generate --group blog \
    --tables codegen/fixtures/blog.tables.json \
    --queries codegen/fixtures/blog.queries.json --out codegen/gen/blog
```

| Flag | Effect |
| --- | --- |
| `--check` | report drift, write nothing, exit 2 if there is any |
| `--print NAME` | render one file (`models`, `metadata`, or a query name) to stdout and stop |
| `--no-prune` | keep outputs this generator no longer produces |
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

One directory per group, one namespace per directory (`bloodflow_codegen.gen.<group>`):

| File | Contents |
| --- | --- |
| `models.blood` | one struct per table, plus `table_meta()` for each |
| `q_<query>.blood` | row struct, both baked `StaticQuery` constants, `bind_<query>()`, `decode_<query>()`, `<query>_meta()` |
| `metadata.blood` | `schema_meta()` — the whole group, self-describing |
| `manifest.json` | digests of the above, and of the inputs that produced them |

Names are sanitized into legal Blood identifiers (`type` becomes `type_`) and the `name` a driver
sees stays exactly as declared, so a rename never changes what the database returns. Two inputs that
sanitize onto one name are a `name_collision` error, not a silent overwrite.

Every generated struct derives `Eq` and `Show`, and `Copy` too when all of its fields are fixed-width
scalars (`i64`, `bool`, `f64`, nullable or not). A row that carries text owns heap buffers, and
calling that copyable would hide an allocation behind an assignment, so the two cases are emitted
from one rule and `test_output.py` fails if a committed file ever disagrees with it.

Both marker forms are written from one input: `$1` for postgres, `?1` for sqlite, numbered from 1 up to
the declared parameter count with no gap and no zero. A parameter may be used twice or named out of
order (`BETWEEN $2 AND $1`), and a bare `?` takes the next slot; the binder still fills the slots in
declaration order. Strings, quoted identifiers, comments and dollar-quoted bodies are masked before
markers are found, so `'$1'` stays text.

## Incremental generation

The unit of incrementality is a file, decided by byte comparison against the render, with
`manifest.json` recording what was written and which inputs produced it:

* a file whose bytes already match is not rewritten, so a build does not dirty the tree or invalidate
  a compiler cache it was not asked to touch;
* a file this generator wrote and no longer renders is deleted, unless `--no-prune` says otherwise;
* a file this generator never wrote is reported as `foreign_output` and left alone;
* a manifest from another contract, or one that cannot be parsed, rewrites the manifest and reports
  the group as drifted, but still does not rewrite identical bytes;
* output carries no timestamps and no absolute paths, so a regeneration is byte-for-byte reproducible
  and `--check` is meaningful in CI.

## Diagnostics

Every code the tool can raise has a documented remedy, and `explain` prints it:

```sh
python3 codegen/tool/gen.py explain            # every code, one per line
python3 codegen/tool/gen.py explain unknown_coumn   # exit 3, with the nearest real codes
```

Positioned diagnostics quote the offending word inside the query's own SQL text, and entry-level ones
name the file and the field. A broken input stops its group before anything is written rather than
emitting half a namespace, and the other groups of a `--config` still get their turn, so one bad file
reports itself instead of hiding whatever the next namespace also needs.
`tool/tests/test_codes.py` fails the build if a code is raised without
being documented, or documented without ever being raised.

## Testing

```sh
python3 -m unittest discover -s codegen/tool/tests -t codegen/tool/tests
```

| File | Holds |
| --- | --- |
| `test_scanners.py` | masking, marker finding, slot numbering, tokenizing |
| `test_types.py` | declared type names to logical types to Blood shapes |
| `test_compile.py` | the JSON entry forms, and what each rejected or loosened query reports, and where |
| `test_incremental.py` | plan/apply decisions and the command line contract |
| `test_output.py` | the committed `gen/` tree, read back |

Run `make native` for the Blood package tests. Run `make codegen` for the
offline suite, output comparison and [live query probe](../../examples/generated/main.blood).
The probe sends the generated SQL and bound email to both native engines
and passes the returned cells through the generated row decoder.

## Not here

Scope 6 is static compilation and generation. Mutations are scope 4, expression typing and identifier
quoting are scope 2, and the exact representations for decimals, timestamps, uuid and json — plus
arrays — belong to scope 8 (`codecs`); until then those columns are carried as `str` and the shapes
are declared in `sqltypes.py` in one place. `FULL` and `NATURAL` joins, and columns read through a
CTE or a derived table, are refused rather than guessed, because guessing is what a build step must
not do silently. The generator itself opens no database connections.
