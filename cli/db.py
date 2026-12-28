"""Connections: `sqlite3` from the standard library, optional psycopg3 for Postgres.

No connection pooling, no ORM, no driver shims: the CLI hands a DBAPI connection
to the sibling scopes (`introspect.pull(conn)`, `migrate.apply(conn, directory)`)
and executes its own statements for `push` and `studio`.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import CliError
from .schema import DIALECT_D1, DIALECT_POSTGRES, DIALECT_SQLITE, normalize_dialect

PSYCOP_NOT_INSTALLED = "psycopg (PostgreSQL driver for Python 3) is not installed"

_MEMORY = ":memory:"


class DatabaseError(CliError):
    exit_code = 1


def dialect_from_url(url: str) -> str:
    if not url:
        return ""
    lowered = url.strip().lower()
    if "://" in lowered:
        scheme = lowered.split("://", 1)[0]
        if scheme.startswith("postgres"):
            return DIALECT_POSTGRES
        if scheme.startswith("sqlite") or scheme == "file":
            return DIALECT_SQLITE
        if scheme in ("mysql", "mariadb", "mssql", "oracle"):
            raise DatabaseError("unsupported connection scheme %r" % scheme,
                                hint="Bloodflow supports sqlite and postgresql URLs.")
        return ""
    return DIALECT_SQLITE


def parse_url(url: str, dialect: str = "") -> dict:
    """Classify a connection string without opening it."""
    raw = (url or "").strip()
    if not raw:
        raise DatabaseError(
            "no connection URL",
            hint="Pass --db-url, set the configured dbEnv variable, or add \"db\" to bloodflow.json.",
        )
    scheme = raw.split("://", 1)[0].lower() if "://" in raw else ""
    if scheme in ("postgres", "postgresql", "pgsql") or scheme.startswith("postgres"):
        target = re.sub(r"^\w+\+\w+://", "postgresql://", raw, count=1) if "+" in scheme else raw
        return {"driver": "psycopg", "dialect": DIALECT_POSTGRES, "url": target,
                "display": _redact(target), "path": ""}
    if scheme in ("mysql", "mariadb", "mssql", "oracle"):
        raise DatabaseError("unsupported connection scheme %r" % scheme, hint="Only sqlite and postgresql URLs are supported.")
    if scheme in ("sqlite", "sqlite3"):
        rest = raw.split("://", 1)[1] if "://" in raw else raw
        if rest.startswith("//"):
            rest = rest[2:]
        if rest.startswith("/"):
            rest = rest[1:]
        return _sqlite_target(rest or _MEMORY)
    if scheme == "file":
        return _sqlite_target(raw)
    if scheme:
        raise DatabaseError("unsupported connection scheme %r" % scheme, hint="Use a sqlite path or a postgresql:// URL.")
    return _sqlite_target(raw)


def _sqlite_target(value: str) -> dict:
    text = value.strip()
    memory = text == _MEMORY or ":memory:" in text
    if memory:
        return {"driver": "sqlite", "dialect": DIALECT_SQLITE, "url": _MEMORY, "display": ":memory:",
                "path": _MEMORY, "memory": True}
    if text.startswith("file:"):
        path = text[len("file:"):].split("?")[0]
        if path.startswith("//"):
            path = path[2:]
        return {"driver": "sqlite", "dialect": DIALECT_SQLITE, "url": text, "display": path,
                "path": path, "memory": False}
    return {"driver": "sqlite", "dialect": DIALECT_SQLITE, "url": "", "display": text,
            "path": text, "memory": False}


def _redact(url: str) -> str:
    def repl(match):
        return "%s://***@%s" % (match.group("scheme"), match.group("host"))

    return re.sub(r"(?P<scheme>\w+)://[^@]*@(?P<host>[^/?]+)", repl, url)


class Database:
    """Thin DBAPI wrapper with a stable surface for the CLI and Studio."""

    def __init__(self, conn, driver: str, dialect: str, display: str, path: str = "", read_only: bool = False):
        self.conn = conn
        self.driver = driver
        self.dialect = dialect
        self.display = display
        self.path = path
        self.read_only = read_only
        self.closed = False
        self._txn = False

    @property
    def is_sqlite(self) -> bool:
        return self.driver == "sqlite"

    def server_version(self) -> str:
        if self.is_sqlite:
            return "sqlite %s" % sqlite3.sqlite_version
        try:
            with self.conn.cursor() as cursor:
                cursor.execute("select version()")
                row = cursor.fetchone()
            return str(row[0]) if row else "unknown"
        except Exception:  # pragma: no cover - driver dependent
            return "unknown"

    def execute(self, sql: str, params=None):
        cursor = self.conn.cursor()
        try:
            if params:
                cursor.execute(sql, params)
            else:
                cursor.execute(sql)
            return cursor
        except Exception:
            cursor.close()
            raise

    def execute_statements(self, statements, use_transaction: bool = True) -> dict:
        """Run statements in order inside one transaction; roll back on the first error."""
        statements = list(statements)
        if not statements:
            return {"executed": 0, "failed": None, "transactional": False, "elapsedMs": 0.0}
        started = time.perf_counter()
        owns_transaction = use_transaction and not self.in_transaction
        if owns_transaction:
            self.begin()
        failed = None
        completed = 0
        try:
            for statement in statements:
                cursor = self.execute(statement)
                cursor.close()
                completed += 1
            if owns_transaction:
                self.commit()
        except Exception as exc:
            failed = {"sql": statement, "index": completed,
                      "error": "%s: %s" % (type(exc).__name__, exc)}
            if owns_transaction:
                self.rollback()
            completed = 0 if owns_transaction else completed
        return {
            "executed": completed,
            "failed": failed,
            "transactional": owns_transaction,
            "rolledBack": bool(failed) and owns_transaction,
            "elapsedMs": round((time.perf_counter() - started) * 1000.0, 3),
        }

    @property
    def in_transaction(self) -> bool:
        if self.is_sqlite:
            return bool(getattr(self.conn, "in_transaction", self._txn))
        return self._txn

    def begin(self) -> None:
        self.execute("begin").close()
        self._txn = True

    def commit(self) -> None:
        if self._txn:
            self.execute("commit").close()
            self._txn = False
            return
        try:
            self.conn.commit()
        except Exception:  # pragma: no cover - read-only connections
            pass

    def rollback(self) -> None:
        if self._txn:
            try:
                self.execute("rollback").close()
            except Exception:  # pragma: no cover - already unwound by the driver
                pass
            self._txn = False
            return
        try:
            self.conn.rollback()
        except Exception:  # pragma: no cover - read-only connections
            pass

    def query(self, sql: str, params=None) -> dict:
        started = time.perf_counter()
        cursor = self.execute(sql, params)
        try:
            columns = [d[0] for d in (cursor.description or [])]
            rows = [list(row) for row in cursor.fetchall()]
        finally:
            cursor.close()
        return {
            "columns": columns,
            "rows": rows,
            "rowCount": len(rows),
            "elapsedMs": round((time.perf_counter() - started) * 1000.0, 3),
        }

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.conn.close()
        except Exception:  # pragma: no cover - already closed by driver
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def describe(self) -> dict:
        return {
            "driver": self.driver,
            "dialect": self.dialect,
            "target": self.display,
            "readOnly": self.read_only,
            "server": self.server_version(),
        }


@contextmanager
def temp_sqlite(path=None):
    database = open_database(dialect=DIALECT_SQLITE, url=str(path or _MEMORY))
    try:
        yield database
    finally:
        database.close()


def open_database(dialect: str = "", url: str = "", root=None, read_only: bool = False,
                  allow_d1: bool = False, timeout: float = 10.0) -> Database:
    """Open a connection for `url`, checking it against the configured dialect."""
    requested = normalize_dialect(dialect, "config.dialect") if dialect else ""
    if requested == DIALECT_D1:
        if not allow_d1:
            raise DatabaseError(
                "D1 has no local CLI connection",
                hint="Use generate/plan/diff/check/export against D1 snapshots, or point --db-url at a local "
                     "sqlite file for verification. Live D1 belongs to scopes 10 (d1) and 16 (d1kit).",
            )
        requested = DIALECT_SQLITE
    parsed = parse_url(url)
    if requested and parsed["dialect"] != requested:
        raise DatabaseError(
            "connection URL is %s but the project dialect is %s" % (parsed["dialect"], requested),
            hint="Pass --db-url for the other database, or fix \"dialect\" in bloodflow.json.",
        )
    if parsed["driver"] == "sqlite":
        return _open_sqlite(parsed, root=root, read_only=read_only, timeout=timeout)
    return _open_psycopg(parsed, read_only=read_only)


def _open_sqlite(parsed: dict, root=None, read_only: bool = False, timeout: float = 10.0) -> Database:
    memory = bool(parsed.get("memory"))
    path = parsed.get("path") or _MEMORY
    if not memory:
        candidate = Path(path)
        if not candidate.is_absolute() and root:
            candidate = Path(root) / candidate
        if read_only and not candidate.is_file():
            raise DatabaseError("%s: database file not found" % candidate,
                                hint="Create it first: `bloodflow migrate --db-url %s`." % parsed["display"])
        candidate.parent.mkdir(parents=True, exist_ok=True)
        path = str(candidate)
    target, uri_mode = (path, False)
    if read_only and not memory:
        target, uri_mode = Path(path).resolve().as_uri() + "?mode=ro", True
    try:
        conn = sqlite3.connect(target, uri=uri_mode, isolation_level=None, timeout=timeout, check_same_thread=False)
    except sqlite3.Error as exc:
        raise DatabaseError("cannot open sqlite database %s (%s)" % (parsed["display"], exc)) from exc
    conn.text_factory = str
    return Database(conn, "sqlite", DIALECT_SQLITE, parsed["display"], path, read_only)


def _open_psycopg(parsed: dict, read_only: bool = False) -> Database:
    try:
        import psycopg  # type: ignore
    except ImportError as exc:
        raise DatabaseError(
            PSYCOP_NOT_INSTALLED,
            hint="Install psycopg 3 (`pip install \"psycopg[binary]\"`) to run online commands against PostgreSQL.",
        ) from exc
    version = str(getattr(psycopg, "__version__", ""))
    if version.startswith("2."):
        raise DatabaseError("psycopg2 is not supported", hint="Bloodflow uses psycopg 3 (import psycopg). Found %s." % version)
    try:
        conn = psycopg.connect(parsed["url"], autocommit=True, connect_timeout=10)
    except Exception as exc:
        raise DatabaseError("cannot connect to PostgreSQL (%s)" % exc) from exc
    if read_only:
        try:
            conn.execute("set transaction read only, isolation level repeatable read")
        except Exception as exc:  # pragma: no cover - server side policy
            conn.close()
            raise DatabaseError("cannot start a read-only transaction (%s)" % exc) from exc
    return Database(conn, "psycopg", DIALECT_POSTGRES, parsed["display"], "", read_only)
