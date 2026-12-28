"""SQLite catalog reads (PLAN.md scope 15, SQLite/D1 half).

Every query is a ``SELECT`` against the read-only pragma table-valued functions
and ``sqlite_master``; nothing is written and no SQLite C extension is needed.
The same readers can drive a non-``sqlite3`` host (for example a D1 harness) by
passing a ``fetch`` callable to :func:`introspect.pull`.
"""

from __future__ import annotations

from typing import Iterable

from ._errors import CatalogReadError
from ._fetch import Fetch
from ._util import (
    DIALECT_SQLITE,
    ORIGIN_EXPLICIT,
    ORIGIN_PRIMARY,
    ORIGIN_UNIQUE,
    clean_action,
    clean_match,
    as_bool,
    is_internal,
    quote_sqlite,
    sort_foreign_keys,
    sort_indexes,
    sort_tables,
)

__all__ = ["read", "TABLE_SQL", "COLUMN_SQL", "INDEX_SQL", "INDEX_COLUMN_SQL", "FOREIGN_KEY_SQL"]

_DEFAULT_SCHEMA = "main"
_AUTOINDEX_PREFIX = "sqlite_autoindex_"
_HIDDEN_COLUMN = 1

# ``{master}`` is a quoted, catalog-derived schema name; it is never user text.
_TABLES_CTE = """WITH bf_tables(sch, tbl, kind, definition) AS (
  SELECT l.schema, l.name, l.type, m.sql
  FROM pragma_table_list l
  LEFT JOIN {master}.sqlite_master m
    ON m.type = 'table' AND m.name = l.name
  WHERE l.schema = ?
    AND l.type IN ('table', 'virtual')
    AND l.name NOT LIKE 'sqlite\\_%' ESCAPE '\\'
    AND l.name NOT IN ({excluded})
)"""

TABLE_SQL = "SELECT sch AS schema_name, tbl AS table_name, kind, definition FROM bf_tables ORDER BY tbl"

COLUMN_SQL = """SELECT t.tbl AS table_name, x.cid, x."name" AS column_name, x.type,
       x."notnull", x.dflt_value, x.pk, x.hidden
FROM bf_tables t, pragma_table_xinfo(t.tbl, t.sch) x
ORDER BY t.tbl, x.cid"""

COLUMN_SQL_FALLBACK = """SELECT t.tbl AS table_name, x.cid, x."name" AS column_name, x.type,
       x."notnull", x.dflt_value, x.pk, 0
FROM bf_tables t, pragma_table_info(t.tbl, t.sch) x
ORDER BY t.tbl, x.cid"""

INDEX_SQL = """SELECT t.tbl AS table_name, i.seq, i."name" AS index_name, i.origin,
       i."unique", i.partial, m.sql
FROM bf_tables t, pragma_index_list(t.tbl, t.sch) i
LEFT JOIN {master}.sqlite_master m ON m.type = 'index' AND m.name = i."name"
ORDER BY t.tbl, i.seq"""

INDEX_COLUMN_SQL = """SELECT t.tbl AS table_name, i."name" AS index_name, x.seqno,
       x."name" AS column_name
FROM bf_tables t, pragma_index_list(t.tbl, t.sch) i, pragma_index_xinfo(i."name", t.sch) x
WHERE x.key = 1
ORDER BY t.tbl, i.seq, x.seqno"""

INDEX_COLUMN_SQL_FALLBACK = """SELECT t.tbl AS table_name, i."name" AS index_name, x.seqno,
       x."name" AS column_name
FROM bf_tables t, pragma_index_list(t.tbl, t.sch) i, pragma_index_info(i."name", t.sch) x
ORDER BY t.tbl, i.seq, x.seqno"""

FOREIGN_KEY_SQL = """SELECT t.tbl AS table_name, f.id, f.seq, f."table" AS parent_table,
       f."from" AS child_column, f."to" AS parent_column,
       f.on_update, f.on_delete, f.match
FROM bf_tables t, pragma_foreign_key_list(t.tbl, t.sch) f
ORDER BY t.tbl, f.id, f.seq"""

# SQLite reports CHECK constraints only inside the stored CREATE TABLE text, so
# ``checkConstraints`` is ``None`` (not readable) rather than an empty list.
_CHECK_CONSTRAINTS_AVAILABLE = False


def _origins(index_origin: object, name: str) -> str:
    origin = (str(index_origin) or "").lower()
    if origin == "pk":
        return ORIGIN_PRIMARY
    if origin == "u":
        return ORIGIN_UNIQUE
    if not origin and name.startswith(_AUTOINDEX_PREFIX):
        return ORIGIN_UNIQUE
    return ORIGIN_EXPLICIT


def _cte(schema: str, excluded: frozenset[str]) -> tuple[str, list[object]]:
    quoted = sorted(excluded) or [""]
    params: list[object] = [schema, *quoted]
    placeholders = ", ".join(["?"] * len(quoted))
    header = _TABLES_CTE.format(master=quote_sqlite(schema), excluded=placeholders)
    return header, params


def _exists(fetch: Fetch, schema: str) -> bool:
    try:
        rows = fetch.rows("SELECT name FROM pragma_database_list", ())
    except CatalogReadError:  # pragma: no cover - hosts without the pragma
        return schema in (_DEFAULT_SCHEMA, "temp")
    return any(str(row[0]).lower() == schema.lower() for row in rows)


