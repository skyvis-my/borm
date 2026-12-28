"""PostgreSQL catalog reads (PLAN.md scope 15, PostgreSQL half).

psycopg3 is optional: this module only issues ``SELECT`` statements through a
:class:`introspect._fetch.Fetch` adapter and maps positional rows, so it also
runs against a fixture executor or any other PostgreSQL driver.

The statements deliberately contain no ``%`` characters, because the psycopg3
adapter rewrites ``?`` placeholders to ``%s``.
"""

from __future__ import annotations

from typing import Iterable

from ._fetch import Fetch
from ._util import (
    DIALECT_POSTGRES,
    ORIGIN_EXPLICIT,
    ORIGIN_PRIMARY,
    ORIGIN_UNIQUE,
    as_bool,
    clean_action,
    clean_match,
    is_internal,
    sort_foreign_keys,
    sort_indexes,
    sort_tables,
)

__all__ = [
    "read",
    "TABLE_SQL",
    "COLUMN_SQL",
    "SEQUENCE_SQL",
    "INDEX_SQL",
    "FOREIGN_KEY_SQL",
    "CHECK_SQL",
    "SYSTEM_SCHEMAS",
]

#: Schemas that are never part of an application schema. ``pg_`` prefixes
#: (pg_catalog, pg_toast, pg_temp_N) are filtered with a regular expression so
#: that no ``%`` wildcard appears in the SQL text.
SYSTEM_SCHEMAS = ("information_schema",)

_SCHEMA_FILTER = "{sch} !~ '^pg_' AND {sch} <> 'information_schema'"

_ACTION_CASE = """CASE {col}
         WHEN 'a' THEN 'NO ACTION'
         WHEN 'r' THEN 'RESTRICT'
         WHEN 'c' THEN 'CASCADE'
         WHEN 'n' THEN 'SET NULL'
         WHEN 'd' THEN 'SET DEFAULT'
         ELSE 'NO ACTION'
       END"""

_TABLE_SQL_HEAD = """SELECT n.nspname AS table_schema, c.relname AS table_name, c.relkind
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p') AND """ + _SCHEMA_FILTER.format(sch="n.nspname")

TABLE_SQL = _TABLE_SQL_HEAD + "\nORDER BY n.nspname, c.relname"

COLUMN_SQL = """SELECT n.nspname AS table_schema, c.relname AS table_name, a.attname AS column_name,
       format_type(a.atttypid, a.atttypmod),
       NOT a.attnotnull,
       pg_get_expr(d.adbin, d.adrelid),
       NULLIF(a.attidentity, ''),
       NULLIF(a.attgenerated, ''),
       a.attnum
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attnum > 0 AND NOT a.attisdropped AND {pairs} AND """ + _SCHEMA_FILTER.format(
    sch="n.nspname"
) + """
ORDER BY n.nspname, c.relname, a.attnum"""

SEQUENCE_SQL = """SELECT sn.nspname AS sequence_schema, s.relname AS sequence_name,
       q.seqstart, q.seqincrement, q.seqmin, q.seqmax, q.seqcycle, q.seqcache,
       tn.nspname AS owner_schema, tc.relname AS owner_table, ca.attname AS owner_column
FROM pg_class s
JOIN pg_namespace sn ON sn.oid = s.relnamespace
JOIN pg_sequence q ON q.seqrelid = s.oid
LEFT JOIN pg_depend dp
       ON dp.classid = 'pg_class'::regclass AND dp.objid = s.oid
      AND dp.objsubid = 0 AND dp.deptype IN ('a', 'i')
LEFT JOIN pg_class tc ON tc.oid = dp.refobjid AND dp.refclassid = 'pg_class'::regclass
LEFT JOIN pg_namespace tn ON tn.oid = tc.relnamespace
LEFT JOIN pg_attribute ca ON ca.attrelid = tc.oid AND ca.attnum = dp.refobjsubid
WHERE s.relkind = 'S' AND """ + _SCHEMA_FILTER.format(sch="sn.nspname") + """
ORDER BY sn.nspname, s.relname"""

