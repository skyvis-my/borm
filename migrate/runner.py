"""Migration engine: ordered application, history, drift, locking and recovery.

The public entry points are re-exported from :mod:`migrate`:

* :func:`apply`    -- bring the database up to the files on disk
* :func:`status`   -- read-only report of what is applied, pending, drifted, broken
* :func:`baseline` -- adopt an existing schema by recording files as applied
* :func:`recover`  -- resolve a run that died part way through
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import _history as H
from ._dialect import detect
from ._files import Migration, discover
from ._sqlsplit import rewrite_named_placeholders
from .errors import (
    BackfillNotConvergedError,
    ChecksumDriftError,
    LockTimeoutError,
    MigrationFailureError,
    MissingFileDriftError,
    OutOfOrderError,
    RecoveryRequiredError,
    SourceError,
    StatementTimeoutError,
    UsageError,
)

__all__ = [
    "apply",
    "status",
    "baseline",
    "recover",
    "ApplyRecord",
    "ApplyResult",
    "BaselineResult",
    "Drift",
    "Status",
    "HISTORY_TABLE",
    "PROGRESS_TABLE",
]

HISTORY_TABLE = H.HISTORY_TABLE
PROGRESS_TABLE = H.PROGRESS_TABLE

LOCK_NAMESPACE = "bloodflow:migrate"
#: How long to wait for another migration's lock before giving up.
DEFAULT_LOCK_TIMEOUT = 30.0
#: Guard against a batch statement that never stops advancing the cursor.
DEFAULT_MAX_PASSES = 10_000

_CREATE_INDEX = re.compile(
    r'^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?'
    r'(?:"?([A-Za-z_][A-Za-z0-9_$]*)"?)',
    re.IGNORECASE,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class _Options:
    transactional: bool | None
    timeout: float | None
    lock_timeout: float
    allow_drift: bool
    allow_out_of_order: bool
    max_passes: int | None


@dataclass(frozen=True)
class Drift:
    """A disagreement between the history table and the files on disk."""

    kind: str  # 'checksum' | 'missing_file' | 'out_of_order'
    migration_id: str
    detail: str

    def to_dict(self) -> dict:
        return {"kind": self.kind, "migration_id": self.migration_id, "detail": self.detail}


@dataclass
class _Plan:
    migrations: list[Migration]
    rows: list[H.HistoryRow]
    applied: list[H.HistoryRow]
    pending: list[Migration]
    drift: list[Drift]
    out_of_order: list[Migration]
    interrupted: list[H.HistoryRow]
    failed: list[H.HistoryRow]
    blocked: list[tuple[Migration | None, H.HistoryRow, str]]
    last_applied_sequence: int

    @property
    def applied_ids(self) -> set[str]:
        return {r.migration_id for r in self.applied}


@dataclass
class ApplyRecord:
    """One migration that this call actually ran."""

    migration_id: str
    sequence: int
    kind: str
    duration_ms: int
    passes: int | None = None
    resumed: bool = False
    contended: bool = False

    def to_dict(self) -> dict:
        return {
            "migration_id": self.migration_id,
            "sequence": self.sequence,
            "kind": self.kind,
            "duration_ms": self.duration_ms,
            "passes": self.passes,
            "resumed": self.resumed,
        }


@dataclass
class ApplyResult:
    """Outcome of :func:`apply`."""

    batch: int
    applied: list[ApplyRecord] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    elapsed_ms: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.applied)

    def to_dict(self) -> dict:
        return {
            "batch": self.batch,
            "applied": [r.to_dict() for r in self.applied],
            "skipped": list(self.skipped),
            "lost": list(self.lost),
            "elapsed_ms": self.elapsed_ms,
        }

    def summary(self) -> str:
        ran = ", ".join(r.migration_id for r in self.applied) or "nothing"
        return (
            f"batch {self.batch}: applied {len(self.applied)} ({ran}); "
            f"skipped {len(self.skipped)}; {self.elapsed_ms} ms"
        )


@dataclass
class BaselineResult:
    """Outcome of :func:`baseline`."""

    baselined: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    target: str | None = None

    @property
    def up_to_date(self) -> bool:
        return not self.pending

    def to_dict(self) -> dict:
        return {
            "baselined": list(self.baselined),
            "already": list(self.already),
            "pending": list(self.pending),
            "target": self.target,
        }


@dataclass
class Status:
    """Read-only view of a database against a migration directory."""

    dialect: str
    database: str
    initialized: bool
    applied: list[H.HistoryRow]
    pending: list[Migration]
    failed: list[H.HistoryRow]
    interrupted: list[H.HistoryRow]
    backfills: list[tuple[str, str, int, str]]
    drift: list[Drift]
    out_of_order: list[Migration]

    @property
    def up_to_date(self) -> bool:
        """True only when the files and the history fully agree."""
        return not (
            self.pending or self.failed or self.interrupted
            or self.drift or self.out_of_order
        )

    @property
    def needs_recovery(self) -> bool:
        return bool(self.interrupted or self.failed)

    def to_dict(self) -> dict:
        return {
            "dialect": self.dialect,
            "database": self.database,
            "initialized": self.initialized,
            "history_table": HISTORY_TABLE,
            "up_to_date": self.up_to_date,
            "needs_recovery": self.needs_recovery,
            "applied": [r.to_dict() for r in self.applied],
            "pending": [m.migration_id for m in self.pending],
            "failed": [r.to_dict() for r in self.failed],
            "interrupted": [r.to_dict() for r in self.interrupted],
            "backfills": [
                {"migration_id": m, "cursor": c, "passes": p, "updated_at": u}
                for m, c, p, u in self.backfills
            ],
            "drift": [x.to_dict() for x in self.drift],
            "out_of_order": [m.migration_id for m in self.out_of_order],
        }

    def summary(self) -> str:
        lines = [
            f"{self.dialect} ({self.database}): {len(self.applied)} applied, "
            f"{len(self.pending)} pending"
        ]
        if not self.initialized:
            lines.append("  history table is missing; run apply() or baseline()")
        for row in self.applied:
            lines.append(f"  applied     {row.migration_id}  {row.checksum[:12]}")
        for mig in self.pending:
            lines.append(f"  pending     {mig.migration_id}")
        for row in self.failed:
            lines.append(
                f"  failed      {row.migration_id} (needs recover())  "
                f"{(row.error or '').splitlines()[0]}"
            )
        for row in self.interrupted:
            lines.append(f"  interrupted {row.migration_id} (needs recover())")
        for mig_id, cursor, passes, _ in self.backfills:
            lines.append(f"  backfill    {mig_id} at cursor {cursor!r} after {passes} passes")
        for item in self.drift:
            lines.append(f"  drift       {item.kind}: {item.migration_id} ({item.detail})")
        for mig in self.out_of_order:
            lines.append(f"  out of order {mig.migration_id}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------


def _plan(d, migrations: list[Migration], opts: _Options) -> _Plan:
    rows = H.read_history(d)
    by_row = {r.migration_id: r for r in rows}
    file_ids = {m.migration_id for m in migrations}
    applied = [r for r in rows if r.status == "applied"]
    applied_ids = {r.migration_id for r in applied}

    drift: list[Drift] = []
    for mig in migrations:
        row = by_row.get(mig.migration_id)
        if row is not None and row.status == "applied" and row.checksum != mig.checksum:
            drift.append(
                Drift(
                    "checksum",
                    mig.migration_id,
                    f"history {row.checksum[:12]}... file {mig.checksum[:12]}...",
                )
            )
    for row in rows:
        if row.migration_id not in file_ids:
            drift.append(Drift("missing_file", row.migration_id, "in history, no such .sql file"))

    pending = [m for m in migrations if m.migration_id not in applied_ids]
    last_applied_sequence = max(
        (m.sequence for m in migrations if m.migration_id in applied_ids), default=-1
    )
    out_of_order = [m for m in pending if m.sequence < last_applied_sequence]

    interrupted = [r for r in rows if r.status == "pending"]
    failed = [r for r in rows if r.status == "failed"]
    blocked: list[tuple[Migration | None, H.HistoryRow, str]] = []
    for row in interrupted + failed:
        mig = next((m for m in migrations if m.migration_id == row.migration_id), None)
        transactional = (
            opts.transactional if opts.transactional is not None
            else (mig.transactional if mig is not None else None)
        )
        resumable = row.kind == "resumable" or (mig is not None and mig.resumable)
        # Transactional work rolled back completely, so re-running it is safe. A
        # resumable backfill stores its own cursor, so resuming is safe. Anything
        # else may have left partial effects behind and needs a human decision.
        if mig is None or transactional is None or (not transactional and not resumable):
            blocked.append((mig, row, row.status))

    return _Plan(
        migrations=migrations,
        rows=rows,
        applied=applied,
        pending=pending,
        drift=drift,
        out_of_order=out_of_order,
        interrupted=interrupted,
        failed=failed,
        blocked=blocked,
        last_applied_sequence=last_applied_sequence,
    )


def _raise_for_plan(plan: _Plan, opts: _Options) -> None:
    """Refuse to run against an inconsistent tree, rather than half-applying it."""
    if plan.blocked:
        row = plan.blocked[0][1]
        raise RecoveryRequiredError(row.migration_id, row.status)
    if opts.allow_drift or not plan.drift:
        pass
    else:
        by_file = {m.migration_id: m for m in plan.migrations}
        for item in plan.drift:
            if item.kind != "checksum":
                continue
            row = next(r for r in plan.rows if r.migration_id == item.migration_id)
            raise ChecksumDriftError(
                item.migration_id, row.checksum, by_file[item.migration_id].checksum
            )
        missing = [i.migration_id for i in plan.drift if i.kind == "missing_file"]
        if missing:
            raise MissingFileDriftError(missing)
    if not opts.allow_out_of_order and plan.out_of_order:
        first = plan.out_of_order[0]
        raise OutOfOrderError(first.migration_id, first.sequence, plan.last_applied_sequence)


# ---------------------------------------------------------------------------
# statement execution
# ---------------------------------------------------------------------------


def _statements(d, mig: Migration, params: dict | None) -> None:
    for index, st in enumerate(mig.statements):
        text = st.text
        bind = None
        if params is not None:
            if d.name == "postgres":
                text = rewrite_named_placeholders(
                    text, {"cursor", "migration_id"}, origin=mig.filename
                )
                bind = params if "%(" in text else None
            else:
                bind = params if ":cursor" in text or ":migration_id" in text else None
        try:
            d.execute(text, bind)
        except Exception as exc:  # driver exception type depends on the driver
            raise MigrationFailureError(mig.migration_id, index, text, st.line, exc) from exc


def _ensure_tables(d) -> None:
    """Create the history tables, reporting a busy database as a lock timeout."""
    try:
        H.ensure_tables(d)
    except Exception as exc:
        if d.is_lock_wait_failure(exc):
            raise LockTimeoutError(
                f"cannot write {H.HISTORY_TABLE}: another writer holds the database"
            ) from exc
        raise


def _timeouts(mig: Migration, opts: _Options) -> tuple[float | None, float]:
    """A file's own directive wins; the caller's argument is the default for the rest.

    Both are seconds. A migration that legitimately needs minutes states it in the file, so
    a run-wide cap does not have to be raised for everybody else.
    """
    declared = mig.directives
    return (
        opts.timeout if declared.timeout is None else declared.timeout,
        opts.lock_timeout if declared.lock_timeout is None else declared.lock_timeout,
    )


def _ms(clock: float) -> int:
    return int((time.monotonic() - clock) * 1000)


def _classify(d, mig: Migration, failure: BaseException, timeout: float | None) -> BaseException:
    """Turn a raw driver error into the error the operator can act on."""
    cause = failure.cause if isinstance(failure, MigrationFailureError) else failure
    line = failure.line if isinstance(failure, MigrationFailureError) else 0
    if getattr(d, "timed_out", False):
        return StatementTimeoutError(
            f"{mig.migration_id}: aborted for exceeding the {timeout:.3g}s limit (line {line})"
        )
    if "statement timeout" in str(cause):
        return StatementTimeoutError(
            f"{mig.migration_id}: exceeded the {timeout:.3g}s limit (line {line}): {cause}"
        )
    if d.is_lock_wait_failure(cause):
        return LockTimeoutError(
            f"{mig.migration_id}: blocked on a lock at line {line}: {cause}"
        )
    return failure


def _index_names(mig: Migration) -> list[str]:
    return [m.group(1) for m in (_CREATE_INDEX.match(s.code) for s in mig.statements) if m]


def _drop_invalid_indexes(d, mig: Migration) -> None:
    """Clear an index left invalid by an interrupted CREATE INDEX CONCURRENTLY."""
    names = _index_names(mig)
    if not names or not d.has_concurrent_index:
        return
    placeholders = ", ".join([d.param] * len(names))
    rows = d.query(
        "SELECT c.relname FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
        f"WHERE c.relname IN ({placeholders}) AND NOT i.indisvalid",
        names,
    )
    for (relname,) in rows:
        d.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{relname}"')


# ---------------------------------------------------------------------------
# applying one migration
# ---------------------------------------------------------------------------


def _record_failure(d, mig, batch, started_at, duration, error: BaseException) -> None:
    """Persist why a migration stopped, without masking the original error."""
    try:
        H.record_failed(
            d, mig.migration_id, mig.checksum,
            "resumable" if mig.resumable else "versioned",
            started_at, duration, batch, f"{type(error).__name__}: {error}",
        )
    except Exception:
        # A bookkeeping failure must not replace the real reason the run stopped.
        pass


def _apply_transactional(d, mig: Migration, opts: _Options, batch: int) -> ApplyRecord:
    """One migration, one transaction: every statement or none of it."""
    started_at = H.stamp(_now())
    clock = time.monotonic()
    kind = "resumable" if mig.resumable else "versioned"
    d.timed_out = False
    timeout, lock_timeout = _timeouts(mig, opts)
    acquired = False
    d.begin(exclusive=True)
    acquired = True
    try:
        # Re-read under the write lock: a concurrent worker may have applied this
        # file while this process waited.
        rows = d.query(
            f"SELECT status FROM {HISTORY_TABLE} WHERE migration_id = {d.param}",
            (mig.migration_id,),
        )
        if rows and rows[0][0] == "applied":
            d.commit()
            return ApplyRecord(mig.migration_id, mig.sequence, kind, 0, contended=True)
        H.record_pending(d, mig.migration_id, mig.checksum, kind, started_at, batch)
        with d.unit_timeouts(timeout, lock_timeout, local=True):
            _statements(d, mig, None)
        applied_at = H.stamp(_now())
        duration = int((time.monotonic() - clock) * 1000)
        H.record_applied(
            d, mig.migration_id, mig.checksum, kind, started_at, applied_at, duration, batch
        )
        d.commit()
    except BaseException as exc:
        # The pending row and every statement effect disappear with the rollback,
        # so the next run starts from the state before this attempt.
        d.rollback()
        error = _classify(d, mig, exc, timeout)
        if acquired:
            _record_failure(d, mig, batch, started_at, _ms(clock), error)
        raise error from exc
    return ApplyRecord(mig.migration_id, mig.sequence, kind, duration)


def _apply_non_transactional(d, mig: Migration, opts: _Options, batch: int) -> ApplyRecord:
    """Each statement commits on its own, for operations that cannot be in a block."""
    started_at = H.stamp(_now())
    clock = time.monotonic()
    d.timed_out = False
    timeout, lock_timeout = _timeouts(mig, opts)
    attempted = False
    try:
        H.record_pending(d, mig.migration_id, mig.checksum, "versioned", started_at, batch)
    except BaseException as exc:
        # Nothing was committed, so there is no attempt for the history to explain.
        raise _classify(d, mig, exc, timeout) from exc
    attempted = True
    try:
        with d.unit_timeouts(timeout, lock_timeout, local=False):
            _drop_invalid_indexes(d, mig)
            _statements(d, mig, None)
    except BaseException as exc:
        error = _classify(d, mig, exc, timeout)
        if attempted:
            _record_failure(d, mig, batch, started_at, _ms(clock), error)
        raise error from exc
    applied_at = H.stamp(_now())
    duration = int((time.monotonic() - clock) * 1000)
    H.record_applied(
        d, mig.migration_id, mig.checksum, "versioned", started_at, applied_at, duration, batch
    )
    return ApplyRecord(mig.migration_id, mig.sequence, "versioned", duration)


def _apply_resumable(d, mig: Migration, opts: _Options, batch: int) -> ApplyRecord:
    """Run a backfill one committed batch at a time, until its cursor stops moving."""
    started_at = H.stamp(_now())
    clock = time.monotonic()
    migration_id = mig.migration_id
    limit = mig.max_passes or opts.max_passes or DEFAULT_MAX_PASSES
    timeout, lock_timeout = _timeouts(mig, opts)
    d.timed_out = False

    # Where to start has to be decided under the write lock. Reading it beforehand would
    # let a second worker reset a cursor another worker is already advancing, and either
    # worker could redo committed work or lose the other's progress.
    acquired = False
    d.begin(exclusive=True)
    acquired = True
    try:
        rows = d.query(
            f"SELECT status FROM {HISTORY_TABLE} WHERE migration_id = {d.param}",
            (migration_id,),
        )
        if rows and rows[0][0] == "applied":
            d.commit()
            return ApplyRecord(migration_id, mig.sequence, "resumable", 0, contended=True)
        cursor = H.read_progress(d, migration_id)
        resumed = cursor is not None
        if cursor is None:
            cursor = mig.initial_cursor
            H.reset_progress(d, migration_id, cursor, H.stamp(_now()))
        H.record_pending(d, migration_id, mig.checksum, "resumable", started_at, batch)
        d.commit()
    except BaseException as exc:
        d.rollback()
        error = _classify(d, mig, exc, timeout)
        if acquired:
            _record_failure(d, mig, batch, started_at, _ms(clock), error)
        raise error from exc

    passes = 0
    while passes < limit:
        acquired = False
        d.begin(exclusive=True)
        acquired = True
        try:
            with d.unit_timeouts(timeout, lock_timeout, local=True):
                # Re-read inside the transaction: another worker may have applied the file
                # or advanced the cursor while this batch waited for the lock. Continuing
                # from a local cursor instead would redo committed work.
                applied = d.query(
                    f"SELECT status FROM {HISTORY_TABLE} WHERE migration_id = {d.param}",
                    (migration_id,),
                )
                if applied and applied[0][0] == "applied":
                    d.commit()
                    return ApplyRecord(
                        migration_id, mig.sequence, "resumable", 0, passes, resumed, True
                    )
                before = H.read_progress(d, migration_id)
                before = cursor if before is None else before
                _statements(d, mig, {"cursor": before, "migration_id": migration_id})
                after = H.read_progress(d, migration_id)
                H.bump_progress(d, migration_id, H.stamp(_now()))
            d.commit()
        except BaseException as exc:
            d.rollback()
            error = _classify(d, mig, exc, timeout)
            if acquired:
                _record_failure(d, mig, batch, started_at, _ms(clock), error)
            raise error from exc
        passes += 1
        cursor = after if after is not None else before
        if cursor == before:
            break
    else:
        duration = int((time.monotonic() - clock) * 1000)
        error = BackfillNotConvergedError(migration_id, passes, cursor)
        _record_failure(d, mig, batch, started_at, duration, error)
        raise error

    applied_at = H.stamp(_now())
    duration = int((time.monotonic() - clock) * 1000)
    H.record_applied(
        d, migration_id, mig.checksum, "resumable", started_at, applied_at, duration, batch
    )
    H.finish_progress(d, migration_id)
    return ApplyRecord(migration_id, mig.sequence, "resumable", duration, passes, resumed)


def _apply_one(d, mig: Migration, opts: _Options, batch: int) -> ApplyRecord:
    if mig.resumable:
        return _apply_resumable(d, mig, opts, batch)
    transactional = (
        mig.transactional if opts.transactional is None else opts.transactional
    )
    if transactional:
        return _apply_transactional(d, mig, opts, batch)
    return _apply_non_transactional(d, mig, opts, batch)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def _options(transactional, timeout, lock_timeout, allow_drift, allow_out_of_order, max_passes):
    if transactional is not None and not isinstance(transactional, bool):
        raise UsageError("transactional must be True, False, or None")
    for name, value in (("timeout", timeout), ("lock_timeout", lock_timeout)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0
        ):
            raise UsageError(f"{name} must be a positive number of seconds or None")
    if max_passes is not None and (
        isinstance(max_passes, bool) or not isinstance(max_passes, int) or max_passes < 1
    ):
        raise UsageError("max_passes must be an integer of at least 1")
    return _Options(
        transactional=transactional,
        timeout=timeout,
        lock_timeout=DEFAULT_LOCK_TIMEOUT if lock_timeout is None else lock_timeout,
        allow_drift=allow_drift,
        allow_out_of_order=allow_out_of_order,
        max_passes=max_passes,
    )


def apply(
    conn,
    directory: str,
    *,
    transactional: bool | None = None,
    timeout: float | None = None,
    lock_timeout: float | None = DEFAULT_LOCK_TIMEOUT,
    allow_drift: bool = False,
    allow_out_of_order: bool = False,
    max_passes: int | None = None,
    dialect: str | None = None,
) -> ApplyResult:
    """Apply every pending ``*.sql`` in *directory*, oldest first.

    Files already in the history are skipped, so repeated calls are no-ops. A
    transactional migration that fails is rolled back and recorded as failed, then
    retried by the next call. A non-transactional migration that was interrupted
    blocks further applies until :func:`recover` resolves it.

    *transactional* overrides every file's policy; *timeout* bounds one migration;
    *lock_timeout* bounds the wait to run at all; *allow_drift* and
    *allow_out_of_order* turn those checks into warnings recorded by :func:`status`.
    """
    migrations = discover(directory)
    opts = _options(transactional, timeout, lock_timeout, allow_drift,
                    allow_out_of_order, max_passes)
    d = detect(conn, name=dialect)
    clock = time.monotonic()
    try:
        d.acquire_lock(LOCK_NAMESPACE, opts.lock_timeout)
        try:
            _ensure_tables(d)
            plan = _plan(d, migrations, opts)
            _raise_for_plan(plan, opts)
            batch = H.next_batch(d)
            result = ApplyResult(
                batch=batch,
                skipped=[m.migration_id for m in migrations if m.migration_id in plan.applied_ids],
            )
            for mig in plan.pending:
                record = _apply_one(d, mig, opts, batch)
                if record.contended:
                    result.lost.append(mig.migration_id)
                else:
                    result.applied.append(record)
            result.elapsed_ms = int((time.monotonic() - clock) * 1000)
            return result
        finally:
            d.release_lock(LOCK_NAMESPACE)
    finally:
        d.close()


def status(conn, directory: str, *, dialect: str | None = None) -> Status:
    """Report applied, pending, drifted and broken migrations. Never writes."""
    migrations = discover(directory)
    d = detect(conn, name=dialect)
    try:
        opts = _options(None, None, None, True, True, None)
        plan = _plan(d, migrations, opts)
        return Status(
            dialect=d.name,
            database=d.identity(),
            initialized=H.history_exists(d),
            applied=plan.applied,
            pending=plan.pending,
            failed=plan.failed,
            interrupted=plan.interrupted,
            backfills=H.progress_rows(d),
            drift=plan.drift,
            out_of_order=plan.out_of_order,
        )
    finally:
        d.close()


def baseline(
    conn,
    directory: str,
    *,
    target: str | None = None,
    dialect: str | None = None,
    lock_timeout: float | None = DEFAULT_LOCK_TIMEOUT,
) -> BaselineResult:
    """Record files as applied without executing them.

    Use this when the schema already exists (provisioned elsewhere, restored from a
    snapshot, or legacy tooling) and the history table has to catch up. Every row
    keeps the file's real checksum, so drift detection still works afterwards.
    *target* stops at that migration id inclusive and leaves the rest pending.
    """
    migrations = discover(directory)
    d = detect(conn, name=dialect)
    try:
        d.acquire_lock(LOCK_NAMESPACE, lock_timeout)
        try:
            _ensure_tables(d)
            rows = H.read_history(d)
            applied_ids = {r.migration_id for r in rows if r.status == "applied"}
            uncommitted = [r for r in rows if r.status != "applied"]
            if uncommitted:
                raise RecoveryRequiredError(uncommitted[0].migration_id, uncommitted[0].status)
            chosen = migrations
            if target is not None:
                index = next(
                    (i for i, m in enumerate(migrations) if m.migration_id == target), None
                )
                if index is None:
                    raise SourceError(
                        f"baseline target {target!r} is not a file in {directory}"
                    )
                chosen = migrations[: index + 1]
            result = BaselineResult(target=target)
            batch = H.next_batch(d)
            when = H.stamp(_now())
            d.begin(exclusive=True)
            try:
                for mig in chosen:
                    if mig.migration_id in applied_ids:
                        result.already.append(mig.migration_id)
                        continue
                    H.record_baseline(d, mig.migration_id, mig.checksum, when, batch)
                    result.baselined.append(mig.migration_id)
                d.commit()
            except BaseException:
                d.rollback()
                raise
            seen = set(result.baselined) | set(result.already)
            result.pending = [m.migration_id for m in migrations if m.migration_id not in seen]
            return result
        finally:
            d.release_lock(LOCK_NAMESPACE)
    finally:
        d.close()


def recover(
    conn,
    directory: str,
    *,
    action: str,
    migration_id: str | None = None,
    dialect: str | None = None,
    lock_timeout: float | None = DEFAULT_LOCK_TIMEOUT,
) -> list[str]:
    """Resolve a migration stuck as ``pending`` or ``failed``.

    ``retry``
        Forget the record so the next :func:`apply` runs the file again. On
        PostgreSQL this also drops indexes the file creates that were left invalid
        by an interrupted concurrent build, which is what otherwise blocks a re-run.
    ``mark_applied``
        Accept the partial work as complete: record the file as applied with its
        current checksum.
    ``rechecksum``
        Accept an edited *applied* file: overwrite the recorded checksum with the
        file's current one, clearing checksum drift. Use this only when the edit
        cannot change the resulting schema, since the database is not touched.

    *migration_id* limits the action to one file; without it every broken row is
    resolved the same way.
    """
    if action not in ("retry", "mark_applied", "rechecksum"):
        raise UsageError("action must be 'retry', 'mark_applied' or 'rechecksum'")
    migrations = discover(directory)
    by_file = {m.migration_id: m for m in migrations}
    d = detect(conn, name=dialect)
    try:
        if not H.history_exists(d):
            raise UsageError(f"no {HISTORY_TABLE} table to recover")
        d.acquire_lock(LOCK_NAMESPACE, lock_timeout)
        try:
            rows = H.read_history(d)
            if action == "rechecksum":
                targets = [
                    r for r in rows
                    if r.migration_id in by_file and r.checksum != by_file[r.migration_id].checksum
                ]
                empty_reason = "does not differ from its file; nothing to rechecksum"
            else:
                targets = [r for r in rows if r.status != "applied"]
                empty_reason = "is not pending or failed; nothing to recover"
            if migration_id is not None:
                targets = [r for r in targets if r.migration_id == migration_id]
                if not targets:
                    raise UsageError(f"{migration_id} {empty_reason}")
            broken = targets
            resolved: list[str] = []
            batch = H.next_batch(d)
            when = H.stamp(_now())
            for row in broken:
                mig = by_file.get(row.migration_id)
                if action == "rechecksum":
                    if mig is None:
                        raise UsageError(
                            f"{row.migration_id} has no file to take a checksum from"
                        )
                    d.begin(exclusive=True)
                    try:
                        H.rechecksum(d, row.migration_id, mig.checksum)
                        d.commit()
                    except BaseException:
                        d.rollback()
                        raise
                    resolved.append(row.migration_id)
                    continue
                if action == "retry" and mig is not None and mig.concurrent_index:
                    _drop_invalid_indexes(d, mig)
                d.begin(exclusive=True)
                try:
                    if action == "retry":
                        keeps_cursor = mig.resumable if mig is not None else row.kind == "resumable"
                        if not keeps_cursor:
                            H.finish_progress(d, row.migration_id)
                        H.delete_history(d, row.migration_id)
                    else:
                        checksum = mig.checksum if mig is not None else row.checksum
                        H.record_baseline(
                            d, row.migration_id, checksum, when, batch, kind=row.kind
                        )
                        H.finish_progress(d, row.migration_id)
                    d.commit()
                except BaseException:
                    d.rollback()
                    raise
                resolved.append(row.migration_id)
            return resolved
        finally:
            d.release_lock(LOCK_NAMESPACE)
    finally:
        d.close()
