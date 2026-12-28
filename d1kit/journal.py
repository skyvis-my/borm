"""Managed migration files and the ``_journal.json`` that orders them.

Layout produced and consumed by this module (drizzle-orm 0.45 layout, which
``d1kit`` reads without conversion)::

    migrations/
      0000_first_tag.sql        # ordered *.sql, statements separated by ";"
      meta/
        _journal.json           # {version, dialect, entries:[{idx,when,tag,...}]}

Writes go through :func:`atomic_write_text` (same-directory temp file,
``fsync``, ``os.replace``) so a crash mid-write can never leave a truncated
journal next to the old one.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .errors import JournalError

__all__ = [
    "Journal",
    "JournalEntry",
    "load_journal",
    "write_journal",
    "journal_path",
    "atomic_write_text",
    "read_json",
    "write_json_atomic",
    "JOURNAL_FILE",
    "JOURNAL_VERSION",
    "SQL_SUBDIR",
    "META_SUBDIR",
]

JOURNAL_FILE = "_journal.json"
JOURNAL_VERSION = "7"
DEFAULT_DIALECT = "sqlite"
SQL_SUBDIR = ""
META_SUBDIR = "meta"


def journal_path(migrations_dir: str | Path, *, meta_subdir: str = META_SUBDIR) -> Path:
    return Path(migrations_dir) / meta_subdir / JOURNAL_FILE


@dataclass(frozen=True)
class JournalEntry:
    """One ``_journal.json`` entry: which ``*.sql`` file runs at which index."""

    idx: int
    tag: str
    when: int
    version: str = JOURNAL_VERSION
    dialect: str = DEFAULT_DIALECT
    breakpoints: bool = True
    folder: str | None = None
    extra: Mapping[str, Any] | None = None

    @property
    def resolved_folder(self) -> str:
        """The ``folder`` value recorded in the application history table."""
        if self.folder:
            return self.folder
        head = self.tag.split("_", 1)[0]
        return head if head.isdigit() else self.tag

    @property
    def sql_filename(self) -> str:
        return f"{self.tag}.sql"

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "idx": self.idx,
            "version": self.version,
            "when": self.when,
            "tag": self.tag,
            "breakpoints": self.breakpoints,
        }
        if self.folder:
            payload["folder"] = self.folder
        if self.extra:
            payload.update(self.extra)
        return payload

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "JournalEntry":
        if not isinstance(raw, Mapping):
            raise JournalError(f"journal entry must be an object, got {type(raw).__name__}")
        if "tag" not in raw or "idx" not in raw:
            raise JournalError(f"journal entry is missing 'idx' or 'tag': {raw!r}")
        known = {"idx", "version", "when", "tag", "breakpoints", "folder"}
        return cls(
            idx=_as_int(raw["idx"], "idx"),
            tag=str(raw["tag"]),
            when=_as_int(raw.get("when", 0), "when"),
            version=str(raw.get("version", JOURNAL_VERSION)),
            dialect=str(raw.get("dialect", DEFAULT_DIALECT)),
            breakpoints=bool(raw.get("breakpoints", True)),
            folder=(str(raw["folder"]) if raw.get("folder") else None),
            extra={k: v for k, v in raw.items() if k not in known},
        )


def _as_int(value: Any, field: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise JournalError(f"journal field {field!r} is not an integer: {value!r}") from exc


@dataclass(frozen=True)
class Journal:
    """An ordered set of journal entries."""

    dialect: str = DEFAULT_DIALECT
    version: str = JOURNAL_VERSION
    entries: tuple[JournalEntry, ...] = ()

    def __len__(self) -> int:
        return len(self.entries)

    @property
    def next_idx(self) -> int:
        return max((e.idx for e in self.entries), default=-1) + 1

    def tags(self) -> tuple[str, ...]:
        return tuple(e.tag for e in self.entries)

    def entry_for(self, tag: str) -> JournalEntry | None:
        return next((e for e in self.entries if e.tag == tag), None)

    def sorted_entries(self) -> tuple[JournalEntry, ...]:
        return tuple(sorted(self.entries, key=lambda e: (e.idx, e.tag)))

    def add(self, tag: str, *, when: int | None = None, folder: str | None = None,
            breakpoints: bool = True) -> "Journal":
        """Return a new journal with ``tag`` appended; raises on duplicates."""
        if self.entry_for(tag) is not None:
            raise JournalError(f"journal already contains tag {tag!r}")
        entry = JournalEntry(
            idx=self.next_idx,
            tag=tag,
            when=int(time.time() * 1000) if when is None else when,
            folder=folder,
            breakpoints=breakpoints,
        )
        return replace(self, entries=self.entries + (entry,))

    def validate(self) -> list[str]:
        """Return human-readable structural problems (empty means healthy)."""
        problems: list[str] = []
        seen_tags: set[str] = set()
        seen_idx: set[int] = set()
        for entry in self.entries:
            if entry.tag in seen_tags:
                problems.append(f"duplicate journal tag {entry.tag!r}")
            if entry.idx in seen_idx:
                problems.append(f"duplicate journal idx {entry.idx}")
            if entry.idx < 0:
                problems.append(f"negative journal idx for tag {entry.tag!r}")
            if not entry.tag:
                problems.append("journal entry with an empty tag")
            seen_tags.add(entry.tag)
            seen_idx.add(entry.idx)
        ordered = sorted(e.idx for e in self.entries)
        if ordered and ordered != list(range(ordered[0], ordered[0] + len(ordered))):
            problems.append("journal idx values are not contiguous")
        return problems

    def cross_check(self, available_tags: Iterable[str]) -> list[str]:
        """Compare journal entries against the ``*.sql`` files on disk."""
        files = set(available_tags)
        listed = set(self.tags())
        problems: list[str] = []
        for tag in sorted(listed - files):
            problems.append(f"journal references missing file {tag}.sql")
        for tag in sorted(files - listed):
            problems.append(f"file {tag}.sql is not listed in the journal")
        return problems


def read_json(path: str | Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write ``text`` to ``path`` so readers see either the old or new file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    _fsync_dir(target.parent)


def _fsync_dir(directory: Path) -> None:
    """Best-effort directory fsync; unsupported platforms are ignored."""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_json_atomic(path: str | Path, payload: Any, *, indent: int = 2) -> None:
    text = json.dumps(payload, indent=indent, ensure_ascii=False, sort_keys=False)
    atomic_write_text(path, text + "\n")


def load_journal(migrations_dir: str | Path, *,
                 meta_subdir: str = META_SUBDIR) -> Journal:
    """Read ``meta/_journal.json``, or an empty journal when absent."""
    path = journal_path(migrations_dir, meta_subdir=meta_subdir)
    if not path.exists():
        return Journal()
    try:
        raw = read_json(path)
    except FileNotFoundError:
        return Journal()
    except json.JSONDecodeError as exc:
        raise JournalError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise JournalError(f"{path}: journal must be a JSON object")
    entries = raw.get("entries", [])
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise JournalError(f"{path}: 'entries' must be a list")
    journal = Journal(
        dialect=str(raw.get("dialect", DEFAULT_DIALECT)),
        version=str(raw.get("version", JOURNAL_VERSION)),
        entries=tuple(JournalEntry.from_json(e) for e in entries),
    )
    problems = journal.validate()
    if problems:
        raise JournalError(f"{path}: " + "; ".join(problems))
    return journal


def write_journal(migrations_dir: str | Path, journal: Journal, *,
                  meta_subdir: str = META_SUBDIR) -> Path:
    """Atomically persist ``journal``; returns the journal path."""
    problems = journal.validate()
    if problems:
        raise JournalError("refusing to write invalid journal: " + "; ".join(problems))
    path = journal_path(migrations_dir, meta_subdir=meta_subdir)
    payload = {
        "version": journal.version,
        "dialect": journal.dialect,
        "entries": [e.to_json() for e in journal.sorted_entries()],
    }
    write_json_atomic(path, payload)
    return path
