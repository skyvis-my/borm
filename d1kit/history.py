"""The ``_bloodflow_migrations`` history table: managed vs application-owned.

d1kit never invents a second source of truth.  It reads and appends to one
history table whose default name is ``_bloodflow_migrations``, and behaves
differently depending on who owns it.

``managed``
    d1kit owns the table and the ``*.sql`` files.  It creates the table when
    absent, may add columns it needs, and always appends the row itself in the
    same transaction as the migration SQL.

``application``
    The application owns the table (it was created by a migration file, or by
    the app's own bootstrap).  d1kit never issues DDL, requires the columns it
    needs to already exist, tolerates and preserves extra columns, and can be
    told to leave the row to the application's own SQL.

Both modes record the row **inside** the migration's transaction, so a
migration is never applied without its history row and vice versa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence

from .database import Database, Statement, stmt
from .errors import ConfigurationError, HistorySchemaError
from .migrations import Migration

__all__ = [
    "DEFAULT_HISTORY_TABLE",
    "HISTORY_COLUMNS",
    "HistoryRecord",
    "MigrationHistory",
    "HistoryOwnership",
    "REQUIRED_COLUMNS",
]

#: Application-owned migration history table, per PLAN.md scope 16.
DEFAULT_HISTORY_TABLE = "_bloodflow_migrations"
#: Who owns the history table: d1kit may DDL it, the application may not.
HistoryOwnership = Literal["managed", "application"]

#: Column order used in every generated statement.
HISTORY_COLUMNS: tuple[str, ...] = (
    "order_no",
    "name",
    "checksum",
    "applied_at",
    "execution_ms",
    "source",
    "statements",
    "group_name",
)
#: Columns d1kit must be able to read in order to plan; the rest are optional.
REQUIRED_COLUMNS: frozenset[str] = frozenset({"name", "checksum", "applied_at"})
#: Columns that must be absent/present-checked when the app owns the table.
PREFERRED_COLUMNS: frozenset[str] = REQUIRED_COLUMNS | {"order_no"}

MANAGED_TABLE_DDL = """CREATE TABLE IF NOT EXISTS {table} (
  "order_no" INTEGER,
  "name" TEXT NOT NULL PRIMARY KEY,
  "checksum" TEXT NOT NULL,
  "applied_at" TEXT NOT NULL,
  "execution_ms" REAL,
  "source" TEXT NOT NULL DEFAULT 'managed',
  "statements" INTEGER,
  "group_name" TEXT
);"""

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(name: str) -> str:
    """Validate and double-quote a SQL identifier.

    Table names come from user configuration, so they are never interpolated
    into SQL without this check.
    """
    if not _IDENTIFIER_RE.match(name):
        raise ConfigurationError(
            f"invalid SQL identifier {name!r}: use letters, digits and underscores, "
            "starting with a letter or underscore"
        )
    return f'"{name}"'


@dataclass(frozen=True)
class HistoryRecord:
    """One applied migration as recorded in the history table."""

    name: str
    checksum: str
    applied_at: str
    order_no: int | None = None
    execution_ms: float | None = None
    source: str = "managed"
    statements: int | None = None
    group_name: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: Mapping[str, Any], *, known: Sequence[str]) -> "HistoryRecord":
        data = {str(k).lower(): v for k, v in row.items()}
        known_lower = {c.lower() for c in known}
        return cls(
            name=str(data.get("name", "")),
            checksum=str(data.get("checksum") or ""),
            applied_at=str(data.get("applied_at", "")),
            order_no=_as_int_or_none(data.get("order_no")),
            execution_ms=_as_float_or_none(data.get("execution_ms")),
            source=str(data.get("source") or "unknown"),
            statements=_as_int_or_none(data.get("statements")),
            group_name=(str(data["group_name"]) if data.get("group_name") is not None else None),
            extra={k: v for k, v in row.items() if str(k).lower() not in known_lower},
        )

    def matches(self, migration: Migration) -> bool:
        return self.checksum == migration.checksum


def _as_int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class MigrationHistory:
    """Reads and writes the application migration history table."""

    def __init__(
        self,
        db: Database,
        *,
        table: str = DEFAULT_HISTORY_TABLE,
        ownership: HistoryOwnership = "managed",
        clock: Any | None = None,
        write_rows: bool = True,
    ) -> None:
        self.db = db
        self.table = quote_identifier(table)
        self.table_name = table
        self.ownership: HistoryOwnership = ownership
        self.write_rows = write_rows
        self._clock = clock
        self._columns: tuple[str, ...] | None = None

    # -- introspection ----------------------------------------------------
    @property
    def now(self) -> str:
        if self._clock is not None:
            value = self._clock() if callable(self._clock) else self._clock
            return str(value)
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def refresh(self) -> None:
        """Drop cached column metadata (the table may have just been created)."""
        self._columns = None

    def columns(self) -> tuple[str, ...]:
        """Column names of the history table, cached."""
        if self._columns is None:
            rows = self.db.all(f"PRAGMA table_info({self.table})")
            if not rows:
                return ()  # not cached: managed mode may create the table later
            self._columns = tuple(str(row.get("name")) for row in rows)
        return self._columns

    def exists(self) -> bool:
        """Whether the history table is present in the database."""
        rows = self.db.all(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            (self.table_name,),
        )
        return bool(rows)

    def records(self) -> tuple[HistoryRecord, ...]:
        """Every recorded migration, oldest first."""
        if not self.exists():
            return ()
        columns = self.columns()
        order_by = "order_no" if "order_no" in columns else "rowid"
        rows = self.db.all(f"SELECT * FROM {self.table} ORDER BY {order_by} ASC, name ASC")
        return tuple(HistoryRecord.from_row(row, known=HISTORY_COLUMNS) for row in rows)

    def by_name(self) -> dict[str, HistoryRecord]:
        return {r.name: r for r in self.records()}

    def has(self, name: str) -> bool:
        rows = self.db.all(f"SELECT 1 AS hit FROM {self.table} WHERE name = ?", (name,))
        return bool(rows)

    def latest_order(self) -> int:
        if not self.exists() or "order_no" not in self.columns():
            return 0
        rows = self.db.all(f"SELECT MAX(order_no) AS max_order FROM {self.table}")
        return int((rows[0].get("max_order") if rows else 0) or 0)

    # -- validation -------------------------------------------------------
    def validate(self) -> list[str]:
        """Return schema problems for application-owned tables (empty is fine)."""
        if self.ownership == "managed":
            return []
        if not self.exists():
            return [
                f"history table {self.table_name} does not exist; it is owned by the "
                "application, so d1kit will not create it"
            ]
        columns = set(self.columns())
        problems = [
            f"history table {self.table_name} is missing required column {column!r}"
            for column in sorted(REQUIRED_COLUMNS - columns)
        ]
        return problems

    # -- statement building -----------------------------------------------
    def ensure_table_statements(self) -> list[Statement]:
        """DDL for managed mode only; application-owned tables are never touched."""
        if self.ownership != "managed":
            return []
        return [stmt(MANAGED_TABLE_DDL.format(table=self.table))]

    def insert_statements(
        self,
        migration: Migration,
        *,
        source: str | None = None,
        execution_ms: float | None = None,
    ) -> list[Statement]:
        """Parameterised INSERT for ``migration``.

        The caller puts these statements at the end of the same batch as the
        migration SQL, which is what makes apply-and-record atomic.  A name
        conflict is an error rather than an upsert: silently rewriting history
        would hide a concurrent applier.
        """
        if not self.write_rows:
            return []
        values_by_column: dict[str, Any] = {
            "order_no": migration.order_no,
            "name": migration.name,
            "checksum": migration.checksum,
            "applied_at": self.now,
            "execution_ms": execution_ms,
            "source": source or self.ownership,
            "statements": len(migration.statements),
            "group_name": migration.group,
        }
        present = self.columns()
        columns = [c for c in HISTORY_COLUMNS if not present or c in present]
        if "name" not in columns or "checksum" not in columns:
            raise HistorySchemaError(
                f"history table {self.table_name} lacks the name/checksum columns d1kit must write"
            )
        column_sql = ", ".join(quote_identifier(c) for c in columns)
        placeholders = ", ".join("?" for _ in columns)
        sql = f"INSERT INTO {self.table} ({column_sql}) VALUES ({placeholders})"
        return [stmt(sql, tuple(values_by_column[c] for c in columns))]

    def delete_statements(self, names: Sequence[str]) -> list[Statement]:
        """Remove history rows (used by recovery tooling, never implicitly)."""
        if not self.write_rows:
            return []
        return [
            stmt(f"DELETE FROM {self.table} WHERE name = ?", (name,))
            for name in names
        ]

    def count_statements(self) -> Statement:
        return stmt(f"SELECT COUNT(*) AS total FROM {self.table}")