def read(
    fetch: Fetch,
    *,
    schema: str | None = None,
    exclude: Iterable[str] = (),
) -> dict:
    """Read the table structure of one SQLite database."""
    target = schema or _DEFAULT_SCHEMA
    if not _exists(fetch, target):
        raise CatalogReadError(f"unknown SQLite schema {target!r}")
    excluded = frozenset(exclude)
    cte, cte_params = _cte(target, excluded)
    master = quote_sqlite(target)

    tables = _fetch(fetch, cte, TABLE_SQL, cte_params, master=master)
    if not tables:
        return {"dialect": DIALECT_SQLITE, "tables": []}

    columns = _fetch(
        fetch, cte, COLUMN_SQL, cte_params, master=master, fallback=COLUMN_SQL_FALLBACK
    )
    index_rows = _fetch(fetch, cte, INDEX_SQL, cte_params, master=master)
    index_columns = _fetch(
        fetch,
        cte,
        INDEX_COLUMN_SQL,
        cte_params,
        master=master,
        fallback=INDEX_COLUMN_SQL_FALLBACK,
    )
    foreign_keys = _fetch(fetch, cte, FOREIGN_KEY_SQL, cte_params, master=master)

    grouped_columns: dict[str, list[tuple]] = {}
    for row in columns:
        grouped_columns.setdefault(str(row[0]), []).append(tuple(row[1:]))

    grouped_keys: dict[str, dict[str, dict]] = {}
    for row in index_rows:
        table, _, name, origin, unique, partial, definition = row
        entry = grouped_keys.setdefault(str(table), {}).setdefault(
            str(name),
            {
                "name": str(name),
                "columns": [],
                "unique": as_bool(unique),
                "primary": False,
                "origin": _origins(origin, str(name)),
                "constraint": None,
                "partial": as_bool(partial),
                "predicate": None,
                "method": None,
                "expressions": False,
                "definition": None if definition is None else str(definition),
            },
        )
        if entry["origin"] == ORIGIN_PRIMARY:
            entry["primary"] = True

    for table, name, _seqno, column in index_columns:
        entry = grouped_keys.get(str(table), {}).get(str(name))
        if entry is None:  # pragma: no cover - defensive
            continue
        if column is None:
            entry["expressions"] = True
            continue
        entry["columns"].append(str(column))

    grouped_fks: dict[str, dict[int, dict]] = {}
    for row in foreign_keys:
        table, fk_id, _seq, parent, child, parent_column, on_update, on_delete, match = row
        if child is None:
            continue
        entry = grouped_fks.setdefault(str(table), {}).setdefault(
            int(fk_id),
            {
                "name": None,
                "columns": [],
                "referencedSchema": target,
                "referencedTable": str(parent),
                "referencedColumns": [],
                "onUpdate": clean_action(on_update),
                "onDelete": clean_action(on_delete),
                "match": clean_match(match),
                "deferrable": None,
                "deferred": None,
                "definition": None,
            },
        )
        entry["columns"].append(str(child))
        if parent_column is not None:
            entry["referencedColumns"].append(str(parent_column))

    result: list[dict] = []
    for table_row in tables:
        _sch, name, kind, definition = table_row
        name = str(name)
        if is_internal(DIALECT_SQLITE, name):
            continue
        table_columns = [_column(row) for row in grouped_columns.get(name, [])]
        primary_key = sorted(
            (row[5], row[1]) for row in grouped_columns.get(name, []) if row[5]
        )
        result.append(
            {
                "name": name,
                "schema": target,
                "kind": "virtual" if str(kind) == "virtual" else "table",
                "columns": table_columns,
                "primaryKey": [column for _position, column in primary_key],
                "indexes": sort_indexes(grouped_keys.get(name, {}).values()),
                "foreignKeys": sort_foreign_keys(grouped_fks.get(name, {}).values()),
                "checkConstraints": [] if _CHECK_CONSTRAINTS_AVAILABLE else None,
                "definition": None if definition is None else str(definition),
            }
        )
    return {"dialect": DIALECT_SQLITE, "tables": sort_tables(result)}


def _column(row: tuple) -> dict:
    _cid, name, declared_type, notnull, default, _pk, hidden = row
    return {
        "name": str(name),
        "type": "" if declared_type is None else str(declared_type),
        "nullable": not as_bool(notnull),
        "default": None if default is None else str(default),
        "generated": _generated(hidden),
        "identity": None,
        "sequence": None,
        "hidden": int(hidden or 0) == _HIDDEN_COLUMN,
    }


def _generated(hidden: object) -> dict | None:
    """Map the ``table_xinfo`` hidden flag onto the generation contract."""
    value = int(hidden or 0)
    mode = {2: "virtual", 3: "stored"}.get(value)
    if mode is None:
        return None
    # The generation expression lives in sqlite_master.sql, not in a pragma.
    return {"mode": mode, "expression": None}


def _fetch(
    fetch: Fetch,
    cte: str,
    query: str,
    params: list[object],
    *,
    master: str,
    fallback: str | None = None,
) -> list[tuple]:
    statements = [query] if fallback is None else [query, fallback]
    last_error: Exception | None = None
    for statement in statements:
        text = f"{cte}\n{statement}".replace("{master}", master)
        try:
            return fetch.rows(text, tuple(params))
        except CatalogReadError as exc:
            if not _is_missing_pragma(exc):
                raise
            last_error = exc
    raise CatalogReadError(  # pragma: no cover - only on very old SQLite
        f"SQLite catalog read failed: {last_error}"
    )


def _is_missing_pragma(exc: Exception) -> bool:
    text = str(exc).lower()
    return "no such table function" in text or "no such table: pragma_" in text
