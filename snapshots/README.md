# snapshots

Deterministic schema snapshots, and import of Drizzle Kit's own snapshot files. Plan scope 12.

Python standard library only. No network, no database, no third-party package — the tests run
with `python3 -m unittest` and read nothing outside this directory.

```python
import snapshots

schema = snapshots.load("snapshots/fixtures/drizzle/pg-v7-features/meta/0000_snapshot.json")
print(snapshots.dumps(schema))          # canonical JSON text
print(snapshots.digest(schema))         # sha256 of those bytes

series = snapshots.load_migrations("snapshots/fixtures/drizzle/pg-v7-chain")
for entry in series:
    print(entry.tag, entry.sql_path)
```

## Public API

| Call | Meaning |
| --- | --- |
| `load(path)` | One snapshot document, a `_journal.json`, or a migration folder (its latest state). |
| `loads(text)` | Canonical JSON text. Drizzle formats are rejected here — use `load` for files. |
| `dumps(schema)` / `dumps_bytes` / `dump(schema, path)` | Canonical serialization. `indent=2` by default, `indent=0` for compact bytes. |
| `load_migrations(path)` | The whole series as a `MigrationSeries` (entries, warnings, dialect). |
| `to_dict` / `from_dict` / `format_of` / `digest` | The pieces the above are built from. |
| `from_drizzle`, `entity_key`, `split_entity_key`, `apply_deltas`, `merge_states`, `snapshot_rows` | Drizzle-side primitives, exported because scope 13 (diff) needs them. |

Every failure is a `SnapshotError` subclass with a stable `code`, and any error reached through
`load()` names the file it came from:

```
snapshots/fixtures/invalid/fk-arity-mismatch.json: table 'posts': foreign key 'posts_ab_fk'
    maps 2 column(s) onto 1 [foreignKey] at 'referencedColumns'
```

`[foreignKey] at 'referencedColumns'` names the section and field the importer blamed; both are
`None` when the document has nothing specific to point at.

Codes: `malformed_snapshot`, `unsupported_version`, `unsupported_dialect`, `duplicate_entity`,
`invalid_reference`, `chain_error`, `delta_requires_parent`, `format_conflict`.

## Canonical format

`format` is `"bloodflow.snapshot"`, `formatVersion` is `1`. Output order is fixed and is *not*
`sort_keys`: sections come first-to-last as below, keys within each object in the listed order.
Fields below `+` are optional and are omitted when unset — except `nullable` and `default`, which
are always written for a column, `null` included, so a missing default cannot be confused with an
unparsed document.

```
format, formatVersion, dialect, id, prevIds,
schemas, enums, tables, views, sequences, roles, policies, renames
```

| Section | Keys | Order within the document |
| --- | --- | --- |
| `schemas` | plain strings | sorted |
| `enums` | `name, schema, values` | `(schema, name)`; `values` keep declaration order |
| `tables` | `name, schema, columns, primaryKey, indexes, foreignKeys, uniqueConstraints, checkConstraints, isRLSEnabled` | `(schema, name)` |
| — `columns` | `name, type, nullable, default` + `typeSchema, dimensions, autoincrement, isUnique, uniqueName, nullsNotDistinct, generated{kind,as}, identity{...}` when set | declaration order, never sorted |
| — `primaryKey` | `columns, name, explicit` | `columns` in key order |
| — `indexes` | `name, columns, unique` + `where, method, concurrently, with{fillfactor}` when set | by `name` |
| —— index `columns` | `expression, isExpression, ascending, nullsFirst` + `opclass` when set | index order |
| — `foreignKeys` | `name, columns, referencedTable, referencedColumns, onDelete, onUpdate, referencedSchema` | by `name` |
| — `uniqueConstraints` | `name, columns, nullsNotDistinct` | by `name` |
| — `checkConstraints` | `name, value` | by `name` |
| `views` | `name, schema, definition, materialized, isExisting, columns, with, using, tablespace, withNoData` | `(schema, name)` |
| `sequences` | `name, schema` + `startWith, incrementBy, minValue, maxValue, cacheSize, cycle` when set | `(schema, name)` |
| `roles` | `name, createDb, createRole, inherit, superuser, canLogin, replication, bypassRls, connLimit, password, validUntil` | by `name` |
| `policies` | `name, schema, table, as, for, roles, using, withCheck` | `(schema, name)` |
| `renames` | `kind, from, to` | `(kind, from, to)` |

Determinism rules:

* Two `Schema` objects agree exactly when `digest()` agrees; the digest is sha256 over the
  canonical bytes, so a reordering of a sorted section cannot change it and a changed column
  cannot escape it.
* Values are kept verbatim from the source document (`"7"` stays a string unless the column type
  is numeric; `1e1` stays `1e1`). Normalizing literals is scope 13's job, not the format's.
* `Schema.provenance` records where a schema was read from and is never serialized.
* Dictionary-valued sub-objects (`identity`, `with`, `tablespace`) are emitted with sorted keys,
  because upstream writes them in whatever order the database returned.

`Column` has no primary-key flag: a column is part of the key iff `Table.primaryKey.columns`
says so. Import sets both spellings in a document to the same list or raises.

## Reading Drizzle Kit

Two file layouts, two document layouts.

| | 0.x | 1.x |
| --- | --- | --- |
| Layout | `meta/_journal.json` + `meta/NNNN_snapshot.json` + `NNNN_tag.sql` | `<YYYYMMDDHHMMSS_tag>/snapshot.json` + `migration.sql` |
| Document | nested maps: `tables → columns → indexes …` | flat `ddl` rows, each with an `entityType` |
| Later migrations | full state again | `type: "diff"` with `deltas` |
| Link | `prevId` (one) | `prevIds` (one or more) |
| `version` | `1`–`7` postgresql, `3`–`6` sqlite, `1`–`5` mysql | SQLite `7`, PostgreSQL `8`, `9`, `10` |
| Postgres spelled | `"pg"` (older) or `"postgresql"` | `"postgres"` |

`load()` distinguishes them by structure, not by extension or file name. A document that carries a
`format` field this version cannot read raises `FormatConflictError` — it claims to be canonical
without being one — and a document matching no shape at all raises `MalformedSnapshotError`.

### Entity identity

A row's identity is its `entityType` plus a compact JSON array of the fields below, joined by
`\x00` (`entity_key` / `split_entity_key`):

```
schemas(name)  tables(schema,name)  columns(schema,table,name)
pks(schema,table,name)  fks(schema,table,name)  uniques(schema,table,name)
checks(schema,table,name)  defaults(schema,table,name)
indexes(schema,name)  views(schema,name)  enums(schema,name)  sequences(schema,name)
procedures(schema,name)  roles(name)  policies(schema,table,name)
privileges(schema,table,grantor,grantee,type)
```

`indexes` has **no table** in its identity — that is upstream's choice, and the reason two tables
cannot share an index name. The importer recovers the owning table from the index's columns.

`privileges`, `procedures` and `defaults` have no canonical section yet. Rows of those types are
counted into `provenance["skipped"]` instead of being silently dropped.

### Deltas

`apply_deltas` replays `create` / `alter` / `delete` / `rename` onto a row list keyed by identity.
An `alter` or `rename` re-keys the row, which moves it to the end of its kind — so a created
column can end up after a later-altered one. That ordering is part of the canonical output
(`test_entities.Deltas.test_an_altered_row_moves_to_the_end_of_its_kind`).

`merge_states` combines several parents for a squashed migration and raises `DuplicateEntityError`
when the parents disagree on a row.

### Chain rules

`load_migrations` walks the journal (or folder names, sorted) and:

* errors when two snapshots claim the same parent, unless one is an ancestor of the other — which
  is what a 1.x squash looks like;
* errors when a snapshot's first parent is not the snapshot before it, when a dialect changes
  mid-series, when the journal's dialect disagrees with a snapshot, when an id repeats, when a
  journal entry has no snapshot file, or when one index prefix matches several SQL files;
* warns (and still loads) when timestamps do not increase, when a journal `idx` does not match its
  position, and when a snapshot merges more than one parent;
* materializes a diff against the states it has already read, so every entry yields a complete
  schema. A diff read on its own raises `DeltaRequiresParentError` unless you pass `state=`.

## Inference

Things the importer decides rather than copies, each pinned by a fixture:

| Rule | Evidence |
| --- | --- |
| A single-column 0.x primary key comes from the column's `primaryKey: true` flag; composite keys from `compositePrimaryKeys`. `nameExplicit` decides `PrimaryKey.explicit`, which is `False` when the field is absent. | `pg-v7-pair` (`parts_id_widget_id_pk`, inferred) vs `mysql-v5` (`users_id`, explicit) |
| Sequence bounds arrive as strings in both generations — `increment`/`cache` in 0.x, `incrementBy`/`cacheSize` in 1.x — and are stored as numbers. | `pg-v7-features`, `v10-entities-chain` |
| A table's schema comes from its map key when the row leaves `schema` empty (`""` → `public`). | `v10-entities-chain` (`public.orgs`) |
| `serial`/`bigserial`/`smallserial` is a Postgres type that implies autoincrement; `autoincrement` itself is a MySQL field. | `pg-v7-features`, `mysql-v5` |
| A numeric column type turns a string default into a number (`"7"` → `7`); other types keep the literal. | `v10-entities-chain` (`logins`, `score`) |
| `enum` columns resolve to the enum's `schema` and unqualified type name; a schema-qualified type keeps `typeSchema`. | `v10-entities-chain` (`role`, `state`) |
| Renames are reported from 0.x `_meta` maps or 1.x `"a.b->c.d"` strings. A rename string with anything but one arrow, or mismatched arity, is malformed. | `pg-v6-rename`, `v8-entities-chain` |
| `turso` and `d1` normalize to `sqlite`; `pg`/`postgres` to `postgresql`; anything else is `UnsupportedDialectError`. | `sqlite-v6`, `pg-v7-*` |

## Compatibility matrix

Versions were read from the files in `fixtures/`; "real" means Drizzle Kit wrote the bytes.

| Format | Versions | Dialect | Evidence |
| --- | --- | --- | --- |
| 0.x nested | postgresql 5–7 | postgresql | real Kit output (`pg-v5-features`, `pg-v6-rename`, `pg-v7-*`) |
| 0.x nested | postgresql 1–4 | postgresql | reader implemented, **no real fixture** |
| 0.x nested | sqlite 6 | sqlite | real Kit output (`sqlite-v6`) |
| 0.x nested | sqlite 3–5, mysql 1–4, postgresql 4 | — | reader implemented, **no real fixture** |
| 0.x nested | mysql 5 | mysql | real Kit output (`mysql-v5`) |
| 1.x entities | 8 | postgresql | hand-assembled from the real nested fixtures of the same database, ids kept |
| 1.x entities | 9 | postgresql | derived (real rc.6 base + `concurrently` rows) |
| 1.x entities | 10 | postgresql | real drizzle-kit 1.0.0-rc.6 output |
| 1.x entities | 7 | sqlite | [Kit RC notices fixture](../fixtures/upstream/rc/sqlite), base snapshot only |
| 1.x entities | 8–10 | sqlite / mysql | unverified |

## Known gaps

* PostgreSQL 0.x versions 1–4 and SQLite 3–5 / MySQL 1–4 are implemented from the upstream
  migration functions and have no Kit-written fixture. Treat them as unverified.
* 1.x evidence is drizzle-kit **1.0.0-rc.6** only. SQLite coverage is limited to a single base snapshot.
* `privileges`, `procedures` and `defaults` rows are counted, not modeled.
* No supported Kit ever emitted `policies`; that section rests on the hand-authored native fixture
  (`fixtures/native/full.snapshot.json`), not on Kit output.
* The Kit that wrote `pg-v7-rename` (snapshot version 7) left `_meta` empty for a rename
  migration, so the importer cannot report those renames from that file. The `pg-v6-rename`
  fixture's `_meta` map was filled in by hand to exercise the code path.
* The exact drizzle-kit releases are not recorded in this repository — the fixtures are described
  by what they contain (snapshot version, journal version, presence of `footprints`). See
  `fixtures/README.md`.
* `footprints` (rc.6) are read and ignored; they describe how a state was reached.
* There is no MySQL or D1 *export* path — this package imports upstream files and emits canonical
  JSON, it does not write Drizzle snapshots.
* Cross-generation canonical digests differ. `test_parity.py` enumerates every difference for the
  families where two generations describe one database; nothing is normalized away.

## Tests

```sh
python3 -m unittest discover -s snapshots/tests -t .      # 176 tests
```

| File | Covers |
| --- | --- |
| `test_canonical.py` | section order, key order, sorting, digest stability, native fixtures |
| `test_nested.py` | 0.x nested documents, per-dialect spellings, inference rules |
| `test_entities.py` | 1.x rows, identity keys, delta replay, parent merges |
| `test_migrations.py` | journal vs folder layout, entry metadata, chain errors, squash chains |
| `test_negatives.py` | the 43 invalid fixtures (32 documents, 11 folders), one assertion per failure mode |
| `test_parity.py` | the named difference between generations of the same database |

Fixtures are described in `fixtures/README.md`; `fixtures/make_fixtures.py` and
`fixtures/make_derived.py` regenerate the synthetic ones from the repository root.
