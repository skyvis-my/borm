"""Shared naming, quoting and normalisation helpers for :mod:`introspect`.

Only the standard library is used here. Identifier quoting is deliberately
explicit: catalog values are never interpolated into SQL unescaped.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from ._errors import CatalogReadError

__all__ = [
    "DIALECT_SQLITE",
    "DIALECT_POSTGRES",
    "MIGRATIONS_TABLE",
    "EXCLUDED_TABLES",
    "ORIGIN_PRIMARY",
    "ORIGIN_UNIQUE",
    "ORIGIN_EXPLICIT",
    "quote_sqlite",
    "quote_postgres",
    "qualify",
    "as_bool",
    "clean_action",
    "sort_tables",
    "sort_indexes",
    "sort_foreign_keys",
]

DIALECT_SQLITE = "sqlite"
DIALECT_POSTGRES = "postgres"

#: Migration history table owned by :mod:`migrate`; never part of the schema a
#: user authored, so it is excluded from ``pull`` results by default.
MIGRATIONS_TABLE = "_bloodflow_migrations"
EXCLUDED_TABLES = frozenset({MIGRATIONS_TABLE, "_bloodflow_backfill_progress"})

ORIGIN_PRIMARY = "primary"
ORIGIN_UNIQUE = "unique"
ORIGIN_EXPLICIT = "explicit"

_SQLITE_INTERNAL_PREFIX = "sqlite_"
_POSTGRES_INTERNAL_PREFIX = "pg_"

_ACTION_WORDS = {
    "NO ACTION",
    "RESTRICT",
    "CASCADE",
    "SET NULL",
    "SET DEFAULT",
}
_MATCH_WORDS = {"NONE", "SIMPLE", "PARTIAL", "FULL"}


def quote_sqlite(name: str) -> str:
    """Quote a SQLite identifier (double quotes, ``"`` doubled)."""
    if not isinstance(name, str) or not name:
        raise CatalogReadError(f"invalid SQLite identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def quote_postgres(name: str) -> str:
    """Quote a PostgreSQL identifier (double quotes, ``"`` doubled)."""
    return quote_sqlite(name)


def qualify(dialect: str, schema: str | None, name: str) -> str:
    """Return a quoted, optionally schema-qualified identifier."""
    quote = quote_sqlite if dialect == DIALECT_SQLITE else quote_postgres
    if schema:
        return f"{quote(schema)}.{quote(name)}"
    return quote(name)


def is_internal(dialect: str, name: str) -> bool:
    """True for catalog-owned objects that are not part of a user schema."""
    if dialect == DIALECT_SQLITE:
        return name.startswith(_SQLITE_INTERNAL_PREFIX)
    return name.startswith(_POSTGRES_INTERNAL_PREFIX)


def row_to_tuple(row: object) -> tuple:
    """Normalise a DB-API row into a positional tuple."""
    if isinstance(row, tuple):
        return row
    if isinstance(row, list):
        return tuple(row)
    if hasattr(row, "keys") and hasattr(row, "__getitem__"):
        return tuple(row[key] for key in row.keys())
    if isinstance(row, Sequence):
        return tuple(row)
    raise CatalogReadError(f"unsupported catalog row type: {type(row).__name__}")


def as_bool(value: object) -> bool:
    """Coerce SQLite integer flags and PostgreSQL booleans to ``bool``."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.lower() in {"t", "true", "yes", "1"}
    return bool(value)


def clean_action(value: object, *, default: str = "NO ACTION") -> str:
    """Normalise a referential action word reported by a catalog."""
    if value is None:
        return default
    text = " ".join(str(value).upper().split())
    return text if text in _ACTION_WORDS else default


def clean_match(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).upper().strip()
    return text if text in _MATCH_WORDS else None


def sort_tables(tables: Iterable[dict]) -> list[dict]:
    """Order tables deterministically by schema then name."""
    return sorted(tables, key=lambda table: (table["schema"] or "", table["name"]))


def sort_indexes(indexes: Iterable[dict]) -> list[dict]:
    """Order indexes deterministically; catalog order is not stable across builds."""
    return sorted(
        indexes,
        key=lambda index: (index.get("name") or "", tuple(index.get("columns") or ())),
    )


def sort_foreign_keys(keys: Iterable[dict]) -> list[dict]:
    """Order foreign keys deterministically by name, then by column position."""
    return sorted(
        keys,
        key=lambda key: (
            key.get("name") or "",
            tuple(key.get("columns") or ()),
            key.get("referencedTable") or "",
            tuple(key.get("referencedColumns") or ()),
        ),
    )
