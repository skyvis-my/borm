# Snapshots

`bf_snapshots` reads native Borm snapshots and Drizzle Kit migration histories.
It produces canonical JSON using the Blood standard library. Its file APIs require
`std.sys.Fs`.

```blood
let canonical = bf_snapshots.load("features/inspect-schema/snapshots/fixtures/drizzle/pg-v7-features")?
let checksum = bf_snapshots.digest(canonical)
let history = bf_snapshots.load_migrations("features/inspect-schema/snapshots/fixtures/drizzle/pg-v7-chain")?
for entry in history.entries {
    let migration_sql = bf_snapshots.sql(entry)?
}
```

## Public API

| Call | Result |
| --- | --- |
| `load(path)` | Canonical JSON for a snapshot, a journal, or the latest state of a migration folder. |
| `loads(text)` | Parse and canonicalize a native snapshot or a Drizzle base document. |
| `loads_with_parent(text, rows)` | Replay a Drizzle diff against materialized parent entity rows. |
| `dump(text, path)` | Validate the input and write two-space-indented canonical JSON with a final newline. |
| `load_migrations(path)` | Migration entries in replay order, their SQL paths and provenance, and series warnings. |
| `latest(series)` / `sql(entry)` | The latest canonical snapshot or the SQL for an entry when present. |
| `format_of(text)` / `digest(canonical)` | Document layout or SHA-256 of the canonical bytes. |
| `entity_key` / `split_entity_key` / `apply_deltas` / `merge_states` / `snapshot_rows` | Helpers for Drizzle entity rows. |

`Error.code` identifies the failure and `message(error)` includes the source path when known.
The codes are `malformed_snapshot`, `unsupported_version`, `unsupported_dialect`,
`duplicate_entity`, `invalid_reference`, `chain_error`, `delta_requires_parent`, and
`format_conflict`.

## Canonical format

`format` is `"borm.snapshot"`, `formatVersion` is `1`. The writer emits sections and fields in the order below.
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
| — `columns` | `name, type, nullable, default` + `typeSchema, dimensions, collation, collationSchema, autoincrement, isUnique, uniqueName, nullsNotDistinct, generated{kind,as}, identity{...}` when set | declaration order, never sorted |
| — `primaryKey` | `columns, name, explicit` | `columns` in key order |
| — `indexes` | `name, columns, unique` + `where, method, concurrently, with{fillfactor}` when set | by `name` |
| —— index `columns` | `expression, isExpression, ascending, nullsFirst` + `opclass` when set | index order |
| — `foreignKeys` | `name, columns, referencedTable, referencedColumns, onDelete, onUpdate, referencedSchema` | by `name` |
| — `uniqueConstraints` | `name, columns, nullsNotDistinct` | by `name` |
| — `checkConstraints` | `name, value` | by `name` |
| `views` | `name, schema, definition, materialized, isExisting, columns, with, using, tablespace, withNoData` | `(schema, name)` |
| `sequences` | `name, schema` + `startWith, incrementBy, minValue, maxValue, cacheSize, cycle` when set | `(schema, name)` |
| `roles` | `name, superuser, createDb, createRole, inherit, canLogin, replication, bypassRls, connLimit, password, validUntil` | by `name` |
| `policies` | `name, schema, table, as, for, roles, using, withCheck` | `(schema, name)` |
| `renames` | `kind, from, to` | `(kind, from, to)` |

Unordered entity collections sort by identity. Freeform objects, including those in defaults,
identity options, and `with` options, sort their keys recursively. Arrays keep their declaration
order. The digest covers the canonical bytes. A migration entry records source metadata in
`provenance`, outside its canonical schema JSON.

## Reading Drizzle Kit

