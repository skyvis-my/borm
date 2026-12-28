"""Bloodflow schema introspection (PLAN.md scope 15).

``pull`` reads the live catalog of a PostgreSQL or SQLite/D1 database and
returns a plain, JSON-serialisable dict::

    {
      "dialect": "sqlite" | "postgres",
      "tables": [
        {
          "name": "posts",
          "schema": "main",                 # PostgreSQL namespace / SQLite database
          "kind": "table",                  # table | virtual | partitioned
          "columns": [
            {"name": "id", "type": "INTEGER", "nullable": False, "default": None,
             "generated": None, "identity": None, "sequence": None, "hidden": False}
          ],
          "primaryKey": ["id"],             # [] when the table has no primary key
          "indexes": [
            {"name": "...", "columns": ["slug"], "unique": True, "primary": False,
             "origin": "primary|unique|explicit", "partial": False, "predicate": None,
             "method": "btree"|None, "expressions": False, "constraint": None,
             "definition": "CREATE UNIQUE INDEX ..."|None}
          ],
          "foreignKeys": [
            {"name": None|"fk_x", "columns": ["author_id"], "referencedSchema": "main",
             "referencedTable": "authors", "referencedColumns": ["id"],
             "onUpdate": "NO ACTION", "onDelete": "CASCADE", "match": "NONE",
             "deferrable": None|True|False, "deferred": None|True|False,
             "definition": None|"FOREIGN KEY ... REFERENCES ..."}
          ],
          "checkConstraints": None | [{"name": ..., "definition": ..., "validated": bool}],
          "definition": "CREATE TABLE ..." | None
        }
      ]
    }

``_bloodflow_migrations`` is never returned: it is migration state, not
application schema. A value of ``None`` means "this catalog does not report it",
which is different from an empty list meaning "there are none".

Only the standard library is imported. ``psycopg`` is used when the caller
already has it: ``pull`` recognises connections by type and never imports a
driver, so SQLite-only users pay nothing for PostgreSQL support and the
introspection code stays out of runtime binaries.
"""

from __future__ import annotations

from ._errors import (
    CatalogReadError,
    IntrospectionError,
    InvalidSchemaError,
    RenderError,
    UnsupportedConnectionError,
)
from ._fetch import Fetch, detect_dialect, make_fetch
from ._util import (
    DIALECT_POSTGRES,
    DIALECT_SQLITE,
    EXCLUDED_TABLES,
    MIGRATIONS_TABLE,
    ORIGIN_EXPLICIT,
    ORIGIN_PRIMARY,
    ORIGIN_UNIQUE,
)
from .ddl import render, render_statements
from .postgres import read as read_postgres
from .sqlite import read as read_sqlite
from .validate import assert_valid, validate

__all__ = [
    "CONTRACT_VERSION",
    "pull",
    "validate",
    "assert_valid",
    "render",
    "render_statements",
    "read_sqlite",
    "read_postgres",
    "detect_dialect",
    "make_fetch",
    "Fetch",
    "IntrospectionError",
    "UnsupportedConnectionError",
    "CatalogReadError",
    "InvalidSchemaError",
    "RenderError",
    "DIALECT_SQLITE",
    "DIALECT_POSTGRES",
    "MIGRATIONS_TABLE",
    "EXCLUDED_TABLES",
    "ORIGIN_PRIMARY",
    "ORIGIN_UNIQUE",
    "ORIGIN_EXPLICIT",
]

#: Bumped when the returned shape changes; consumers of stored snapshots can
#: refuse a mismatched file.
CONTRACT_VERSION = 1


def pull(
    conn=None,
    *,
    dialect: str | None = None,
    schema: str | None = None,
    exclude=EXCLUDED_TABLES,
    fetch=None,
) -> dict:
    """Read every user table of ``conn`` and return the introspection schema.

    ``conn`` may be an ``sqlite3.Connection``, a ``psycopg.Connection`` or
    cursor, or any object with ``execute(sql, params)`` when ``dialect`` is
    given. Hosts without DB-API semantics (for example a D1 harness) can pass
    ``fetch=callable(sql, params) -> rows`` together with ``dialect``.

    ``schema`` limits the read to one PostgreSQL namespace or SQLite database
    (``main`` by default for SQLite, every non-system schema for PostgreSQL).
    ``exclude`` names tables to skip; it always also skips driver-internal
    objects and defaults to ``{_bloodflow_migrations}``.
    """
    adapter = make_fetch(conn, dialect=dialect, fetch=fetch)
    excluded = frozenset(exclude or ()) | EXCLUDED_TABLES
    if adapter.dialect == DIALECT_SQLITE:
        return read_sqlite(adapter, schema=schema, exclude=excluded)
    return read_postgres(adapter, schema=schema, exclude=excluded)
