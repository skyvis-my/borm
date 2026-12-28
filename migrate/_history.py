"""The ``_bloodflow_migrations`` history table and its bookkeeping.

Two tables are owned by the engine:

``_bloodflow_migrations``
    Append-only ledger of what has run. ``status`` distinguishes a finished
    ``applied`` row from ``pending`` (a run that stopped mid-way) and ``failed``
    (a statement that errored), which is what makes crash recovery detectable.

``_bloodflow_backfill_progress``
    Cursor store for resumable backfills. A row exists only while a backfill is
    unfinished, so it doubles as the "in flight" marker.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "HISTORY_TABLE",
    "PROGRESS_TABLE",
    "HistoryRow",
    "ensure_tables",
    "read_history",
    "next_batch",
    "record_pending",
    "record_applied",
    "record_failed",
    "record_baseline",
    "rechecksum",
    "delete_history",
    "read_progress",
    "reset_progress",
    "bump_progress",
    "finish_progress",
    "stamp",
]

HISTORY_TABLE = "_bloodflow_migrations"
PROGRESS_TABLE = "_bloodflow_backfill_progress"

_COLUMNS = (
    "migration_id",
    "checksum",
    "status",
    "kind",
    "started_at",
    "applied_at",
    "duration_ms",
    "attempts",
    "batch",
    "error",
)

_HISTORY_DDL = f"""CREATE TABLE IF NOT EXISTS {HISTORY_TABLE} (
  migration_id TEXT PRIMARY KEY,
  checksum     TEXT NOT NULL,
  status       TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'failed')),
  kind         TEXT NOT NULL CHECK (kind IN ('versioned', 'baseline', 'resumable')),
  started_at   TEXT NOT NULL,
  applied_at   TEXT,
  duration_ms  INTEGER,
  attempts     INTEGER NOT NULL DEFAULT 0,
  batch        INTEGER NOT NULL,
  error        TEXT
)"""

_PROGRESS_DDL = f"""CREATE TABLE IF NOT EXISTS {PROGRESS_TABLE} (
  migration_id TEXT PRIMARY KEY,
  cursor       TEXT NOT NULL,
  passes       INTEGER NOT NULL DEFAULT 0,
  updated_at   TEXT NOT NULL
)"""


@dataclass(frozen=True)
class HistoryRow:
    migration_id: str
    checksum: str
    status: str
    kind: str
    started_at: str
    applied_at: str | None
    duration_ms: int | None
    attempts: int
    batch: int
    error: str | None

    @property
    def finished(self) -> bool:
        return self.status == "applied"

    def to_dict(self) -> dict:
        return {
            "migration_id": self.migration_id,
            "checksum": self.checksum,
            "status": self.status,
            "kind": self.kind,
            "started_at": self.started_at,
            "applied_at": self.applied_at,
            "duration_ms": self.duration_ms,
            "attempts": self.attempts,
            "batch": self.batch,
            "error": self.error,
        }


def stamp(when) -> str:
    """Fixed-width UTC stamp so lexical ordering equals chronological ordering."""
    return when.isoformat(timespec="milliseconds")


def ensure_tables(d) -> None:
    """Create the engine's tables. Safe to call concurrently and repeatedly."""
    if not history_exists(d):
        d.execute(_HISTORY_DDL)
    if not d.table_exists(PROGRESS_TABLE):
        d.execute(_PROGRESS_DDL)


def history_exists(d) -> bool:
    return d.table_exists(HISTORY_TABLE)


def read_history(d) -> list[HistoryRow]:
    if not history_exists(d):
        return []
    rows = d.query(
        f"SELECT {', '.join(_COLUMNS)} FROM {HISTORY_TABLE} "
        "ORDER BY started_at, migration_id"
    )
    return [HistoryRow(*row) for row in rows]


def next_batch(d) -> int:
    if not history_exists(d):
        return 1
    current = d.scalar(f"SELECT MAX(batch) FROM {HISTORY_TABLE}")
    return int(current or 0) + 1


def record_pending(d, migration_id: str, checksum: str, kind: str, started_at: str, batch: int) -> None:
    """Claim a migration. A crash after this leaves a detectable ``pending`` row."""
    d.execute(
        f"""INSERT INTO {HISTORY_TABLE}
            (migration_id, checksum, status, kind, started_at, applied_at,
             duration_ms, attempts, batch, error)
            VALUES (?,?, 'pending', ?, ?, NULL, NULL, 1, ?, NULL)
            ON CONFLICT(migration_id) DO UPDATE SET
              checksum = excluded.checksum,
              status = 'pending',
              kind = excluded.kind,
              started_at = excluded.started_at,
              applied_at = NULL,
              duration_ms = NULL,
              attempts = {HISTORY_TABLE}.attempts + 1,
              batch = excluded.batch,
              error = NULL""",
        (migration_id, checksum, kind, started_at, batch),
    )


