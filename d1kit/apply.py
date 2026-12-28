"""Applying a plan so that each migration commits together with its history row.

Every step is one transaction: the migration's own statements followed by the
``_bloodflow_migrations`` INSERT.  A migration therefore never appears without
its history row, and a history row never appears without its migration — both
half-states are prevented by construction rather than repaired afterwards.

The interesting failure is the *lost response* on a remote run: the batch may
have committed.  The applier never replays blindly.  It reconciles through
:mod:`d1kit.reconcile`, and only continues when the database proves what
happened.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .database import BatchResult, Database, OutcomeUnknown, TransactionFailed
from .errors import (
    AtomicityViolation,
    D1KitError,
    MigrationApplyError,
    RecoveryRequiredError,
)
from .history import MigrationHistory
from .planner import MigrationPlan, PlanStep
from .reconcile import reconcile, reconcile_step

__all__ = ["StepResult", "ApplyReport", "MigrationApplier", "apply_plan", "plan_and_apply"]


@dataclass(frozen=True)
class StepResult:
    """Result of one plan step."""

    key: str
    names: tuple[str, ...]
    status: str  # applied | failed | unknown | planned | skipped
    statements: int = 0
    duration_ms: float = 0.0
    error: str | None = None
    failed_index: int | None = None
    atomic: bool = True
    reconciled: bool = False
    replayed: bool = False
    verified_not_applied: bool = False
    notes: tuple[str, ...] = ()

    @property
    def applied(self) -> bool:
        return self.status == "applied"


@dataclass(frozen=True)
class ApplyReport:
    """Outcome of a whole apply run."""

    steps: tuple[StepResult, ...]
    target: str
    history_table: str
    dry_run: bool = False
    stopped: bool = False
    duration_ms: float = 0.0
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def applied_names(self) -> tuple[str, ...]:
        return tuple(name for step in self.steps for name in step.names if step.applied)

    @property
    def planned_names(self) -> tuple[str, ...]:
        return tuple(name for step in self.steps for name in step.names if step.status == "planned")

    @property
    def failed(self) -> StepResult | None:
        return next((s for s in self.steps if s.status in {"failed", "unknown"}), None)

    @property
    def ok(self) -> bool:
        return self.failed is None

    def summary(self) -> str:
        total = self.stats.get("pending", len(self.applied_names))
        verb = "planned" if self.dry_run else "applied"
        lines = [f"{verb} {len(self.applied_names)} of {total} migration(s) on {self.target}"]
        for step in self.steps:
            mark = {
                "applied": "ok  ",
                "planned": "plan",
                "failed": "FAIL",
                "unknown": "??  ",
                "skipped": "skip",
            }.get(step.status, step.status)
            extra = "" if step.atomic else " [non-atomic]"
            if step.reconciled:
                extra += " [reconciled]"
            if step.replayed:
                extra += " [replayed]"
            lines.append(f"  {mark} {', '.join(step.names)}{extra}")
            if step.error:
                lines.append(f"       {step.error}")
        return "\n".join(lines)

    def raise_for_pending_recovery(self) -> None:
        """Raise when the run stopped somewhere the operator must inspect."""
        unknown = next((s for s in self.steps if s.status == "unknown"), None)
        if unknown is None:
            return
        raise RecoveryRequiredError(
            f"migration {unknown.names[0] if unknown.names else unknown.key} has an unknown "
            f"outcome: {unknown.error}",
            order=0,
            name=unknown.key,
            outcome="unknown",
            hint=(
                f"inspect {self.history_table} and the objects this migration creates, then "
                "re-run; d1kit will not replay a non-idempotent migration it cannot prove "
                "did not land"
            ),
        )


class MigrationApplier:
    """Runs plan steps against a :class:`d1kit.database.Database`."""

    def __init__(
        self,
        db: Database,
        history: MigrationHistory,
        *,
        allow_replay_idempotent: bool = True,
        verify_after: bool = True,
        on_step: Callable[[StepResult], None] | None = None,
    ) -> None:
        self.db = db
        self.history = history
        self.allow_replay_idempotent = allow_replay_idempotent
        self.verify_after = verify_after
        self.on_step = on_step

    # -- single step ------------------------------------------------------
    def _record(self, step: PlanStep, **kwargs: Any) -> StepResult:
        result = StepResult(key=step.key, names=step.names, statements=len(step.statements), **kwargs)
        if self.on_step is not None:
            self.on_step(result)
        return result

    def apply_step(self, step: PlanStep, *, dry_run: bool = False) -> StepResult:
        """Apply one step, resolving a lost response before deciding anything."""
        if dry_run:
            return self._record(step, status="planned", atomic=step.atomic)
        if not step.atomic:
            return self._apply_non_atomic(step)
        started = time.monotonic()
        try:
            result: BatchResult = self.db.exec(step.statements)
        except TransactionFailed as exc:
            duration = _ms(started)
            verified = self._verified_not_applied(step)
            return self._record(
                step,
                status="failed",
                duration_ms=duration,
                error=exc.result.error,
                failed_index=exc.result.failed_index,
                verified_not_applied=verified,
                notes=(
                    ()
                    if verified
                    else ("could not prove the transaction rolled back",)
                ),
            )
        except OutcomeUnknown as exc:
            return self._resolve_unknown(step, exc, started)
        except D1KitError as exc:
            return self._record(step, status="failed", duration_ms=_ms(started), error=str(exc))
        return self._record(step, status="applied", duration_ms=_ms(started))

    def _apply_non_atomic(self, step: PlanStep) -> StepResult:
        """``-- d1kit: no-transaction`` migrations: no rollback guarantee."""
        started = time.monotonic()
        runner = getattr(self.db, "exec_non_atomic", None)
        if runner is None:  # pragma: no cover - both shipped databases implement it
            return self._record(
                step,
                status="failed",
                atomic=False,
                error="this database does not support non-atomic execution",
            )
        result: BatchResult = runner(step.statements)
        if result.outcome == "applied":
            return self._record(step, status="applied", atomic=False, duration_ms=_ms(started))
        return self._record(
            step,
            status="failed",
            atomic=False,
            duration_ms=_ms(started),
            error=result.error,
            failed_index=result.failed_index,
            notes=(
                "statements before the failure remain applied; the history row was "
                "not written, so this file must be made idempotent and re-run",
            ),
        )

    def _resolve_unknown(self, step: PlanStep, exc: OutcomeUnknown, started: float) -> StepResult:
        """Probe the database after a lost response, then decide."""
        duration = _ms(started)
        states = {
            migration.name: reconcile_step(self.db, self.history, migration)
            for migration in step.migrations
        }
        if all(state.committed for state in states.values()):
            mismatched = [n for n, s in states.items() if not s.checksum_matches]
            if mismatched:
                return self._record(
                    step,
                    status="failed",
                    duration_ms=duration,
                    error=(
                        f"{', '.join(mismatched)} committed but the recorded checksum does not "
                        "match the file on disk"
                    ),
                    reconciled=True,
                )
            return self._record(
                step,
                status="applied",
                duration_ms=duration,
                reconciled=True,
                error=None,
                notes=("response was lost; the history row proves the batch committed",),
            )
        if any(state.inconsistent for state in states.values()):
            bad = ", ".join(n for n, s in states.items() if s.inconsistent)
            return self._record(
                step,
                status="failed",
                duration_ms=duration,
                error=(
                    f"atomicity violation for {bad}: created objects exist without history "
                    "rows, so the transaction cannot be assumed rolled back"
                ),
                reconciled=True,
            )
        replayable = all(migration.idempotent for migration in step.migrations)
        if replayable and self.allow_replay_idempotent:
            replay_started = time.monotonic()
            try:
                self.db.exec(step.statements)
            except TransactionFailed as replay_exc:
                return self._record(
                    step,
                    status="failed",
                    duration_ms=duration + _ms(replay_started),
                    error=f"replay after reconciliation failed: {replay_exc.result.error}",
                    failed_index=replay_exc.result.failed_index,
                    reconciled=True,
                    replayed=True,
                )
            except OutcomeUnknown as replay_exc:
                return self._record(
                    step,
                    status="unknown",
                    duration_ms=duration + _ms(replay_started),
                    error=f"still no response after replaying an idempotent batch: {replay_exc.result.error}",
                    reconciled=True,
                    replayed=True,
                )
            return self._record(
                step,
                status="applied",
                duration_ms=duration + _ms(replay_started),
                reconciled=True,
                replayed=True,
                notes=("response was lost; the idempotent batch was replayed and committed",),
            )
        return self._record(
            step,
            status="unknown",
            duration_ms=duration,
            error=(
                f"no response and no history row: {exc.result.error}"
                if exc.result.error
                else "no response and no history row"
            ),
            reconciled=True,
            notes=(
                "the batch may still commit after this probe; d1kit stops instead of "
                "replaying a migration that is not marked idempotent",
            ),
        )

    def _verified_not_applied(self, step: PlanStep) -> bool:
        """After a definite failure, prove nothing from the step survived."""
        try:
            report = reconcile(self.db, self.history, step.migrations)
        except D1KitError:
            return False
        return not report.committed and not report.inconsistent

    # -- whole plan -------------------------------------------------------
    def apply(self, plan: MigrationPlan, *, dry_run: bool = False,
              raise_on_error: bool = True) -> ApplyReport:
        """Apply every step in order, stopping at the first one that did not land.

        Later steps usually depend on the failed one, so continuing would compound
        the damage; ``raise_on_error=False`` keeps the failure in the report instead
        of raising it.
        """
        plan.raise_if_blocked()
        started = time.monotonic()
        results: list[StepResult] = []
        stopped = False
        for step in plan.steps:
            result = self.apply_step(step, dry_run=dry_run)
            results.append(result)
            if not result.applied and not (dry_run or result.status == "planned"):
                stopped = True
                break
        if self.verify_after and not dry_run and not stopped:
            self._verify_history(plan, results)
        report = ApplyReport(
            steps=tuple(results),
            target=self.db.label,
            history_table=self.history.table_name,
            dry_run=dry_run,
            stopped=stopped,
            duration_ms=_ms(started),
            stats={
                **plan.stats,
                "steps_run": len(results),
                "applied": sum(1 for r in results if r.applied),
            },
        )
        if stopped and raise_on_error:
            failed = report.failed
            if failed is not None:
                if failed.status == "unknown":
                    report.raise_for_pending_recovery()
                raise MigrationApplyError(
                    f"migration {failed.names[0] if failed.names else failed.key} failed: "
                    f"{failed.error}",
                    order=0,
                    name=failed.key,
                    statement_index=failed.failed_index,
                    outcome="partial" if not failed.atomic and not failed.verified_not_applied else "not_applied",
                    hint=failed.notes[0] if failed.notes else "",
                )
        return report

    def _verify_history(self, plan: MigrationPlan, results: Sequence[StepResult]) -> None:
        """Re-read the history table to confirm the rows we intended to write."""
        names = tuple(name for step in results for name in step.names if step.applied)
        if not names:
            return
        recorded = self.history.by_name()
        missing = [name for name in names if name not in recorded]
        if missing:
            raise AtomicityViolation(
                f"{', '.join(missing)} reported success but are absent from "
                f"{self.history.table_name}"
            )


def _ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def apply_plan(plan: MigrationPlan, db: Database, history: MigrationHistory, **kwargs: Any) -> ApplyReport:
    """Functional shortcut for :meth:`MigrationApplier.apply`."""
    return MigrationApplier(db, history).apply(plan, **kwargs)


def plan_and_apply(
    db: Database,
    history: MigrationHistory,
    plan: MigrationPlan,
    *,
    dry_run: bool = False,
    **kwargs: Any,
) -> ApplyReport:
    """Plan already built; kept for symmetry with the CLI-style call sites."""
    return MigrationApplier(db, history).apply(plan, dry_run=dry_run, **kwargs)
