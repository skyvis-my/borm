"""d1kit — Cloudflare D1 administration and ``*.sql`` migration tooling.

Pure standard library. Three ideas hold the design together:

1. **Ordered files are the spec.** ``NNNN_name.sql`` under a migrations
   directory (optionally with a drizzle-kit ``meta/_journal.json``) is the source
   of truth; ``_bloodflow_migrations`` is the record of what the database accepted.
2. **A migration and its history row commit in one transaction.** Local SQLite
   gets one ``BEGIN IMMEDIATE``; remote D1 gets one batch. Half-states are
   structurally impossible.
3. **A lost response is not a failure.** Remote writes are never blindly replayed.
   d1kit probes the history row and ``sqlite_master`` and only continues when the
   database proves what happened, otherwise it stops with
   :class:`RecoveryRequiredError`.

Typical use::

    from d1kit import MigrationHistory, SqliteDatabase, open_local, plan_source, apply_plan

    with open_local("local.sqlite") as db:
        history = MigrationHistory(db, ownership="managed")
        plan = plan_source(load_migrations("migrations"), history, for_d1=False)
        report = apply_plan(plan, db, history)
        print(report.summary())

Against the real API, swap :class:`SqliteDatabase` for :class:`RemoteD1Database`
and pass ``for_d1=True``.  Tests use :class:`FakeD1Server` (:mod:`d1kit.testing`),
which never touches a socket.
"""

from __future__ import annotations

from .apply import ApplyReport, MigrationApplier, StepResult, apply_plan, plan_and_apply
from .d1 import (
    RETRYABLE_CODES,
    RETRYABLE_STATUS,
    D1Client,
    D1Config,
    QueryResult,
    RemoteD1Database,
    RetryPolicy,
    batch_sql,
    parse_failed_statement_index,
)
from .d1local import (
    LocalInfo,
    SqliteDatabase,
    local_info,
    object_names_in_db,
    open_local,
    table_names,
)
from .database import (
    MAX_STATEMENTS_PER_BATCH,
    BatchResult,
    BatchTooLargeError,
    Database,
    OutcomeUnknown,
    Statement,
    TransactionFailed,
    exec_sequential,
    stmt,
)
from .errors import (
    ApiError,
    AtomicityViolation,
    ChecksumMismatchError,
    ConfigurationError,
    D1KitError,
    DuplicateMigrationOrderError,
    HistoryError,
    HistorySchemaError,
    IndeterminateError,
    JournalError,
    MigrationApplyError,
    MigrationFileError,
    MigrationSourceError,
    PlanValidationError,
    RecoveryRequiredError,
    SqlExecutionError,
    TransportError,
    UnsupportedStatementError,
)
from .history import (
    DEFAULT_HISTORY_TABLE,
    HISTORY_COLUMNS,
    REQUIRED_COLUMNS,
    HistoryOwnership,
    HistoryRecord,
    MigrationHistory,
    quote_identifier,
)
from .http import HttpTransport, Request, Response, SECRET_HEADER, UrllibTransport
from .journal import (
    JOURNAL_FILE,
    JOURNAL_VERSION,
    Journal,
    JournalEntry,
    atomic_write_text,
    load_journal,
    write_journal,
)
from .migrations import (
    MIGRATION_GLOB,
    Migration,
    MigrationSource,
    compute_checksum,
    load_migrations,
    migrations_from_strings,
    order_from_filename,
    parse_directives,
)
from .planner import MigrationPlan, PlanIssue, PlanStep, build_plan, describe_plan, plan_source
from .policy import PRAGMA_ALLOWLIST, Violation, check_d1_compatibility
from .reconcile import (
    COMMITTED,
    INCONSISTENT,
    NOT_COMMITTED,
    MigrationState,
    ReconciliationReport,
    detect_inconsistencies,
    reconcile,
    require_consistent,
)
from .sqlsplit import (
    is_transaction_control,
    leading_keyword,
    normalize_line_endings,
    object_names,
    split_statements,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    # errors
    "D1KitError",
    "MigrationSourceError",
    "MigrationFileError",
    "DuplicateMigrationOrderError",
    "JournalError",
    "HistoryError",
    "HistorySchemaError",
    "ChecksumMismatchError",
    "PlanValidationError",
    "SqlExecutionError",
    "TransportError",
    "ApiError",
    "IndeterminateError",
    "MigrationApplyError",
    "RecoveryRequiredError",
    "UnsupportedStatementError",
    "AtomicityViolation",
    "ConfigurationError",
    # sql parsing and policy
    "split_statements",
    "leading_keyword",
    "is_transaction_control",
    "normalize_line_endings",
    "object_names",
    "check_d1_compatibility",
    "Violation",
    "PRAGMA_ALLOWLIST",
    # migration files
    "Migration",
    "MigrationSource",
    "load_migrations",
    "migrations_from_strings",
    "compute_checksum",
    "order_from_filename",
    "parse_directives",
    "MIGRATION_GLOB",
    "Journal",
    "JournalEntry",
    "load_journal",
    "write_journal",
    "atomic_write_text",
    "JOURNAL_FILE",
    "JOURNAL_VERSION",
    # history table
    "DEFAULT_HISTORY_TABLE",
    "HISTORY_COLUMNS",
    "REQUIRED_COLUMNS",
    "HistoryOwnership",
    "HistoryRecord",
    "MigrationHistory",
    "quote_identifier",
    # planning
    "PlanIssue",
    "PlanStep",
    "MigrationPlan",
    "build_plan",
    "plan_source",
    "describe_plan",
    # database contract
    "Database",
    "Statement",
    "BatchResult",
    "BatchTooLargeError",
    "TransactionFailed",
    "OutcomeUnknown",
    "MAX_STATEMENTS_PER_BATCH",
    "exec_sequential",
    "stmt",
    # local sqlite
    "SqliteDatabase",
    "open_local",
    "table_names",
    "object_names_in_db",
    "LocalInfo",
    "local_info",
    # remote D1
    "D1Client",
    "D1Config",
    "RemoteD1Database",
    "QueryResult",
    "RetryPolicy",
    "batch_sql",
    "parse_failed_statement_index",
    "RETRYABLE_STATUS",
    "RETRYABLE_CODES",
    "HttpTransport",
    "UrllibTransport",
    "Request",
    "Response",
    "SECRET_HEADER",
    # apply + recovery
    "MigrationApplier",
    "ApplyReport",
    "StepResult",
    "apply_plan",
    "plan_and_apply",
    "MigrationState",
    "ReconciliationReport",
    "reconcile",
    "detect_inconsistencies",
    "require_consistent",
    "COMMITTED",
    "NOT_COMMITTED",
    "INCONSISTENT",
]