def record_applied(
    d, migration_id: str, checksum: str, kind: str, started_at: str,
    applied_at: str, duration_ms: int, batch: int,
) -> None:
    d.execute(
        f"""INSERT INTO {HISTORY_TABLE}
            (migration_id, checksum, status, kind, started_at, applied_at,
             duration_ms, attempts, batch, error)
            VALUES (?, ?, 'applied', ?, ?, ?, ?, 1, ?, NULL)
            ON CONFLICT(migration_id) DO UPDATE SET
              checksum = excluded.checksum,
              status = 'applied',
              kind = excluded.kind,
              applied_at = excluded.applied_at,
              duration_ms = excluded.duration_ms,
              error = NULL""",
        (migration_id, checksum, kind, started_at, applied_at, duration_ms, batch),
    )


def record_failed(
    d, migration_id: str, checksum: str, kind: str, started_at: str,
    duration_ms: int, batch: int, error: str,
) -> None:
    """Record why a migration stopped. ``attempts`` counts up on every retry."""
    d.execute(
        f"""INSERT INTO {HISTORY_TABLE}
            (migration_id, checksum, status, kind, started_at, applied_at,
             duration_ms, attempts, batch, error)
            VALUES (?, ?, 'failed', ?, ?, NULL, ?, 1, ?, ?)
            ON CONFLICT(migration_id) DO UPDATE SET
              checksum = excluded.checksum,
              status = 'failed',
              kind = excluded.kind,
              applied_at = NULL,
              duration_ms = excluded.duration_ms,
              attempts = {HISTORY_TABLE}.attempts + 1,
              batch = excluded.batch,
              error = excluded.error""",
        (migration_id, checksum, kind, started_at, duration_ms, batch, error),
    )


def record_baseline(
    d, migration_id: str, checksum: str, when: str, batch: int, kind: str = "baseline"
) -> None:
    """Record a file as applied without running it.

    Used by :func:`migrate.baseline` and by ``recover(action='mark_applied')``. The
    update branch keeps the row's original ``kind``: promoting an interrupted
    versioned migration should not relabel it as a baseline.
    """
    d.execute(
        f"""INSERT INTO {HISTORY_TABLE}
            (migration_id, checksum, status, kind, started_at, applied_at,
             duration_ms, attempts, batch, error)
            VALUES (?, ?, 'applied', ?, ?, ?, 0, 0, ?, NULL)
            ON CONFLICT(migration_id) DO UPDATE SET
              checksum = excluded.checksum,
              status = 'applied',
              started_at = excluded.started_at,
              applied_at = excluded.applied_at,
              duration_ms = 0,
              error = NULL""",
        (migration_id, checksum, kind, when, when, batch),
    )


def rechecksum(d, migration_id: str, checksum: str) -> None:
    """Accept an edited file as the truth for an already-applied migration."""
    d.execute(
        f"UPDATE {HISTORY_TABLE} SET checksum = ?, error = NULL WHERE migration_id = ?",
        (checksum, migration_id),
    )


def delete_history(d, migration_id: str) -> None:
    d.execute(f"DELETE FROM {HISTORY_TABLE} WHERE migration_id = ?", (migration_id,))


def read_progress(d, migration_id: str) -> str | None:
    if not d.table_exists(PROGRESS_TABLE):
        return None
    return d.scalar(
        f"SELECT cursor FROM {PROGRESS_TABLE} WHERE migration_id = ?", (migration_id,)
    )


def reset_progress(d, migration_id: str, cursor: str, when: str) -> None:
    d.execute(
        f"""INSERT INTO {PROGRESS_TABLE} (migration_id, cursor, passes, updated_at)
            VALUES (?,?,0,?)
            ON CONFLICT(migration_id) DO UPDATE SET
              cursor = excluded.cursor, passes = 0, updated_at = excluded.updated_at""",
        (migration_id, cursor, when),
    )


def bump_progress(d, migration_id: str, when: str) -> None:
    """Count a committed batch. The cursor value itself belongs to the migration SQL."""
    d.execute(
        f"UPDATE {PROGRESS_TABLE} SET passes = passes + 1, updated_at = ? "
        "WHERE migration_id = ?",
        (when, migration_id),
    )


def progress_rows(d) -> list[tuple[str, str, int, str]]:
    if not d.table_exists(PROGRESS_TABLE):
        return []
    return d.query(
        f"SELECT migration_id, cursor, passes, updated_at FROM {PROGRESS_TABLE} "
        "ORDER BY migration_id"
    )


def finish_progress(d, migration_id: str) -> None:
    d.execute(f"DELETE FROM {PROGRESS_TABLE} WHERE migration_id = ?", (migration_id,))
