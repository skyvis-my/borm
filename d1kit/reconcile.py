"""Deciding what actually happened when a write's outcome was lost.

A D1 batch is one transaction, so a migration either landed completely or not at
all.  When the HTTP response is lost (timeout, connection reset, 5xx) that is no
longer knowable from the response, so d1kit probes the database instead:

1. the history row for the migration, and
2. the objects the migration creates, read from ``sqlite_master``.

Those two signals distinguish *committed* (row present) from *not committed*
(neither row nor objects present) from *inconsistent* (objects present but no
row), and the last case is an atomicity violation that must stop the run rather
than be retried over.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .database import Database
from .errors import AtomicityViolation
from .history import HistoryRecord, MigrationHistory
from .migrations import Migration
from .sqlsplit import object_names

__all__ = [
    "MigrationState",
    "ReconciliationReport",
    "reconcile",
    "reconcile_step",
    "objects_present",
    "detect_inconsistencies",
    "require_consistent",
    "COMMITTED",
    "NOT_COMMITTED",
    "INCONSISTENT",
]

#: Possible proven states for one migration after a lost response.
COMMITTED = "committed"
NOT_COMMITTED = "not_committed"
INCONSISTENT = "inconsistent"


@dataclass(frozen=True)
class MigrationState:
    """What the database says about one migration."""

    name: str
    state: str
    record: HistoryRecord | None = None
    created_objects: tuple[tuple[str, str], ...] = ()
    present_objects: tuple[tuple[str, str], ...] = ()
    checksum_matches: bool = False

    @property
    def committed(self) -> bool:
        return self.state == COMMITTED

    @property
    def inconsistent(self) -> bool:
        return self.state == INCONSISTENT


@dataclass(frozen=True)
class ReconciliationReport:
    """Reconciled state for a set of migrations."""

    states: tuple[MigrationState, ...]
    history_table: str
    target: str
    notes: tuple[str, ...] = field(default_factory=tuple)

    def by_name(self) -> dict[str, MigrationState]:
        return {state.name: state for state in self.states}

    @property
    def committed(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.states if s.committed)

    @property
    def not_committed(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.states if s.state == NOT_COMMITTED)

    @property
    def inconsistent(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.states if s.inconsistent)

    def summary(self) -> str:
        return (
            f"{self.target} history {self.history_table}: "
            f"{len(self.committed)} committed, {len(self.not_committed)} not committed, "
            f"{len(self.inconsistent)} inconsistent"
        )


def objects_present(db: Database, objects: Sequence[tuple[str, str]]) -> set[tuple[str, str]]:
    """Which ``(type, name)`` objects exist right now, per ``sqlite_master``."""
    if not objects:
        return set()
    wanted = {(kind, name) for kind, name in objects}
    rows = db.all("SELECT type, name FROM sqlite_master")
    existing = {(str(row["type"]), str(row["name"])) for row in rows}
    return wanted & existing


def reconcile_step(db: Database, history: MigrationHistory, migration: Migration) -> MigrationState:
    """Classify one migration as committed / not committed / inconsistent."""
    created = tuple(object_names(migration.statements))
    present = objects_present(db, created)
    record = history.by_name().get(migration.name)

    if record is not None:
        matches = record.checksum == migration.checksum
        return MigrationState(
            name=migration.name,
            state=COMMITTED,
            record=record,
            created_objects=created,
            present_objects=tuple(sorted(present)),
            checksum_matches=matches,
        )
    if present:
        return MigrationState(
            name=migration.name,
            state=INCONSISTENT,
            record=None,
            created_objects=created,
            present_objects=tuple(sorted(present)),
            checksum_matches=False,
        )
    return MigrationState(
        name=migration.name,
        state=NOT_COMMITTED,
        record=None,
        created_objects=created,
        present_objects=(),
        checksum_matches=False,
    )


def reconcile(
    db: Database,
    history: MigrationHistory,
    migrations: Sequence[Migration],
) -> ReconciliationReport:
    """Probe the database for each migration's real state."""
    history.refresh()
    states = tuple(reconcile_step(db, history, migration) for migration in migrations)
    return ReconciliationReport(
        states=states,
        history_table=history.table_name,
        target=db.label,
    )


def detect_inconsistencies(
    db: Database,
    history: MigrationHistory,
    migrations: Sequence[Migration],
) -> list[str]:
    """Human-readable list of history/schema inconsistencies (empty is healthy).

    Covers the cases a real project hits: an applied migration whose file was
    edited, a history row with no file (drift), a file recorded twice, and
    objects created without a history row.
    """
    problems: list[str] = []
    records = history.records()
    by_name = {record.name: record for record in records}
    files = {migration.name: migration for migration in migrations}

    for name, migration in files.items():
        record = by_name.get(name)
        if record is not None and record.checksum and record.checksum != migration.checksum:
            problems.append(
                f"{name}: history checksum {record.checksum[:12]}… does not match file "
                f"checksum {migration.checksum[:12]}…"
            )
    for name in by_name:
        if name not in files:
            problems.append(f"{name}: recorded as applied in {history.table_name} but no file exists")
    if len(by_name) != len(records):
        problems.append(f"{history.table_name} contains duplicate history rows")

    created_any: list[tuple[str, str]] = []
    for migration in migrations:
        if migration.name in by_name:
            continue
        created_any.extend(object_names(migration.statements))
    stray = objects_present(db, created_any)
    if stray:
        names = ", ".join(f"{kind} {name}" for kind, name in sorted(stray))
        problems.append(
            f"objects exist without a history row (partial apply or manual change): {names}"
        )
    return problems


def require_consistent(report: ReconciliationReport) -> None:
    """Raise :class:`AtomicityViolation` if any migration looks partly applied."""
    bad = report.inconsistent
    if bad:
        raise AtomicityViolation(
            "atomicity violation detected for: " + ", ".join(bad)
            + "; objects exist without history rows, so the previous transaction cannot "
              "be assumed rolled back"
        )