INDEX_SQL = """SELECT tn.nspname AS table_schema, tc.relname AS table_name, ic.relname AS index_name,
       i.indisunique, i.indisprimary,
       i.indpred IS NOT NULL,
       pg_get_expr(i.indpred, i.indrelid),
       am.amname,
       ARRAY(SELECT pg_get_indexdef(i.indexrelid, k, true)
             FROM generate_series(1, i.indnkeyatts) AS k),
       con.conname, con.contype,
       pg_get_indexdef(i.indexrelid)
FROM pg_index i
JOIN pg_class ic ON ic.oid = i.indexrelid
JOIN pg_am am ON am.oid = ic.relam
JOIN pg_class tc ON tc.oid = i.indrelid
JOIN pg_namespace tn ON tn.oid = tc.relnamespace
LEFT JOIN LATERAL (
    SELECT pc.conname, pc.contype
    FROM pg_constraint pc
    WHERE pc.conindid = i.indexrelid AND pc.conrelid = i.indrelid
    LIMIT 1
) con ON TRUE
WHERE {pairs} AND """ + _SCHEMA_FILTER.format(sch="tn.nspname") + """
ORDER BY tn.nspname, tc.relname, ic.relname"""

FOREIGN_KEY_SQL = """SELECT n.nspname AS table_schema, c.relname AS table_name, con.conname AS constraint_name,
       ARRAY(SELECT a2.attname
             FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
             JOIN pg_attribute a2 ON a2.attrelid = con.conrelid AND a2.attnum = k.attnum
             ORDER BY k.ord),
       rn.nspname AS referenced_schema, rc.relname AS referenced_table,
       ARRAY(SELECT a3.attname
             FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
             JOIN pg_attribute a3 ON a3.attrelid = con.confrelid AND a3.attnum = k.attnum
             ORDER BY k.ord),
       """ + _ACTION_CASE.format(col="con.confdeltype") + """,
       """ + _ACTION_CASE.format(col="con.confupdtype") + """,
       CASE con.confmatchtype
         WHEN 's' THEN 'SIMPLE' WHEN 'f' THEN 'FULL' WHEN 'p' THEN 'PARTIAL'
         ELSE 'NONE' END,
       con.condeferrable, con.condeferred,
       pg_get_constraintdef(con.oid)
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class rc ON rc.oid = con.confrelid
JOIN pg_namespace rn ON rn.oid = rc.relnamespace
WHERE con.contype = 'f' AND {pairs} AND """ + _SCHEMA_FILTER.format(
    sch="n.nspname"
) + """
ORDER BY n.nspname, c.relname, con.conname"""

CHECK_SQL = """SELECT n.nspname AS table_schema, c.relname AS table_name, con.conname AS constraint_name,
       pg_get_constraintdef(con.oid), con.convalidated
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE con.contype = 'c' AND {pairs} AND """ + _SCHEMA_FILTER.format(
    sch="n.nspname"
) + """
ORDER BY n.nspname, c.relname, con.conname"""

_RELKIND_PARTITIONED = "p"


def _table_filter(kept: list[tuple[str, str]], schema_column: str, table_column: str) -> str:
    pairs = ", ".join("(?, ?)" for _ in kept)
    return f"({schema_column}, {table_column}) IN ({pairs})"


def _unquote_ident(value: object) -> str:
    text = "" if value is None else str(value)
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        return text[1:-1].replace('""', '"')
    return text


def _index_origin(constraint_type: object, primary: bool) -> str:
    """Origin comes from the backing constraint only.

    ``unique`` is reported separately: a bare ``CREATE UNIQUE INDEX`` has no
    constraint and therefore stays ``explicit`` in both dialects.
    """
    if primary or str(constraint_type or "") == "p":
        return ORIGIN_PRIMARY
    if str(constraint_type or "") == "u":
        return ORIGIN_UNIQUE
    return ORIGIN_EXPLICIT


