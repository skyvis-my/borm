"""Bloodflow migration engine (PLAN.md scope 14).

Ordered ``*.sql`` files applied against a live database, tracked in a checksummed
``_bloodflow_migrations`` history table.

Typical use::

    import sqlite3
    import migrate

    conn = sqlite3.connect("app.db")
    migrate.apply(conn, "migrations")        # bring the schema up to date
    print(migrate.status(conn, "migrations").summary())

Adopting a schema that already exists::

    migrate.baseline(conn, "migrations", target="0003_legacy")

Connections are used, never created or closed: the caller owns the transaction and
threading policy. ``sqlite3.Connection`` (stdlib) and ``psycopg`` 3 connections are
recognised automatically; psycopg is optional and imported lazily.

The engine takes over transaction control for the duration of a call and restores
the connection's prior settings afterwards.
"""

from __future__ import annotations

from ._dialect import Dialect, detect, lock_key
from ._files import Directives, Migration, checksum, discover, normalize
from ._history import HISTORY_TABLE, PROGRESS_TABLE, HistoryRow
from ._sqlsplit import Statement, split_statements
from .errors import (
    AmbiguousOrderError,
    BackfillNotConvergedError,
    ChecksumDriftError,
    DriftError,
    LockTimeoutError,
    MigrationFailureError,
    MissingFileDriftError,
    MigrateError,
    OutOfOrderError,
    RecoveryRequiredError,
    SourceError,
    StatementTimeoutError,
    UsageError,
)
from .runner import (
    ApplyRecord,
    ApplyResult,
    BaselineResult,
    Drift,
    Status,
    apply,
    baseline,
    recover,
    status,
)

__all__ = [
    # entry points
    "apply",
    "status",
    "baseline",
    "recover",
    # results
    "ApplyRecord",
    "ApplyResult",
    "BaselineResult",
    "Drift",
    "Status",
    "HistoryRow",
    # sources
    "Directives",
    "Migration",
    "Statement",
    "checksum",
    "discover",
    "normalize",
    "split_statements",
    # tables
    "HISTORY_TABLE",
    "PROGRESS_TABLE",
    # drivers
    "Dialect",
    "detect",
    "lock_key",
    # errors
    "MigrateError",
    "UsageError",
    "SourceError",
    "AmbiguousOrderError",
    "DriftError",
    "ChecksumDriftError",
    "MissingFileDriftError",
    "OutOfOrderError",
    "LockTimeoutError",
    "StatementTimeoutError",
    "MigrationFailureError",
    "RecoveryRequiredError",
    "BackfillNotConvergedError",
]

__version__ = "0.1.0"
