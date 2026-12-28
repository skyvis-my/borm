"""The narrow database interface d1kit runs migrations against.

Two implementations ship with the package: :class:`d1kit.d1local.SqliteDatabase`
(a disposable local SQLite file) and :class:`d1kit.d1.RemoteD1Database` (Cloudflare
D1 over the REST API).  Both honour one contract:

``exec(statements)`` applies every statement in **one** SQLite transaction.
Either all of them land, or none do.  A definite failure raises
:class:`TransactionFailed` with ``outcome="not_applied"``; a lost or timed-out
request raises :class:`OutcomeUnknown` with ``outcome="unknown"``, which the
caller must reconcile instead of replaying.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence, Tuple

from .errors import D1KitError
from .sqlsplit import is_transaction_control

__all__ = [
    "Database",
    "Statement",
    "BatchResult",
    "TransactionFailed",
    "OutcomeUnknown",
    "BatchTooLargeError",
    "stmt",
    "exec_sequential",
    "MAX_STATEMENTS_PER_BATCH",
]

#: Statements in one request.  Mirrors the documented D1 ``batch()`` ceiling;
#: it is a configurable guard, not a value verified against the live API here.
MAX_STATEMENTS_PER_BATCH = 100

Statement = Tuple[str, Tuple[Any, ...]]


def stmt(sql: str, params: Sequence[Any] = ()) -> Statement:
    """Build a statement/params pair."""
    return (sql, tuple(params))


def assert_no_transaction_control(statements: Sequence[Statement]) -> None:
    """Reject transaction control SQL before it reaches D1.

    Local SQLite would nest ``BEGIN`` inside our own transaction and fail with
    a confusing error; D1 rejects it outright.
    """
    for index, (sql, _params) in enumerate(statements):
        if is_transaction_control(sql):
            head = sql.strip().splitlines()[0][:80]
            raise D1KitError(
                f"statement {index} uses transaction control SQL ({head!r}); "
                "d1kit owns the transaction, so migrations must not contain "
                "BEGIN/COMMIT/ROLLBACK/SAVEPOINT"
            )


@dataclass(frozen=True)
class BatchResult:
    """Outcome of one atomic ``exec`` call."""

    outcome: str  # "applied" | "not_applied" | "unknown"
    statements: int = 0
    failed_index: int | None = None
    error: str | None = None
    duration_ms: float = 0.0
    meta: Mapping[str, Any] = field(default_factory=dict)

    @property
    def applied(self) -> bool:
        return self.outcome == "applied"

    @property
    def unknown(self) -> bool:
        return self.outcome == "unknown"


class TransactionFailed(D1KitError):
    """The database rejected a statement; nothing in the transaction landed."""

    def __init__(self, result: BatchResult, *, context: str = "") -> None:
        self.result = result
        detail = result.error or "unknown database error"
        where = "" if result.failed_index is None else f" at statement {result.failed_index}"
        super().__init__(f"transaction failed{where}: {detail}{context and f' ({context})'}")


class OutcomeUnknown(D1KitError):
    """The request left without a usable answer; the transaction may have landed.

    Replaying is unsafe: the caller must probe persisted state first.
    """

    def __init__(self, result: BatchResult, *, context: str = "") -> None:
        self.result = result
        super().__init__(
            "outcome unknown after sending the transaction"
            f"{f': {result.error}' if result.error else ''}"
            f"{context and f' ({context})'}; reconcile before retrying"
        )


class BatchTooLargeError(D1KitError):
    """A single atomic request would exceed the configured statement limit."""

    def __init__(self, count: int, limit: int) -> None:
        super().__init__(
            f"{count} statements will not fit in one atomic batch "
            f"(limit {limit}); apply per migration instead of whole-run atomic"
        )
        self.count = count
        self.limit = limit


class Database(Protocol):
    """Minimum surface d1kit needs from a SQLite-compatible database."""

    label: str

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Run a read query and return rows as dictionaries."""
        raise NotImplementedError

    def exec(self, statements: Sequence[Statement]) -> BatchResult:
        """Apply ``statements`` atomically; see the module docstring."""
        raise NotImplementedError


def exec_sequential(db: Database, groups: Sequence[Sequence[Statement]], *,
                    stop_on_error: bool = True) -> list[BatchResult]:
    """Run each group as its own transaction, stopping at the first failure."""
    results: list[BatchResult] = []
    for group in groups:
        try:
            results.append(db.exec(group))
        except (TransactionFailed, OutcomeUnknown) as exc:
            results.append(exc.result)
            if stop_on_error:
                raise
    return results


def elapsed_ms(started: float) -> float:
    """Milliseconds since ``started`` (monotonic clock value)."""
    return round((time.monotonic() - started) * 1000.0, 3)
