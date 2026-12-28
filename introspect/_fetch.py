"""Connection detection and catalog-query adapters.

``introspect`` never imports ``psycopg``: PostgreSQL support is optional and
purely duck-typed, so the package works with the standard library alone.
"""

from __future__ import annotations

from typing import Callable, Sequence

from ._errors import CatalogReadError, UnsupportedConnectionError
from ._util import DIALECT_POSTGRES, DIALECT_SQLITE, row_to_tuple

__all__ = ["Fetch", "make_fetch", "detect_dialect"]

FetchRows = Callable[[str, tuple], Sequence[object]]


class Fetch:
    """Executes read-only catalog queries and returns positional rows."""

    dialect: str

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        raise NotImplementedError


class _CallableFetch(Fetch):
    """Adapter for host-provided executors (for example a D1 test harness)."""

    def __init__(self, dialect: str, fetch: FetchRows) -> None:
        self.dialect = dialect
        self._fetch = fetch

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        try:
            rows = self._fetch(sql, tuple(params))
        except Exception as exc:  # host executors raise their own error types
            raise CatalogReadError(
                f"catalog query failed: {exc}\nquery: {sql}"
            ) from exc
        return [row_to_tuple(row) for row in rows]


class _DbapiFetch(Fetch):
    """Adapter for DB-API style connections and cursors."""

    def __init__(self, dialect: str, conn: object) -> None:
        self.dialect = dialect
        self._conn = conn

    def _bind(self, sql: str) -> str:
        # Catalog SQL is written with ``?`` placeholders. psycopg3 uses ``%s``
        # and the PostgreSQL statements below contain no literal percent signs.
        if self.dialect == DIALECT_POSTGRES:
            return sql.replace("?", "%s")
        return sql

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        execute = getattr(self._conn, "execute", None)
        if not callable(execute):
            raise UnsupportedConnectionError(
                f"the {self.dialect} object passed to pull() has no execute() method"
            )
        bound = self._bind(sql)
        arguments = tuple(params)
        try:
            cursor = (
                execute(bound) if not arguments else execute(bound, arguments)
            )
        except Exception as exc:  # driver-specific exception types
            raise CatalogReadError(
                f"catalog query failed: {exc}\nquery: {bound}"
            ) from exc
        try:
            fetchall = getattr(cursor, "fetchall", None)
            if callable(fetchall):
                rows = fetchall()
            else:  # pragma: no cover - unusual host executors
                rows = list(cursor)
        finally:
            close = getattr(cursor, "close", None)
            if callable(close) and cursor is not self._conn:
                close()
        return [row_to_tuple(row) for row in rows]


def _class_path(conn: object) -> list[str]:
    return [klass.__module__ or "" for klass in type(conn).__mro__]


def detect_dialect(conn: object) -> str:
    """Infer the dialect from the connection type.

    Raises :class:`UnsupportedConnectionError` when the type is unknown or
    asynchronous; callers can pass ``dialect=`` to ``pull`` to override.
    """
    modules = _class_path(conn)
    joined = " ".join(modules).lower()
    names = [klass.__name__ for klass in type(conn).__mro__]
    if "_async" in joined or "asyncpg" in joined or any(
        name.lower().startswith("async") for name in names
    ):
        raise UnsupportedConnectionError(
            "asynchronous connections are not supported by pull(); use a "
            "synchronous connection, or pass pull(conn, dialect=..., fetch=...) "
            "with a callable that runs the catalog queries"
        )
    for module in modules:
        root = module.split(".")[0]
        if root == "sqlite3":
            return DIALECT_SQLITE
        if root == "psycopg":
            return DIALECT_POSTGRES
    if module_is_sqlkit(modules):
        return DIALECT_SQLITE
    raise UnsupportedConnectionError(
        f"cannot determine the SQL dialect of {type(conn).__module__}."
        f"{type(conn).__name__}; pass pull(conn, dialect='sqlite' or 'postgres')"
    )


def module_is_sqlkit(modules: Sequence[str]) -> bool:
    """pysqlite3/pysqlite are SQLite under a different import name."""
    return any(m.split(".")[0] in {"pysqlite3", "pysqlite"} for m in modules)


def make_fetch(
    conn: object = None,
    *,
    dialect: str | None = None,
    fetch: FetchRows | None = None,
) -> Fetch:
    """Build a :class:`Fetch` from a connection, a host callable, or both."""
    if dialect is not None and dialect not in (DIALECT_SQLITE, DIALECT_POSTGRES):
        raise UnsupportedConnectionError(
            f"unknown dialect {dialect!r}; expected 'sqlite' or 'postgres'"
        )
    if fetch is not None:
        if dialect is None:
            raise UnsupportedConnectionError(
                "dialect is required when pulling through a fetch callable"
            )
        return _CallableFetch(dialect, fetch)
    if conn is None:
        raise UnsupportedConnectionError("pull() requires a connection or a fetch callable")
    return _DbapiFetch(dialect or detect_dialect(conn), conn)