| | 0.x | 1.x |
| --- | --- | --- |
| Layout | `meta/_journal.json` + `meta/NNNN_snapshot.json` + `NNNN_tag.sql` | `<YYYYMMDDHHMMSS_tag>/snapshot.json` + `migration.sql` |
| Document | nested maps: `tables → columns → indexes …` | flat `ddl` rows, each with an `entityType` |
| Later migrations | full state again | `type: "diff"` with `deltas` |
| Link | `prevId` (one) | `prevIds` (one or more) |
| `version` | `1`–`7` postgresql, `3`–`6` sqlite, `1`–`5` mysql | SQLite `7`, PostgreSQL `8`, `9`, `10` |
| Postgres spelled | `"pg"` (older) or `"postgresql"` | `"postgres"` |

`load` identifies the layout from the document structure. It reports `format_conflict` for
unrecognized format declarations and `malformed_snapshot` for unrecognized document structures.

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

Index identity is the schema and index name. The `table` field assigns an index to its table.
Migration provenance counts `privileges`, `procedures`, and `defaults` rows in `skipped`.

### Deltas

`apply_deltas` replays `create` / `alter` / `delete` / `rename` onto a row list keyed by identity.
An `alter` or `rename` preserves the row's position. A `create` appends a row.
Replay reports `duplicate_entity` for duplicate input identities or a change that
would overwrite another row. For squashed migrations, `merge_states` visits
parents in `prevIds` order and keeps each row's first position. Conflicting
versions of the same row produce a `duplicate_entity` error.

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
  schema. Use `loads_with_parent` to materialize an individual diff from supplied parent rows.

## Inference

| Rule | Evidence |
| --- | --- |
| A single-column 0.x primary key comes from the column's `primaryKey: true` flag; composite keys from `compositePrimaryKeys`. `nameExplicit` decides `PrimaryKey.explicit`, which is `False` when the field is absent. | `pg-v7-pair` (`parts_id_widget_id_pk`, inferred) vs `mysql-v5` (`users_id`, explicit) |
| Sequence bounds arrive as strings in both generations — `increment`/`cache` in 0.x, `incrementBy`/`cacheSize` in 1.x — and are stored as numbers. | `pg-v7-features`, `v10-entities-chain` |
| A table's schema comes from its map key when the row leaves `schema` empty (`""` → `public`). | `v10-entities-chain` (`public.orgs`) |
| `serial`/`bigserial`/`smallserial` is a Postgres type that implies autoincrement; `autoincrement` itself is a MySQL field. | `pg-v7-features`, `mysql-v5` |
| A numeric column type turns a string default into a number (`"7"` → `7`); other types keep the literal. | `v10-entities-chain` (`logins`, `score`) |
| `enum` columns resolve to the enum's `schema` and unqualified type name; a schema-qualified type keeps `typeSchema`. | `v10-entities-chain` (`role`, `state`) |
| Renames are reported from 0.x `_meta` maps or 1.x `"a.b->c.d"` strings. A rename string with anything but one arrow, or mismatched arity, is malformed. | `pg-v6-rename`, `v8-entities-chain` |
| `turso` and `d1` normalize to `sqlite`; `pg`/`postgres` to `postgresql`; an unrecognized value reports `unsupported_dialect`. | `sqlite-v6`, `pg-v7-*` |
| A native document may arrive in the introspection model's spelling: an empty table `schema` becomes `null`, a check's `definition` becomes `value`, and a generated column's `mode`/`expression` become `kind`/`as`. | `fixtures/native/mysql.snapshot.json`, `bf_introspect` models read by `borm pull` |
| A column's `collation` carries through, with `collationSchema` only when the reference is qualified. A null or empty `collation` drops both keys, so a pulled column without an explicit collation canonicalizes like one that never declared the field. | `bf_introspect` PostgreSQL models read by `borm pull` |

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
| 1.x entities | 7 | sqlite | [Kit RC notices fixture](../../../tests/fixtures/upstream/rc/sqlite), base snapshot only |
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
  JSON.
* Cross-generation canonical digests can differ when Kit emits different schema metadata.

## Tests

```sh
blood test -k bf_snapshots
```

Tests verify byte-for-byte native serialization, the canonical digest of each migration in
the compatibility fixture matrix, journal metadata and chain links, delta replay, and diagnostics
for invalid fixtures. [Fixture documentation](fixtures/README.md) lists the source layouts and
the regeneration command.
