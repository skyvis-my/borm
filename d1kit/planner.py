"""Planning: compare ordered ``*.sql`` files with the history table.

The same planner serves local (SQLite file) and remote (D1 over REST) runs.
Planning never writes; it produces :class:`PlanStep` objects that the applier
turns into one atomic batch each.  A step bundles *all* statements of its
migrations plus their history INSERTs, which is what guarantees a migration and
its history row commit together.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .database import MAX_STATEMENTS_PER_BATCH, Statement, stmt
from .errors import PlanValidationError
from .history import HistoryRecord
from .migrations import Migration, MigrationSource
from .policy import Violation, check_d1_compatibility

__all__ = [
    "PlanIssue",
    "PlanStep",
    "MigrationPlan",
    "build_plan",
    "plan_source",
    "describe_plan",
]


@dataclass(frozen=True)
class PlanIssue:
    """Something the operator must know about before applying."""

    code: str
    severity: str  # "error" | "warning"
    message: str
    migration: str | None = None

    def __str__(self) -> str:
        who = f" [{self.migration}]" if self.migration else ""
        return f"{self.severity}: {self.code}{who}: {self.message}"


@dataclass(frozen=True)
class PlanStep:
    """One atomic unit of work: a migration, or a group of them."""

    key: str
    migrations: tuple[Migration, ...]
    statements: tuple[Statement, ...]
    atomic: bool = True
    kind: str = "apply"  # "apply" | "mark"

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(m.name for m in self.migrations)

    @property
    def sql_statements(self) -> int:
        return sum(len(m.statements) for m in self.migrations)

    def size_bytes(self) -> int:
        return sum(len(sql.encode("utf-8")) for sql, _ in self.statements)


@dataclass(frozen=True)
class MigrationPlan:
    """Everything needed to bring a database up to date, plus its problems."""

    steps: tuple[PlanStep, ...]
    applied: tuple[HistoryRecord, ...]
    issues: tuple[PlanIssue, ...] = ()
    pending_names: tuple[str, ...] = ()
    dialect: str = "sqlite"
    history_table: str = ""
    ownership: str = "managed"
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> tuple[PlanIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")

    @property
    def warnings(self) -> tuple[PlanIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "warning")

    @property
    def is_empty(self) -> bool:
        return not self.steps

    def raise_if_blocked(self) -> None:
        if self.errors:
            raise PlanValidationError(list(self.errors))

    def statement_count(self) -> int:
        return sum(len(step.statements) for step in self.steps)


def _index_records(records: Iterable[HistoryRecord]) -> dict[str, HistoryRecord]:
    indexed: dict[str, HistoryRecord] = {}
    for record in records:
        if not record.name:
            continue
        indexed[record.name] = record
    return indexed


def _statements_for(migration: Migration, *, record_statements: Sequence[Statement]) -> list[Statement]:
    out: list[Statement] = [stmt(sql) for sql in migration.statements]
    out.extend(record_statements)
    return out


def build_plan(
    migrations: Sequence[Migration],
    records: Iterable[HistoryRecord],
    *,
    history_table: str = "",
    ownership: str = "managed",
    for_d1: bool = False,
    allow_out_of_order: bool = False,
    allow_drift: bool = False,
    insert_statements: dict[str, Sequence[Statement]] | None = None,
    ensure_statements: Sequence[Statement] = (),
    max_statements_per_batch: int = MAX_STATEMENTS_PER_BATCH,
    max_statement_bytes: int | None = None,
) -> MigrationPlan:
    """Build a plan from ordered migrations and the current history records.

    ``insert_statements`` maps a migration name to the history rows that must
    ride along in the same batch; callers normally get this from
    :meth:`d1kit.history.MigrationHistory.insert_statements`.
    """
    records_by_name = _index_records(records)
    inserts = insert_statements or {}
    issues: list[PlanIssue] = []
    steps: list[PlanStep] = []
    pending_names: list[str] = []

    applied = tuple(
        records_by_name[m.name] for m in migrations if m.name in records_by_name
    )
    known_names = {m.name for m in migrations}
    for name in records_by_name:
        if name not in known_names:
            issues.append(
                PlanIssue(
                    code="history_drift",
                    severity="warning" if allow_drift else "error",
                    message=(
                        f"{name!r} is recorded in {history_table or 'the history table'} but no "
                        "migration file exists for it"
                    ),
                    migration=name,
                )
            )

    max_applied_order = max(
        (r.order_no or m.order_no for m in migrations if (r := records_by_name.get(m.name))),
        default=0,
    )
    seen_group: dict[str | None, list[Migration]] = {}
    ordered: list[tuple[str | None, list[Migration]]] = []
    for migration in migrations:
        group = migration.group
        if ordered and ordered[-1][0] == group and group is not None:
            ordered[-1][1].append(migration)
        else:
            ordered.append((group, [migration]))

    for group, members in ordered:
        for migration in members:
            record = records_by_name.get(migration.name)
            if record is None:
                if (
                    not allow_out_of_order
                    and migration.order_no < max_applied_order
                    and any(m.name in records_by_name for m in migrations)
                ):
                    # Not scheduled at all: applying a file out of order would run
                    # it against a schema that already moved past it.
                    issues.append(
                        PlanIssue(
                            code="out_of_order",
                            severity="error",
                            message=(
                                f"order_no {migration.order_no} is behind already applied "
                                f"{max_applied_order}; rename or use --allow-out-of-order"
                            ),
                            migration=migration.name,
                        )
                    )
                    continue
                pending_names.append(migration.name)
                continue

            if record.checksum and record.checksum != migration.checksum:
                issues.append(
                    PlanIssue(
                        code="checksum_mismatch",
                        severity="error",
                        message=(
                            f"file checksum {migration.checksum[:12]}… differs from the applied "
                            f"checksum {record.checksum[:12]}…; the migration was edited after "
                            "being applied"
                        ),
                        migration=migration.name,
                    )
                )
                continue

        unapplied = [m for m in members if m.name in pending_names]
        if not unapplied:
            continue
        statements: list[Statement] = list(ensure_statements) if not steps else []
        for migration in unapplied:
            statements.extend(
                _statements_for(migration, record_statements=inserts.get(migration.name, ()))
            )
        if for_d1:
            violations = check_d1_compatibility(
                [sql for sql, _ in statements], max_statement_bytes=max_statement_bytes
            )
            for violation in violations:
                issues.append(_as_issue(violation, members))

        if statements:
            if len(statements) > max_statements_per_batch:
                issues.append(
                    PlanIssue(
                        code="batch_too_large",
                        severity="error",
                        message=(
                            f"{len(statements)} statements exceed the {max_statements_per_batch} "
                            "per-batch limit, so this step cannot be applied atomically"
                        ),
                        migration=group or unapplied[0].name,
                    )
                )
            steps.append(
                PlanStep(
                    key=group or unapplied[0].name,
                    migrations=tuple(unapplied),
                    statements=tuple(statements),
                    atomic=not any(m.no_transaction for m in unapplied),
                    kind="apply",
                )
            )

    for migration in migrations:
        if migration.no_transaction:
            issues.append(
                PlanIssue(
                    code="no_transaction",
                    severity="warning",
                    message=(
                        "directive no-transaction is set: a failure inside this file can leave "
                        "earlier statements applied"
                    ),
                    migration=migration.name,
                )
            )
        if not migration.statements:  # pragma: no cover - loader rejects these
            issues.append(
                PlanIssue(
                    code="empty_migration",
                    severity="error",
                    message="no statements to run",
                    migration=migration.name,
                )
            )

    stats = {
        "files": len(migrations),
        "applied": len(applied),
        "pending": len(pending_names),
        "steps": len(steps),
        "statements": sum(len(s.statements) for s in steps),
    }
    return MigrationPlan(
        steps=tuple(steps),
        applied=applied,
        issues=tuple(issues),
        pending_names=tuple(pending_names),
        dialect="sqlite",
        history_table=history_table,
        ownership=ownership,
        stats=stats,
    )


def _as_issue(violation: Violation, members: Sequence[Migration]) -> PlanIssue:
    name = members[min(violation.statement_index, len(members) - 1)].name if members else None
    return PlanIssue(
        code=violation.code,
        severity=violation.severity,
        message=violation.message,
        migration=name,
    )


def plan_source(
    source: MigrationSource,
    history: Any,
    *,
    for_d1: bool = False,
    allow_out_of_order: bool = False,
    allow_drift: bool = False,
    max_statements_per_batch: int = MAX_STATEMENTS_PER_BATCH,
    max_statement_bytes: int | None = None,
) -> MigrationPlan:
    """Plan against a :class:`d1kit.migrations.MigrationSource` and history object.

    ``history`` is a :class:`d1kit.history.MigrationHistory` (or anything with
    ``records()``, ``table_name``, ``ownership`` and ``insert_statements``).
    """
    for problem in source.problems:
        if "journal" in problem:
            raise PlanValidationError(
                [PlanIssue(code="journal_mismatch", severity="error", message=problem)]
            )

    records = history.records() if hasattr(history, "records") else tuple(history)
    inserts: dict[str, Sequence[Statement]] = {}
    ensure_statements: Sequence[Statement] = ()
    if hasattr(history, "insert_statements"):
        for migration in source.migrations:
            inserts[migration.name] = history.insert_statements(migration)
    if hasattr(history, "ensure_table_statements"):
        ensure_statements = tuple(history.ensure_table_statements())

    return build_plan(
        source.migrations,
        records,
        history_table=getattr(history, "table_name", ""),
        ownership=getattr(history, "ownership", "managed"),
        for_d1=for_d1,
        allow_out_of_order=allow_out_of_order,
        allow_drift=allow_drift,
        insert_statements=inserts,
        ensure_statements=ensure_statements,
        max_statements_per_batch=max_statements_per_batch,
        max_statement_bytes=max_statement_bytes,
    )


def describe_plan(plan: MigrationPlan) -> str:
    """Short human-readable plan, safe to print (no SQL bodies)."""
    lines = [
        f"history table: {plan.history_table or '(none)'} ({plan.ownership})",
        f"files: {plan.stats.get('files', 0)}  applied: {plan.stats.get('applied', 0)}  "
        f"pending: {plan.stats.get('pending', 0)}",
    ]
    if plan.steps:
        lines.append("steps:")
        for index, step in enumerate(plan.steps, start=1):
            mode = "atomic" if step.atomic else "non-atomic"
            lines.append(
                f"  {index}. {', '.join(step.names)} — {step.sql_statements} statement(s), {mode}"
            )
    else:
        lines.append("nothing to apply")
    for issue in plan.issues:
        lines.append(f"  {issue}")
    return "\n".join(lines)
