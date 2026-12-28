"""Errors raised by :mod:`d1kit`.

Every error derives from :class:`D1KitError` so callers can catch one type.
Errors that describe a possible partial write carry an ``outcome`` field:
``"not_applied"``, ``"applied"``, ``"partial"`` or ``"unknown"``.
"""

from __future__ import annotations

from typing import Any, Sequence

OUTCOME_NOT_APPLIED = "not_applied"
OUTCOME_APPLIED = "applied"
OUTCOME_PARTIAL = "partial"
OUTCOME_UNKNOWN = "unknown"


class D1KitError(Exception):
    """Base class for all d1kit failures."""


class MigrationSourceError(D1KitError):
    """The migration set on disk is unusable as an ordered ``*.sql`` source."""


class MigrationFileError(MigrationSourceError):
    """One migration file is unreadable, empty or not valid SQL text."""

    def __init__(self, path: Any, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


class DuplicateMigrationOrderError(MigrationSourceError):
    """Two files claim the same order number, so the sequence is ambiguous."""

    def __init__(self, order: int, paths: Sequence[Any]) -> None:
        listed = ", ".join(str(p) for p in paths)
        super().__init__(f"multiple migrations claim order {order}: {listed}")
        self.order = order
        self.paths = tuple(paths)


class JournalError(D1KitError):
    """A managed ``_journal.json`` is malformed or disagrees with its files."""


class HistoryError(D1KitError):
    """The applied-migration history cannot be read or written."""


class HistorySchemaError(HistoryError):
    """A history table is missing or does not have the columns we require."""


class ChecksumMismatchError(D1KitError):
    """A migration changed after it was recorded as applied."""

    def __init__(self, order: int, name: str, recorded: str, actual: str) -> None:
        super().__init__(
            f"migration {order:04d} ({name}) changed after it was applied: "
            f"history has checksum {recorded[:12]}…, files have {actual[:12]}…"
        )
        self.order = order
        self.name = name
        self.recorded = recorded
        self.actual = actual


class PlanValidationError(D1KitError):
    """A migration plan has blocking issues."""

    def __init__(self, issues: Sequence[Any]) -> None:
        self.issues = tuple(issues)
        count = len(self.issues)
        shown: list[str] = []
        for issue in self.issues[:3]:
            code = getattr(issue, "code", "")
            message = getattr(issue, "message", str(issue))
            shown.append(f"{code}: {message}" if code else message)
        if count > len(shown):
            shown.append(f"and {count - len(shown)} more")
        super().__init__(f"plan blocked by {count} issue(s): " + "; ".join(shown))


class SqlExecutionError(D1KitError):
    """The database rejected or failed a statement."""

    def __init__(
        self,
        message: str,
        *,
        statement_index: int | None = None,
        sql: str | None = None,
        code: int | None = None,
        outcome: str = OUTCOME_NOT_APPLIED,
    ) -> None:
        location = "" if statement_index is None else f" (statement {statement_index})"
        super().__init__(f"{message}{location}")
        self.statement_index = statement_index
        self.sql = sql
        self.code = code
        self.outcome = outcome


class TransportError(D1KitError):
    """The HTTP request could not be completed."""

    outcome = OUTCOME_UNKNOWN


class ApiError(TransportError):
    """The Cloudflare API answered with an error envelope."""

    outcome = OUTCOME_NOT_APPLIED

    def __init__(
        self,
        message: str,
        *,
        status: int,
        method: str = "GET",
        url: str = "",
        errors: Sequence[dict[str, Any]] = (),
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.method = method
        self.url = url
        self.errors = tuple(errors)
        self.codes = tuple(int(e.get("code", 0)) for e in self.errors if isinstance(e, dict))
        self.retry_after = retry_after

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"ApiError(status={self.status}, codes={self.codes}, "
            f"method={self.method!r}, url={self.url!r})"
        )


class IndeterminateError(TransportError):
    """No answer was received; the write may or may not have committed.

    Callers must probe persisted state instead of replaying the statement, per
    Cloudflare's guidance that a timed-out write is not known to be rolled back.
    """

    outcome = OUTCOME_UNKNOWN


class MigrationApplyError(D1KitError):
    """A migration failed to apply."""

    def __init__(
        self,
        message: str,
        *,
        order: int,
        name: str = "",
        statement_index: int | None = None,
        outcome: str = OUTCOME_NOT_APPLIED,
        hint: str = "",
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.order = order
        self.name = name
        self.statement_index = statement_index
        self.outcome = outcome
        self.hint = hint
        self.cause = cause

    def __str__(self) -> str:
        base = super().__str__()
        return f"{base} (hint: {self.hint})" if self.hint else base


class RecoveryRequiredError(MigrationApplyError):
    """An apply stopped where its outcome could not be proven.

    Automated retry is unsafe here: the operator (or a follow-up call with
    ``retry_indeterminate=True`` on an idempotent migration) must resolve it.
    """


class UnsupportedStatementError(D1KitError):
    """A migration uses SQL that cannot run through the D1 REST API."""


class AtomicityViolation(D1KitError):
    """State proves that a supposedly atomic transaction landed only partly."""


class ConfigurationError(D1KitError):
    """Bad d1kit configuration (paths, limits, table names)."""
