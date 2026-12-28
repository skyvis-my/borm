"""Ordered ``*.sql`` migrations and the directives that govern their atomicity.

A migration source is a directory of ``*.sql`` files, optionally driven by a
managed ``meta/_journal.json``.  Filenames sort by their leading number when
present (``0002_backfill.sql``) and by name otherwise; the journal, when
supplied, is authoritative and must agree with the files on disk.

Directives
----------
A comment line of the form ``-- d1kit: <key>[=<value>]`` before the first
statement changes how a file is applied:

``idempotent``
    The statements can be replayed safely, so an unknown-outcome request may be
    retried automatically instead of stopping for reconciliation.
``group=<slug>``
    Every file in the group is applied inside one transaction, so a failure in
    any member rolls the whole group back.  Files without a group are applied
    one transaction per file.
``no-transaction``
    Run the statements outside a transaction (needed for SQL that SQLite
    rejects inside one).  Atomicity is then the caller's problem, so the plan
    marks the step ``atomic=False``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .errors import (
    DuplicateMigrationOrderError,
    MigrationFileError,
    MigrationSourceError,
)
from .journal import Journal, JournalEntry, journal_path, load_journal
from .sqlsplit import split_statements

__all__ = [
    "Migration",
    "MigrationSource",
    "load_migrations",
    "compute_checksum",
    "parse_directives",
    "order_from_filename",
    "migrations_from_strings",
    "MIGRATION_GLOB",
]

MIGRATION_GLOB = "*.sql"
_FILENAME_ORDER_RE = re.compile(r"^(?P<order>\d{1,6})(?:[-_.].*)?$")
_DIRECTIVE_RE = re.compile(r"^\s*(?:--|#)\s*d1kit:\s*(?P<body>.+?)\s*$")
ROLLDOWN_RE = re.compile(r"^\s*(?:--|#)\s*d1kit-rollback:\s*(?P<body>.+?)\s*$")


def compute_checksum(data: bytes) -> str:
    """sha256 hex digest of the raw file bytes."""
    return hashlib.sha256(data).hexdigest()


def order_from_filename(name: str, default: int) -> int:
    """Leading integer in ``name``, or ``default`` when there is none."""
    stem = Path(name).stem
    match = _FILENAME_ORDER_RE.match(stem)
    return int(match.group("order")) if match else default


def parse_directives(sql: str) -> dict[str, str]:
    """Read ``-- d1kit: key=value`` directives from the file header.

    Only comments above the first statement are considered, so a stray comment
    deep in the script cannot silently change atomicity.
    """
    directives: dict[str, str] = {}
    for line in sql.splitlines():
        if not line.strip():
            continue
        match = _DIRECTIVE_RE.match(line)
        if match:
            for part in match.group("body").split(","):
                key, _, value = part.partition("=")
                key = key.strip().lower()
                if key:
                    directives[key] = value.strip().strip("'\"")
            continue
        if line.lstrip().startswith(("--", "#", "/*", "*")):
            continue
        break  # first real statement: header is over
    return directives


@dataclass(frozen=True)
class Migration:
    """One ordered migration file."""

    name: str
    order_no: int
    sql: str
    checksum: str
    statements: tuple[str, ...]
    directives: Mapping[str, str] = field(default_factory=dict)
    path: Path | None = None
    journal: JournalEntry | None = None

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        *,
        name: str,
        order_no: int | None = None,
        path: Path | None = None,
        journal: JournalEntry | None = None,
    ) -> "Migration":
        try:
            sql = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationFileError(path or name, f"file is not valid UTF-8: {exc}") from exc
        statements = tuple(split_statements(sql))
        if not statements:
            raise MigrationFileError(
                path or name, "migration contains no executable SQL statements"
            )
        return cls(
            name=name,
            order_no=order_from_filename(name, default=0)
            if order_no is None
            else order_no,
            sql=sql,
            checksum=compute_checksum(data),
            statements=statements,
            directives=parse_directives(sql),
            path=path,
            journal=journal,
        )

    @classmethod
    def from_file(cls, path: str | Path, *, order_no: int | None = None,
                  journal: JournalEntry | None = None) -> "Migration":
        file_path = Path(path)
        if not file_path.is_file():
            raise MigrationFileError(file_path, "not a file")
        data = file_path.read_bytes()
        if not data.strip():
            raise MigrationFileError(file_path, "migration file is empty")
        return cls.from_bytes(
            data, name=file_path.stem, order_no=order_no, path=file_path, journal=journal
        )

    # -- directive views --------------------------------------------------
    @property
    def group(self) -> str | None:
        value = self.directives.get("group")
        return value or None

    @property
    def idempotent(self) -> bool:
        return _flag(self.directives, "idempotent")

    @property
    def no_transaction(self) -> bool:
        return _flag(self.directives, "no-transaction")

    @property
    def size_bytes(self) -> int:
        return len(self.sql.encode("utf-8"))

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Migration(name={self.name!r}, order_no={self.order_no}, statements={len(self.statements)})"


def _truthy(value: str) -> bool:
    """A flag written with no value is enabled; ``=false`` disables it."""
    text = str(value).strip().lower()
    if not text:
        return True
    return text in {"1", "true", "yes", "on"}


def _flag(directives: Mapping[str, str], name: str) -> bool:
    return name in directives and _truthy(directives[name])


@dataclass(frozen=True)
class MigrationSource:
    """A directory of ordered ``*.sql`` files plus its optional journal."""

    directory: Path
    migrations: tuple[Migration, ...]
    journal: Journal = field(default_factory=Journal)
    journal_used: bool = False
    problems: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(m.name for m in self.migrations)

    def by_name(self, name: str) -> Migration | None:
        return next((m for m in self.migrations if m.name == name), None)

    @property
    def max_order(self) -> int:
        return max((m.order_no for m in self.migrations), default=0)

    def groups(self) -> list[tuple[str | None, tuple[Migration, ...]]]:
        """Consecutive runs of files sharing a ``group`` directive.

        Each returned group is applied inside a single transaction, so the
        grouping preserves the journal order.
        """
        result: list[tuple[str | None, tuple[Migration, ...]]] = []
        for migration in self.migrations:
            if result and result[-1][0] is not None and result[-1][0] == migration.group:
                result[-1] = (migration.group, result[-1][1] + (migration,))
            else:
                result.append((migration.group, (migration,)))
        return result

    def raise_if_broken(self) -> None:
        if self.problems:
            raise MigrationSourceError(
                f"{self.directory}: " + "; ".join(self.problems)
            )


def load_migrations(
    directory: str | Path,
    *,
    use_journal: bool | None = None,
    glob: str = MIGRATION_GLOB,
    require_contiguous: bool = False,
) -> MigrationSource:
    """Load and validate every migration under ``directory``.

    The journal in ``meta/_journal.json`` drives ordering when it exists (or
    when ``use_journal=True``).  Structural problems are collected rather than
    raised so callers can report them all at once; pass the result through
    :meth:`MigrationSource.raise_if_broken` to enforce.
    """
    root = Path(directory)
    if not root.is_dir():
        raise MigrationSourceError(f"migration directory {root} does not exist")

    journal = load_journal(root)
    if use_journal is None:
        # The journal only drives ordering when one is actually present; an
        # empty or absent meta/ directory must not fail every file.
        journal_active = journal_path(root).is_file()
    else:
        journal_active = bool(use_journal)

    paths = sorted(root.glob(glob), key=lambda p: (order_from_filename(p.name, 10**9), p.name))
    if not paths:
        raise MigrationSourceError(f"no {glob} files found in {root}")

    duplicates: dict[int, list[str]] = {}
    migrations: list[Migration] = []
    problems: list[str] = []

    for fallback, path in enumerate(paths, start=1):
        entry = journal.entry_for(path.stem) if journal_active else None
        order_no = entry.idx if entry is not None else order_from_filename(path.name, fallback)
        migration = Migration.from_file(path, order_no=order_no, journal=entry)
        duplicates.setdefault(migration.order_no, []).append(migration.name)
        migrations.append(migration)

    for order_no, names in sorted(duplicates.items()):
        if len(names) > 1:
            raise DuplicateMigrationOrderError(order_no, names)

    migrations.sort(key=lambda m: (m.order_no, m.name))

    if journal_active:
        problems.extend(journal.cross_check(p.stem for p in paths))

    if require_contiguous:
        orders = [m.order_no for m in migrations]
        expected = list(range(min(orders), min(orders) + len(orders)))
        if orders != expected:
            gaps = sorted(set(expected) - set(orders)) if orders else []
            problems.append(f"migration order numbers are not contiguous (gaps near {gaps[:5]})")

    return MigrationSource(
        directory=root,
        migrations=tuple(migrations),
        journal=journal,
        journal_used=journal_active,
        problems=tuple(problems),
    )


def migrations_from_strings(
    items: Iterable[tuple[str, str]], *, start: int = 1
) -> tuple[Migration, ...]:
    """Build migrations from ``(name, sql)`` pairs; convenience for tools/tests."""
    made: list[Migration] = []
    for offset, (name, sql) in enumerate(items):
        order_no = order_from_filename(name, start + offset)
        made.append(Migration.from_bytes(sql.encode("utf-8"), name=name, order_no=order_no))
    return tuple(made)
