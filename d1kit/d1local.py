"""Local execution against a disposable SQLite file.

This is the target of ``--local`` style work: a real SQLite database, with real
transactions, used to prove that a failing migration leaves nothing behind.  It
is *not* a D1 emulator: D1 rejects transaction control SQL and has its own
limits, so callers that want D1-shaped behaviour pass ``d1_like=True`` and the
same statement guard runs here.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .database import BatchResult, Database, Statement, TransactionFailed, assert_no_transaction_control, elapsed_ms
from .errors import AtomicityViolation

__all__ = ["SqliteDatabase", "open_local", "table_names", "object_names_in_db"]


class SqliteDatabase(Database):
    """SQLite-backed :class:`d1kit.database.Database` with explicit transactions."""

    def __init__(self, path: str | Path, *, timeout: float = 5.0, d1_like: bool = False) -> None:
        self.path = Path(path)
        self.label = f"sqlite:{self.path}"
        self.d1_like = d1_like
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None gives full manual control of BEGIN/COMMIT.
        self._conn = sqlite3.connect(str(self.path), timeout=timeout, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self.closed = False

    # -- lifecycle --------------------------------------------------------
    def close(self) -> None:
        if not self.closed:
            self._conn.close()
            self.closed = True

    def __enter__(self) -> "SqliteDatabase":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -- reads ------------------------------------------------------------
    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with closing(self._conn.execute(sql, tuple(params))) as cursor:
            return [dict(row) for row in cursor.fetchall()]

    # -- writes -----------------------------------------------------------
    def exec(self, statements: Sequence[Statement]) -> BatchResult:
        """Apply every statement in one ``BEGIN IMMEDIATE`` transaction.

        Returns a ``BatchResult`` with ``outcome="applied"`` on success.  Raises
        :class:`d1kit.database.TransactionFailed` after a completed rollback when
        the database rejected a statement, so nothing from the transaction
        survives.
        """
        if not statements:
            return BatchResult("applied", 0)
        assert_no_transaction_control(statements)
        started = time.monotonic()
        failed_index: int | None = None
        error: str | None = None
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            for index, (sql, params) in enumerate(statements):
                try:
                    self._conn.execute(sql, tuple(params))
                except sqlite3.Error as exc:
                    failed_index = index
                    error = f"{exc.__class__.__name__}: {exc}"
                    break
            if failed_index is None:
                self._conn.execute("COMMIT")
                return BatchResult("applied", len(statements), duration_ms=elapsed_ms(started))
        except sqlite3.Error as exc:
            failed_index = failed_index if failed_index is not None else 0
            error = error or f"{exc.__class__.__name__}: {exc}"

        result = BatchResult(
            "not_applied",
            len(statements),
            failed_index=failed_index,
            error=error,
            duration_ms=elapsed_ms(started),
        )
        self._rollback()
        raise TransactionFailed(result)

    def exec_non_atomic(self, statements: Sequence[Statement]) -> BatchResult:
        """Run statements with autocommit; a mid-list failure leaves earlier ones in.

        Only used for migrations marked ``-- d1kit: no-transaction``, where the
        SQL itself cannot run inside a transaction.
        """
        assert_no_transaction_control(statements)
        started = time.monotonic()
        completed = 0
        for index, (sql, params) in enumerate(statements):
            try:
                self._conn.execute(sql, tuple(params))
            except sqlite3.Error as exc:
                return BatchResult(
                    "partial",
                    len(statements),
                    failed_index=index,
                    error=f"{exc.__class__.__name__}: {exc}",
                    duration_ms=elapsed_ms(started),
                )
            completed += 1
        return BatchResult("applied", completed, duration_ms=elapsed_ms(started))

    def _rollback(self) -> None:
        with suppress(sqlite3.Error):
            self._conn.execute("ROLLBACK")
        if self._conn.in_transaction:
            raise AtomicityViolation(
                f"{self.label}: rollback did not end the transaction; the database is "
                "in an unknown state and must be inspected before continuing"
            )

    def in_transaction(self) -> bool:
        """Whether a transaction is currently open on this connection."""
        return bool(self._conn.in_transaction)

    # -- helpers ----------------------------------------------------------
    def changes(self) -> int:
        return int(self._conn.total_changes)


def open_local(path: str | Path, *, d1_like: bool = False) -> SqliteDatabase:
    """Open (creating the parent directory) a local SQLite database."""
    return SqliteDatabase(path, d1_like=d1_like)


def table_names(db: Database) -> set[str]:
    """User tables currently in the database."""
    rows = db.all(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    return {str(row["name"]) for row in rows}


def object_names_in_db(db: Database) -> set[tuple[str, str]]:
    """``(type, name)`` pairs for every object in ``sqlite_master``."""
    rows = db.all("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
    return {(str(row["type"]), str(row["name"])) for row in rows}


@dataclass(frozen=True)
class LocalInfo:
    """Reported local database state, used by status output."""

    path: str
    tables: tuple[str, ...]
    journal_mode: str
    user_version: int


def local_info(db: SqliteDatabase) -> LocalInfo:
    """Collect the pragmas and table list a status view needs."""
    mode_rows = db.all("PRAGMA journal_mode")
    version_rows = db.all("PRAGMA user_version")
    return LocalInfo(
        path=str(db.path),
        tables=tuple(sorted(table_names(db))),
        journal_mode=str(mode_rows[0]["journal_mode"]) if mode_rows else "",
        user_version=int(version_rows[0]["user_version"]) if version_rows else 0,
    )
