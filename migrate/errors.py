"""Errors raised by the Bloodflow migration engine.

Every error derives from :class:`MigrateError` so a caller can guard a whole
migration run with a single ``except``.
"""

from __future__ import annotations

__all__ = [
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


class MigrateError(Exception):
    """Base class for every error raised by this package."""


class UsageError(MigrateError):
    """The caller passed something the engine cannot work with."""


class SourceError(MigrateError):
    """The migration directory is not usable as written."""


class AmbiguousOrderError(SourceError):
    """Two files claim the same sequence number, so the order is undefined."""

    def __init__(self, sequence: int, names: list[str]) -> None:
        self.sequence = sequence
        self.names = list(names)
        super().__init__(
            f"{len(names)} files share sequence {sequence:04d}: "
            + ", ".join(self.names)
            + ". Sequence numbers must be unique."
        )


class DriftError(MigrateError):
    """The database history and the files on disk disagree."""


class ChecksumDriftError(DriftError):
    """A file that is already in the history has changed on disk."""

    def __init__(self, migration_id: str, recorded: str, actual: str) -> None:
        self.migration_id = migration_id
        self.recorded = recorded
        self.actual = actual
        super().__init__(
            f"drift in {migration_id}: recorded checksum {recorded[:12]}... "
            f"but the file now hashes to {actual[:12]}..."
        )


class MissingFileDriftError(DriftError):
    """The history references a migration whose file is gone."""

    def __init__(self, migration_ids: list[str]) -> None:
        self.migration_ids = list(migration_ids)
        super().__init__(
            "history references missing files: " + ", ".join(self.migration_ids)
        )


class OutOfOrderError(DriftError):
    """A new file sorts before one that has already been applied."""

    def __init__(self, migration_id: str, sequence: int, last_applied: int) -> None:
        self.migration_id = migration_id
        self.sequence = sequence
        self.last_applied = last_applied
        super().__init__(
            f"{migration_id} has sequence {sequence} but sequence {last_applied} "
            f"is already applied. Pass allow_out_of_order=True to apply anyway."
        )


class LockTimeoutError(MigrateError):
    """Another holder kept the migration lock past the allowed wait."""


class StatementTimeoutError(MigrateError):
    """A statement ran past the configured timeout and was aborted."""


class MigrationFailureError(MigrateError):
    """A statement inside a migration file failed."""

    def __init__(
        self,
        migration_id: str,
        statement_index: int,
        statement: str,
        line: int,
        cause: BaseException,
    ) -> None:
        self.migration_id = migration_id
        self.statement_index = statement_index
        self.statement = statement
        self.line = line
        self.cause = cause
        preview = " ".join(statement.split())
        if len(preview) > 160:
            preview = preview[:157] + "..."
        super().__init__(
            f"{migration_id}: statement {statement_index + 1} (line {line}) failed: "
            f"{type(cause).__name__}: {cause}\n  SQL: {preview}"
        )


class RecoveryRequiredError(MigrateError):
    """A previous run stopped part way through a non-atomic migration."""

    def __init__(self, migration_id: str, state: str) -> None:
        self.migration_id = migration_id
        self.state = state
        super().__init__(
            f"{migration_id} is recorded as {state!r}, which means an earlier run may "
            "have left partial changes behind. Inspect the database, then call "
            f"migrate.recover(conn, directory, action='retry'|'mark_applied', "
            f"migration_id={migration_id!r}) before applying again."
        )


class BackfillNotConvergedError(MigrateError):
    """A resumable migration kept advancing past the allowed number of passes."""

    def __init__(self, migration_id: str, passes: int, cursor: str) -> None:
        self.migration_id = migration_id
        self.passes = passes
        self.cursor = cursor
        super().__init__(
            f"resumable migration {migration_id} did not converge after {passes} "
            f"passes (cursor {cursor!r}). Raise max_passes or fix the batch SQL."
        )
