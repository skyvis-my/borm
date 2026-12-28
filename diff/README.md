# `diff` — offline schema comparison and migration planning

PLAN.md scope 13: schema comparison, rename disambiguation, dependency ordering,
destructive changes, expand/contract and SQLite rebuilds.

Pure standard library. Nothing in this package imports a database driver, opens a
network connection, or reads anything outside the arguments it is given. The only
`sqlite3` use is `diff.sqlite.connect` / `apply_plan`, which exist so a caller (and the
tests) can execute a plan against a disposable file.

## Entry point

```python
import diff

for change in diff.plan(before, after, renames={"tables": {"user": "users"}}):
    print("!" if change["destructive"] else " ", change["sql"], "--", change["reason"])
```

`before` and `after` are the same document: a JSON string, a parsed dict, or a
`diff.schema.Schema`. The shape — columns, `primaryKey`, `indexes`, `foreignKeys`, plus
the tolerant aliases (`notNull`, `autoIncrement`, column-level `references`, Drizzle
journal spelling) — is documented in `diff/schema.py`. A structurally wrong document
raises `diff.SchemaError` with a JSON-path style location; a wrong `renames` raises
`diff.RenameError`.

`plan()` returns one dict per executable statement, in the order they must run:

| key | meaning |
| --- | --- |
| `sql` | one statement, no trailing semicolon, ready for `execute()` |
| `destructive` | can lose stored data or remove an enforced guarantee that cannot be recovered afterwards |
| `reason` | why the statement is needed and what it does to existing rows |
| `phase` | `pre`, `expand`, `backfill`, `contract`, `post` |
| `kind` | machine-readable operation, for gating and grouping |
| `table` | the table the statement touches |

Other public functions: `diff()` (same, but `Change` objects), `suggest_renames()`,
`to_sql()` (a runnable script with `--> statement-breakpoint` separators), `summary()`,
`parse_schema()`, `connect()`, `apply_plan()`.

Keyword options: `expand_contract=True` reshapes a PostgreSQL plan into the two-release
shape, and `min_sqlite_version=(3, 25)` stops the planner from relying on `DROP COLUMN`
or `RENAME COLUMN` that an older server lacks.

## Ordering

Phases are the ordering contract, and they make the plan safe to run top to bottom:

1. `pre` — SQLite pragmas, which are transaction-scoped no-ops and so must precede `BEGIN`.
2. `expand` — everything additive: new tables, new columns, `ALTER TABLE ... RENAME`.
   Renames run before anything that reads the new names.
3. `backfill` — data movement: the shadow-column copy used by `expand_contract`.
4. `contract` — the work that can lose something: type changes, `DROP COLUMN`,
   dropped keys, dropped tables, SQLite rebuilds.
5. `post` — re-validation and re-enforcement: indexes, foreign keys returning,
   `PRAGMA foreign_key_check`.

The sort is stable, so one table's statements stay grouped exactly as emitted while the
phases still pull pre/post into place.

Table-level dependency order comes from `diff/dependency.py`: a table is created after
the tables it references. A cycle cannot be ordered, so the key that closes it is
deferred to a `post` `add_foreign_key` and the tables are created without it — a plan
never fails just because the schema has a cycle.

## Destructive

`destructive` is deliberately narrow. It flags losing *data* or losing an *enforcement*
that cannot be put back by a later statement in the same plan:

- dropping a table or a column (including a SQLite rebuild that cannot carry a column forward);
- narrowing a type, or converting between type classes (`varchar(50)` → `varchar(20)`, `text` → `integer`);
- dropping a primary key, a unique index, or a foreign key;
- a column stopping auto-incrementing (the sequence goes with it);
- `SET NOT NULL` is **not** destructive: it can only fail, never silently drop a value.

An entire SQLite rebuild group is flagged together — `CREATE TABLE new_t` is harmless on
its own, but the group is what loses the data, and splitting the flag would hide it.

`summary()` counts them; a CLI can refuse, or require a `--accept-destructive` gate,
from the plan alone.

## Rename disambiguation

A drop and an add of the same type are indistinguishable from a rename, and guessing
wrong silently deletes data. So the tool asks instead of guessing:

```python
diff.plan(before, after)                                  # no rename: drop + add, both destructive
diff.suggest_renames(before, after)                        # ranked candidates, never applied
diff.plan(before, after, renames="auto")                   # only confident, unambiguous inference
diff.plan(before, after, renames={"columns": {"user": {"mail": "email"}}})
```

`suggest_renames` scores candidates on type, nullability, default, key membership and
name distance, and marks a pairing `ambiguous` rather than choosing when two candidates
score within the decision margin. Applying a rename moves the data instead of deleting
it, so the plan's destructive flags change with it.

A rename has one non-obvious consequence in PostgreSQL: constraint and index *names* do
not follow the renamed object, so the emitted plan carries
`ALTER TABLE ... RENAME CONSTRAINT "users_pkey" TO "account_pkey"` to keep the physical
names in step with the schema. Every later statement addresses a constraint by the name
the server actually holds — the pre-rename spelling for a drop, the final spelling for an
add — which is why the names in a plan look stale until you notice they are correct.

## PostgreSQL

- A column rewrite (`SET DATA TYPE`) and a `DROP COLUMN` both fail while a foreign key
  names the column from either side. The planner scans the whole schema first, detaches
  every blocked key in `contract`, then runs the column work, then re-adds the keys in
  `post`. Renames need no detaching — PostgreSQL follows them into the definitions.
- `serial` is a pseudo-type, never emitted in `SET DATA TYPE`; identity is created as
  sequence + `nextval` default + `OWNED BY` + a `setval` that skips past existing rows.
  Stopping identity looks the sequence name up with `pg_get_serial_sequence` instead of
  guessing it, because a table rename leaves the sequence under its old name.
- Statements are valid on their own except the identity-sequence group, which is ordered
  deliberately. `to_sql()` appends the semicolons; `DO $$ ... $$` blocks stay whole.

## SQLite

SQLite cannot alter a column or add/remove a table-level key, so anything non-trivial
becomes a copy-first rebuild: `PRAGMA foreign_keys = OFF`, create `new_<t>` with the after
definition, `INSERT INTO new_<t> (...) SELECT ... FROM <t>` mapping renamed columns,
`DROP TABLE`, `RENAME TO`, recreate the indexes, `PRAGMA foreign_key_check`. The rebuild
carries keys in its table body, so unlike PostgreSQL it emits no detach statements — but a
rebuild whose new definition stops enforcing a primary key or foreign key flags the whole
group destructive and says which keys stop being enforced.

`ADD COLUMN`, `DROP COLUMN` and `RENAME COLUMN` are used natively when they are safe:
`DROP COLUMN` needs 3.35+ *and* no key, index or constraint standing on the column;
`RENAME COLUMN` needs 3.25+. `min_sqlite_version` forces the rebuild path instead.

`apply_plan()` runs a plan against a real connection the way a migrator must: pragmas
outside the transaction, everything else inside one `BEGIN IMMEDIATE`, rolling back as a
unit if a statement fails.

## Tests

Run `make schema-diff` from the repository root for the full suite. The tests
execute SQLite rebuilds on temporary files and use `psql` to apply PostgreSQL
plans inside disposable schemas. Run `make pg-matrix` for the live cases on
PostgreSQL 17, 18 and 19. The matrix also compares the generated catalog
against [introspection](../introspect/README.md) in both directions.

Use `python3 -m unittest discover -t . -s diff` for the offline subset with
`BLOODFLOW_TEST_DSN` unset. This skips the eight PostgreSQL execution tests.

## Not covered here

- Views, triggers, sequences, roles, comments and partitions are not diffed. Enum and
  domain types are carried through as declared text, not modelled as values.
- No introspection: `before` must come from scope 15 (or a hand-written document). The
  tests' own read-back is minimal on purpose.
- The tool never invents values. A new required column without a default is added as NULL
  with a `backfill` warning in the reason, and the `SET NOT NULL` that follows will fail on
  a non-empty table — in one transaction, so nothing half-applies.
- `expand_contract` only reshapes PostgreSQL plans; SQLite already splits rebuilds.
- A primary key drop that stands on a column being retyped is not ordered around the
  retype; PostgreSQL refuses that combination and the plan does too.
- Constraint names are assumed to be the ones this tool would have generated. A database
  migrated by something else may hold different names, and a drop will miss.
- Lock avoidance, `CONCURRENTLY`, and transaction policy belong to scope 14 (runner);
  this package only produces the statements and their order.