def read(fetch: Fetch, *, schema: str | None = None, exclude: Iterable[str] = ()) -> dict:
    """Read the table structure of one PostgreSQL database."""
    params: tuple = ()
    if schema is None:
        table_sql = TABLE_SQL
    else:
        table_sql = f"{_TABLE_SQL_HEAD} AND n.nspname = ?\nORDER BY n.nspname, c.relname"
        params = (schema,)

    excluded = frozenset(exclude)
    rows = fetch.rows(table_sql, params)
    kept = [
        (str(row[0]), str(row[1]))
        for row in rows
        if str(row[1]) not in excluded and not is_internal(DIALECT_POSTGRES, str(row[1]))
    ]
    if not kept:
        return {"dialect": DIALECT_POSTGRES, "tables": []}

    kinds = {(str(row[0]), str(row[1])): str(row[2]) for row in rows}
    table_params: list[object] = [value for pair in kept for value in pair]
    child_pairs = _table_filter(kept, "n.nspname", "c.relname")
    index_pairs = _table_filter(kept, "tn.nspname", "tc.relname")

    columns = fetch.rows(COLUMN_SQL.replace("{pairs}", child_pairs), tuple(table_params))
    indexes = fetch.rows(INDEX_SQL.replace("{pairs}", index_pairs), tuple(table_params))
    foreign_keys = fetch.rows(
        FOREIGN_KEY_SQL.replace("{pairs}", child_pairs),
        tuple(table_params),
    )
    checks = fetch.rows(CHECK_SQL.replace("{pairs}", child_pairs), tuple(table_params))
    sequences = fetch.rows(SEQUENCE_SQL, ())
    return _assemble(kept, kinds, columns, indexes, foreign_keys, checks, sequences)


def _optional_bool(value: object) -> bool | None:
    return None if value is None else as_bool(value)


def _group(rows, schema_index: int = 0, table_index: int = 1):
    grouped: dict[tuple[str, str], list[tuple]] = {}
    for row in rows:
        grouped.setdefault((str(row[schema_index]), str(row[table_index])), []).append(row)
    return grouped


def _assemble(kept, kinds, columns, indexes, foreign_keys, checks, sequences) -> dict:
    by_column = _group(columns)
    by_index = _group(indexes)
    by_fk = _group(foreign_keys)
    by_check = _group(checks)

    owned_sequences: dict[tuple[str, str, str], dict] = {}
    named_sequences: dict[str, dict] = {}
    for row in sequences:
        sequence = _sequence(row)
        owner_schema, owner_table, owner_column = row[8], row[9], row[10]
        if owner_column is not None:
            owned_sequences[(str(owner_schema), str(owner_table), str(owner_column))] = sequence
        named_sequences.setdefault(f"{sequence['schema']}.{sequence['name']}", sequence)
        named_sequences.setdefault(sequence["name"], sequence)

    tables: list[dict] = []
    for nsp, rel in kept:
        column_rows = by_column.get((nsp, rel), [])
        known = {str(row[2]) for row in column_rows}
        index_entries = [_index(row, known) for row in by_index.get((nsp, rel), [])]
        primary_key: list[str] = []
        for entry in index_entries:
            if entry["primary"]:
                primary_key = list(entry["columns"])
                break
        tables.append(
            {
                "name": rel,
                "schema": nsp,
                "kind": "partitioned" if kinds.get((nsp, rel)) == _RELKIND_PARTITIONED else "table",
                "columns": [
                    _column(row, owned_sequences, named_sequences, nsp, rel)
                    for row in column_rows
                ],
                "primaryKey": primary_key,
                "indexes": sort_indexes(index_entries),
                "foreignKeys": sort_foreign_keys(
                    [_foreign_key(row) for row in by_fk.get((nsp, rel), [])]
                ),
                "checkConstraints": [
                    {
                        "name": str(row[2]),
                        "definition": str(row[3]),
                        "validated": as_bool(row[4]),
                    }
                    for row in by_check.get((nsp, rel), [])
                ],
                "definition": None,
            }
        )
    return {"dialect": DIALECT_POSTGRES, "tables": sort_tables(tables)}


