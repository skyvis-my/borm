"""Driver adaptation: stdlib ``sqlite3`` and optional ``psycopg`` 3.

Both back ends are driven through the same primitives: explicit
``BEGIN``/``COMMIT``/``ROLLBACK``, statement execution, a migration lock, and
statement/lock timeouts. ``psycopg`` is imported lazily so ``import migrate``
works on a stdlib-only interpreter.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from contextlib import contextmanager

from .errors import LockTimeoutError, UsageError

__all__ = ["Dialect", "SQLiteDialect", "PostgresDialect", "detect", "lock_key"]

# VM instructions between timeout checks. Small enough to stay responsive,
# large enough that the callback is not measurable.
_PROGRESS_STEP = 20000
_PG_MODULES = ("psycopg", "psycopg_pool")


def lock_key(namespace: str) -> int:
    """Stable signed 64-bit key for a PostgreSQL advisory lock."""
    digest = hashlib.sha256(namespace.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _load_psycopg():
    try:
        import psycopg  # type: ignore
    except Exception:
        return None
    return psycopg


def looks_like_postgres(conn) -> bool:
    root = type(conn).__module__.split(".")[0]
    if root not in _PG_MODULES:
        return False
    return hasattr(conn, "execute") and hasattr(conn, "autocommit")


def detect(conn, *, name: str | None = None) -> "Dialect":
    """Bind *conn* to a dialect, auto-selected from its type unless overridden."""
    if name is not None:
        if name == "sqlite":
            return SQLiteDialect(conn)
        if name in ("postgres", "postgresql", "pg"):
            return PostgresDialect(conn)
        raise UsageError(f"unknown dialect {name!r}; expected 'sqlite' or 'postgres'")
    if isinstance(conn, sqlite3.Connection):
        return SQLiteDialect(conn)
    if looks_like_postgres(conn):
        return PostgresDialect(conn)
    raise UsageError(
        f"unsupported connection of type {type(conn).__module__}.{type(conn).__name__}: "
        "pass a stdlib sqlite3.Connection or a psycopg 3 Connection "
        "(or name the dialect explicitly)"
    )


class Dialect:
    """Driver contract used by the runner."""

    name = ""
    param = "?"
    #: Whether this back end offers a named lock that outlives a transaction.
    has_named_lock = False
    #: Whether invalid indexes can be dropped without blocking writes.
    has_concurrent_index = False

    def __init__(self, conn) -> None:
        self.conn = conn
        self.timed_out = False

    # -- transactions ---------------------------------------------------------
    def begin(self, *, exclusive: bool = False) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        raise NotImplementedError

    def rollback(self) -> None:
        raise NotImplementedError

    # -- execution ------------------------------------------------------------
    def execute(self, sql: str, params=None) -> None:
        raise NotImplementedError

    def query(self, sql: str, params=None) -> list[tuple]:
        raise NotImplementedError

    def scalar(self, sql: str, params=None):
        rows = self.query(sql, params)
        return rows[0][0] if rows else None

    def table_exists(self, name: str) -> bool:
        raise NotImplementedError

    def bind(self, sql: str) -> str:
        """Rewrite internal ``?`` placeholders to the driver's style.

        Engine-owned SQL only: no statement built here carries a literal ``?``.
        """
        return sql if self.param == "?" else sql.replace("?", self.param)

    # -- locking --------------------------------------------------------------
    def acquire_lock(self, namespace: str, timeout: float | None) -> None:
        raise NotImplementedError

    def release_lock(self, namespace: str) -> None:
        raise NotImplementedError

    # -- timeouts -------------------------------------------------------------
    @contextmanager
    def unit_timeouts(self, timeout: float | None, lock_timeout: float | None, *, local: bool):
        """Bound one migration unit: wall clock for statements, and lock waits."""
        yield

    def identity(self) -> str:
        """Human-readable name of the database behind this connection."""
        return ""

    # -- error classification -------------------------------------------------
    def is_unique_violation(self, exc: BaseException) -> bool:
        return False

    def is_lock_wait_failure(self, exc: BaseException) -> bool:
        return False

    def close(self) -> None:
        """Restore any connection state the engine changed."""


class SQLiteDialect(Dialect):
    """stdlib driver.

    There is no named lock, so writers are excluded by holding ``BEGIN
    IMMEDIATE`` for each unit of work: the first process to take the write lock
    wins and the others wait up to ``busy_timeout``. Session state
    (``isolation_level``, ``busy_timeout``) is saved and restored.
    """

    name = "sqlite"
    param = "?"
    has_named_lock = False
    has_concurrent_index = False

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__(conn)
        self._saved_isolation = conn.isolation_level
        # Manual control: with the default isolation_level, Python opens a
        # transaction only for DML, so DDL would autocommit and a "transactional"
        # migration would not be atomic.
        conn.isolation_level = None
        try:
            self._saved_busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        except sqlite3.Error:
            self._saved_busy = 0

    def begin(self, *, exclusive: bool = False) -> None:
        try:
            self.conn.execute("BEGIN IMMEDIATE" if exclusive else "BEGIN")
        except sqlite3.OperationalError as exc:
            if self.is_lock_wait_failure(exc):
                raise LockTimeoutError(
                    "another process holds the SQLite write lock; it did not release "
                    f"within busy_timeout ({exc})"
                ) from exc
            raise

    def commit(self) -> None:
        self.conn.execute("COMMIT")

    def rollback(self) -> None:
        try:
            self.conn.execute("ROLLBACK")
        except sqlite3.Error:
            # No transaction open (already rolled back by the driver).
            pass

    def execute(self, sql: str, params=None) -> None:
        sql = self.bind(sql)
        if params is None:
            self.conn.execute(sql)
        elif isinstance(params, dict):
            self.conn.execute(sql, params)
        else:
            self.conn.execute(sql, tuple(params))

    def query(self, sql: str, params=None) -> list[tuple]:
        cur = self.conn.execute(self.bind(sql), {} if params is None else params)
        return cur.fetchall()

    def table_exists(self, name: str) -> bool:
        rows = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchall()
        return bool(rows)

    def acquire_lock(self, namespace: str, timeout: float | None) -> None:
        if timeout is None:
            return
        ms = max(0, int(timeout * 1000))
        self.conn.execute(f"PRAGMA busy_timeout = {ms}")

    def release_lock(self, namespace: str) -> None:
        self.conn.execute(f"PRAGMA busy_timeout = {int(self._saved_busy)}")

    @contextmanager
    def unit_timeouts(self, timeout: float | None, lock_timeout: float | None, *, local: bool):
        """Abort a runaway unit using SQLite's progress callback.

        Lock waits are already bounded by ``busy_timeout`` from :meth:`acquire_lock`.
        """
        if timeout is None:
            yield
            return
        deadline = time.monotonic() + timeout

        def tick() -> int:
            if time.monotonic() > deadline:
                self.timed_out = True
                return 1
            return 0

        self.conn.set_progress_handler(tick, _PROGRESS_STEP)
        try:
            yield
        finally:
            self.conn.set_progress_handler(None, 0)

    def identity(self) -> str:
        rows = self.conn.execute("PRAGMA database_list").fetchall()
        return (rows[0][2] if rows and rows[0][2] else ":memory:")

    def is_unique_violation(self, exc: BaseException) -> bool:
        return isinstance(exc, sqlite3.IntegrityError) and "UNIQUE" in str(exc)

    def is_lock_wait_failure(self, exc: BaseException) -> bool:
        return isinstance(exc, sqlite3.OperationalError) and (
            "database is locked" in str(exc) or "database table is locked" in str(exc)
        )

    def close(self) -> None:
        try:
            self.conn.execute(f"PRAGMA busy_timeout = {int(self._saved_busy)}")
        except sqlite3.Error:
            pass
        self.conn.isolation_level = self._saved_isolation


class PostgresDialect(Dialect):
    """psycopg 3.

    Transaction control is taken over for the duration of a run so that a
    migration file can issue ``BEGIN``-sensitive statements and so that a
    non-transactional migration really autocommits. The caller's
    ``autocommit`` setting is restored by :meth:`close`.
    """

    name = "postgres"
    param = "%s"
    has_named_lock = True
    has_concurrent_index = True

    def __init__(self, conn) -> None:
        super().__init__(conn)
        self.psycopg = _load_psycopg()
        if self.psycopg is None:
            raise UsageError(
                "this connection looks like PostgreSQL but psycopg is not installed; "
                "install psycopg (v3) or pass dialect='sqlite' for SQLite"
            )
        self._saved_autocommit = bool(conn.autocommit)
        conn.autocommit = True

    def begin(self, *, exclusive: bool = False) -> None:
        self.conn.execute("BEGIN")

    def commit(self) -> None:
        self.conn.execute("COMMIT")

    def rollback(self) -> None:
        try:
            self.conn.execute("ROLLBACK")
        except Exception:
            pass

    def execute(self, sql: str, params=None) -> None:
        sql = self.bind(sql)
        if params is None:
            self.conn.execute(sql)
        elif isinstance(params, dict):
            self.conn.execute(sql, params)
        else:
            self.conn.execute(sql, tuple(params))

    def query(self, sql: str, params=None) -> list[tuple]:
        cur = self.conn.execute(self.bind(sql), {} if params is None else params)
        return cur.fetchall()

    def table_exists(self, name: str) -> bool:
        return self.conn.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is not None

    def acquire_lock(self, namespace: str, timeout: float | None) -> None:
        key = lock_key(namespace)
        if timeout is not None:
            self.conn.execute(f"SET lock_timeout = {max(1, int(timeout * 1000))}")
        try:
            self.conn.execute("SELECT pg_advisory_lock(%s)", (key,))
        except Exception as exc:
            self.conn.execute("RESET lock_timeout")
            if self.is_lock_wait_failure(exc):
                raise LockTimeoutError(
                    f"could not take the migration lock within {timeout:.3g}s; "
                    "another migration is holding it"
                ) from exc
            raise
        self.conn.execute("RESET lock_timeout")

    def release_lock(self, namespace: str) -> None:
        try:
            self.conn.execute("SELECT pg_advisory_unlock(%s)", (lock_key(namespace),))
        except Exception:
            pass

    @contextmanager
    def unit_timeouts(self, timeout: float | None, lock_timeout: float | None, *, local: bool):
        """``SET LOCAL`` inside a migration transaction, ``SET SESSION`` otherwise.

        ``statement_timeout`` bounds each statement rather than the whole file, so a
        multi-statement transactional file can outlast *timeout* in total.
        """
        scope = "LOCAL" if local else "SESSION"
        applied: list[str] = []
        try:
            if timeout is not None:
                self.conn.execute(f"SET {scope} statement_timeout = {max(1, int(timeout * 1000))}")
                applied.append("statement_timeout")
            if lock_timeout is not None:
                self.conn.execute(f"SET {scope} lock_timeout = {max(1, int(lock_timeout * 1000))}")
                applied.append("lock_timeout")
            yield
        finally:
            for name in applied:
                try:
                    self.conn.execute(f"RESET {name}")
                except Exception:
                    pass

    def identity(self) -> str:
        return self.conn.execute(
            "SELECT current_database() || '.' || current_schema()"
        ).fetchone()[0]

    def is_unique_violation(self, exc: BaseException) -> bool:
        errors = getattr(self.psycopg, "errors", None)
        cls = getattr(errors, "UniqueViolation", None) if errors else None
        if cls is not None and isinstance(exc, cls):
            return True
        return "duplicate key value" in str(exc)

    def is_lock_wait_failure(self, exc: BaseException) -> bool:
        return "lock timeout" in str(exc) or "canceling statement due to lock timeout" in str(
            exc
        )

    def close(self) -> None:
        try:
            self.conn.execute("RESET statement_timeout")
            self.conn.execute("RESET lock_timeout")
        except Exception:
            pass
        try:
            self.conn.autocommit = self._saved_autocommit
        except Exception:
            pass