def _sequence(row: tuple) -> dict:
    nsp, name, start, increment, minimum, maximum, cycle, cache, *_owner = row
    return {
        "name": str(name),
        "schema": str(nsp),
        "owned": None,
        "start": int(start),
        "increment": int(increment),
        "minimum": int(minimum),
        "maximum": int(maximum),
        "cycle": as_bool(cycle),
        "cache": int(cache),
    }


def _column(row, owned_sequences, named_sequences, nsp, rel) -> dict:
    _nsp, _rel, name, data_type, nullable, expression, identity, generated, _attnum = row
    is_generated = generated is not None
    expression_text = None if expression is None else str(expression)
    identity_kind = _identity(identity)
    return {
        "name": str(name),
        "type": str(data_type),
        "nullable": as_bool(nullable),
        "default": None if is_generated else expression_text,
        "generated": (
            None
            if not is_generated
            else {"mode": "virtual" if generated == "v" else "stored", "expression": expression_text}
        ),
        "identity": identity_kind,
        "sequence": _column_sequence(
            expression_text, identity_kind, owned_sequences, named_sequences, nsp, rel, str(name)
        ),
        "hidden": False,
    }


def _identity(value: object) -> str | None:
    if value is None:
        return None
    return {"a": "always", "d": "by-default"}.get(str(value), "by-default")


def _column_sequence(default, identity, owned_sequences, named_sequences, nsp, rel, column):
    owned = owned_sequences.get((nsp, rel, column))
    if identity is not None:
        return None if owned is None else {**owned, "owned": True}
    if owned is not None:
        return {**owned, "owned": True}
    if not default or "nextval" not in default:
        return None
    referenced = _nextval_target(default)
    if referenced is None:  # pragma: no cover - defensive
        return None
    match = named_sequences.get(referenced)
    if match is not None:
        return {**match, "owned": False}
    # Sequence outside the read scope (another schema or privilege boundary).
    return {"name": referenced, "schema": None, "owned": False, "start": None,
            "increment": None, "minimum": None, "maximum": None, "cycle": None,
            "cache": None}


def _nextval_target(default: str) -> str | None:
    marker = "nextval('"
    start = default.find(marker)
    if start < 0:
        return None
    rest = default[start + len(marker) :]
    end = rest.find("'::")
    if end < 0:
        end = rest.find("'")
    return rest[:end] if end >= 0 else None


def _index(row, known_columns: set[str]) -> dict:
    (
        _nsp,
        _rel,
        name,
        is_unique,
        is_primary,
        is_partial,
        predicate,
        method,
        key_columns,
        constraint_name,
        constraint_type,
        definition,
    ) = row
    columns = [
        _unquote_ident(entry)
        for entry in (key_columns or [])
        if entry is not None
    ]
    unique = as_bool(is_unique)
    primary = as_bool(is_primary)
    return {
        "name": str(name),
        "columns": columns,
        "unique": unique,
        "primary": primary,
        "origin": _index_origin(constraint_type, primary),
        "partial": as_bool(is_partial),
        "predicate": None if predicate is None else str(predicate),
        "method": None if method is None else str(method),
        "expressions": any(column not in known_columns for column in columns),
        "constraint": None if constraint_name is None else str(constraint_name),
        "definition": str(definition) if definition is not None else None,
    }


def _foreign_key(row) -> dict:
    (
        _nsp,
        _rel,
        name,
        columns,
        parent_schema,
        parent_table,
        parent_columns,
        on_delete,
        on_update,
        match,
        deferrable,
        deferred,
        definition,
    ) = row
    return {
        "name": str(name),
        "columns": [str(item) for item in (columns or [])],
        "referencedSchema": str(parent_schema),
        "referencedTable": str(parent_table),
        "referencedColumns": [str(item) for item in (parent_columns or [])],
        "onUpdate": clean_action(on_update),
        "onDelete": clean_action(on_delete),
        "match": clean_match(match),
        "deferrable": _optional_bool(deferrable),
        "deferred": _optional_bool(deferred),
        "definition": str(definition) if definition is not None else None,
    }
