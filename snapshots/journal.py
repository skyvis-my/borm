"""Import of Drizzle migration folders: the journal and its snapshot chain.

Two layouts are read:

* **journal layout** — ``<out>/meta/_journal.json`` plus ``<out>/meta/NNNN_snapshot.json``
  and ``<out>/NNNN_tag.sql``. Used by every Drizzle Kit 0.x release.
* **folder layout** — ``<out>/<YYYYMMDDHHMMSS_tag>/snapshot.json`` with ``migration.sql``
  beside it. Used by Drizzle Kit 1.x, which dropped the journal.

A folder imports as an ordered :class:`MigrationSeries`; delta snapshots are materialized
against their parents so every entry yields a complete canonical schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .drizzle import (
    uses_entity_format,
    ORIGIN_ID,
    apply_deltas,
    is_drizzle_journal,
    merge_states,
    normalize_dialect,
    snapshot_rows,
)
from .errors import MalformedSnapshotError, SnapshotChainError
from .model import Schema

JOURNAL_NAME = "_journal.json"
SNAPSHOT_SUFFIX = "_snapshot.json"


def read_json(path: str | Path) -> Any:
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as error:
        raise MalformedSnapshotError(f"cannot read the file: {error}", path=str(target)) from error
    try:
        return json.loads(text)
    except ValueError as error:
        raise MalformedSnapshotError(f"invalid JSON: {error}", path=str(target)) from error


@dataclass
class MigrationEntry:
    """One migration in the series, with its materialized schema."""

    idx: int
    tag: str
    when: int | None
    breakpoints: bool
    snapshot_path: Path
    sql_path: Path | None
    schema: Schema
    version: str
    prevIds: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.tag

    def sql(self) -> str | None:
        return self.sql_path.read_text(encoding="utf-8") if self.sql_path else None


@dataclass
class MigrationSeries:
    dialect: str
    entries: list[MigrationEntry]
    warnings: list[str] = field(default_factory=list)
    journal_version: str | None = None
    layout: str = "journal"

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __getitem__(self, index: int) -> MigrationEntry:
        return self.entries[index]

    @property
    def latest(self) -> Schema:
        if not self.entries:
            raise SnapshotChainError("the migration folder has no entries")
        return self.entries[-1].schema

    def digests(self) -> list[str]:
        from .serialize import digest

        return [digest(entry.schema) for entry in self.entries]


def _find_meta(path: Path) -> Path | None:
    for candidate in (path / "meta" / JOURNAL_NAME, path / JOURNAL_NAME):
        if candidate.is_file():
            data = read_json(candidate)
            if is_drizzle_journal(data):
                return candidate
    return None


def _find_folders(path: Path) -> list[Path]:
    return sorted(
        child for child in path.iterdir() if child.is_dir() and (child / "snapshot.json").is_file()
    )


def _snapshot_name(tag: str) -> str:
    prefix = tag.split("_", 1)[0]
    return f"{prefix}{SNAPSHOT_SUFFIX}"


def _resolve_journal(journal_file: Path, journal: dict) -> list[tuple[dict, Path, Path | None]]:
    # Snapshots live beside the journal; the SQL files live one level up, in the out folder.
    folder = journal_file.parent
    out = folder.parent if folder.name == "meta" else folder
    resolved: list[tuple[dict, Path, Path | None]] = []
    for position, entry in enumerate(journal.get("entries") or []):
        if not isinstance(entry, dict):
            raise SnapshotChainError(f"journal entry {position} is not an object")
        tag = entry.get("tag")
        if not isinstance(tag, str) or not tag:
            raise SnapshotChainError(f"journal entry {position} has no tag")
        snapshot_path = folder / _snapshot_name(tag)
        if not snapshot_path.is_file():
            # Older kits accepted a zero-padded index independent of the tag.
            fallback = folder / f"{int(entry.get('idx', position)):04d}{SNAPSHOT_SUFFIX}"
            if not fallback.is_file():
                raise SnapshotChainError(
                    f"journal entry {tag!r} points at {snapshot_path.name}, which is not in {folder}"
                )
            snapshot_path = fallback
        sql_path = out / f"{tag}.sql"
        if not sql_path.is_file():
            siblings = sorted(
                candidate
                for candidate in out.glob(f"{tag.split('_', 1)[0]}_*.sql")
                if candidate.is_file()
            )
            if len(siblings) > 1:
                raise SnapshotChainError(
                    f"{tag.split('_', 1)[0]} matches several SQL files: {', '.join(p.name for p in siblings)}"
                )
            sql_path = siblings[0] if siblings else None
        resolved.append((entry, snapshot_path, sql_path))
    return resolved


def _resolve_folders(path: Path) -> list[tuple[dict, Path, Path | None]]:
    resolved: list[tuple[dict, Path, Path | None]] = []
    for position, folder in enumerate(_find_folders(path)):
        sql_path = folder / "migration.sql"
        resolved.append(
            (
                {"idx": position, "tag": folder.name, "when": None, "breakpoints": True},
                folder / "snapshot.json",
                sql_path if sql_path.is_file() else None,
            )
        )
    return resolved


def _label(path: Path) -> str:
    """How to name a snapshot document in a message.

    Kit 1.x writes every snapshot as ``snapshot.json``, so the file name alone cannot tell two
    migrations apart; the folder it lives in can.
    """
    return path.parent.name if path.name == "snapshot.json" else path.name


def _materialized(
    data: dict, *, path: Path, states: dict[str, list[dict]]
) -> tuple[Schema, list[dict] | None]:
    """Convert one snapshot, replaying deltas for the 1.x entity format."""
    from .drizzle import from_drizzle

    try:
        version = int(str(data.get("version")))
    except (TypeError, ValueError):
        version = 0

    if uses_entity_format(data, version) and data.get("type") == "diff":
        parents = [pid for pid in (data.get("prevIds") or []) if pid != ORIGIN_ID]
        missing = [pid for pid in parents if pid not in states]
        if missing:
            raise SnapshotChainError(
                f"{_label(path)} is a delta snapshot whose parent state(s) "
                f"{', '.join(missing)} were not read before it"
            )
        rows = apply_deltas(
            merge_states((states[pid] for pid in parents), label=_label(path)),
            data.get("deltas") or [],
            path=str(path),
        )
        # Convert through the same base path so a delta and an equivalent base agree.
        schema = from_drizzle({**data, "type": "base", "ddl": rows}, path=str(path))
        schema.provenance = {**(schema.provenance or {}), "snapshotType": "diff"}
        return schema, rows

    schema = from_drizzle(data, path=str(path))
    if uses_entity_format(data, version):
        return schema, snapshot_rows(data, path=str(path))
    return schema, None


def load_migrations(path: str | Path) -> MigrationSeries:
    """Import a Drizzle migration folder as an ordered series of canonical schemas."""
    root = Path(path)
    if root.is_file():
        if root.name == JOURNAL_NAME:
            root = root.parent.parent if root.parent.name == "meta" else root.parent
        else:
            raise MalformedSnapshotError(
                f"{root} is a single document; use load() for one snapshot or pass its folder"
            )
    if not root.is_dir():
        raise MalformedSnapshotError(f"{root} is not a directory")

    journal_file = _find_meta(root)
    warnings: list[str] = []
    if journal_file is not None:
        journal = read_json(journal_file)
        layout = "journal"
        resolved = _resolve_journal(journal_file, journal)
        journal_version = str(journal.get("version")) if journal.get("version") is not None else None
        journal_dialect = journal.get("dialect")
    else:
        resolved = _resolve_folders(root)
        if not resolved:
            raise SnapshotChainError(
                f"{root} has neither meta/{JOURNAL_NAME} nor a folder containing snapshot.json"
            )
        layout = "folder"
        journal_version = None
        journal_dialect = None

    if not resolved:
        return MigrationSeries(dialect=normalize_dialect(journal_dialect or "postgresql"), entries=[], layout=layout)

    entries: list[MigrationEntry] = []
    states: dict[str, list[dict]] = {}
    known_ids: list[str] = []
    claimed_parents: dict[str, str] = {}
    lineage: dict[str, list[str]] = {}
    dialect: str | None = None
    previous_when: int | None = None

    for entry, snapshot_path, sql_path in resolved:
        data = read_json(snapshot_path)
        if not isinstance(data, dict):
            raise MalformedSnapshotError("must hold an object", path=str(snapshot_path))
        schema, rows = _materialized(data, path=snapshot_path, states=states)
        if rows is not None and schema.id:
            states[schema.id] = rows

        if dialect is None:
            dialect = schema.dialect
        elif schema.dialect != dialect:
            raise SnapshotChainError(
                f"{_label(snapshot_path)} uses dialect {schema.dialect!r} but the series is {dialect!r}"
            )
        if journal_dialect is not None:
            try:
                if normalize_dialect(journal_dialect) != schema.dialect:
                    raise SnapshotChainError(
                        f"the journal declares dialect {journal_dialect!r} but "
                        f"{_label(snapshot_path)} declares {schema.dialect!r}"
                    )
            except MalformedSnapshotError:
                pass

        parents = list(schema.prevIds)
        # A squashed 1.x migration lists every migration it folds up, including the ancestors of
        # the migration before it. Re-pointing at one of those is not a fork.
        ancestors: set[str] = set()
        pending = [parent for parent in parents if parent != ORIGIN_ID]
        while pending:
            for grand in lineage.get(pending.pop(), ()):
                if grand not in ancestors:
                    ancestors.add(grand)
                    pending.append(grand)
        for parent in parents:
            if parent == ORIGIN_ID:
                continue
            if parent in claimed_parents and parent not in ancestors:
                raise SnapshotChainError(
                    f"{_label(snapshot_path)} and {claimed_parents[parent]} both point at parent "
                    f"snapshot {parent}"
                )
            claimed_parents[parent] = _label(snapshot_path)
        if entries and parents and parents[0] != entries[-1].schema.id:
            raise SnapshotChainError(
                f"{_label(snapshot_path)} follows {parents[0]!r}, but the previous snapshot is "
                f"{entries[-1].schema.id!r}"
            )
        if len(parents) > 1:
            warnings.append(
                f"{_label(snapshot_path)} merges {len(parents)} parents: {', '.join(parents)}"
            )
        if schema.id in known_ids:
            raise SnapshotChainError(f"snapshot id {schema.id!r} is used more than once")
        known_ids.append(schema.id)
        lineage[schema.id] = parents

        when = entry.get("when")
        if isinstance(when, int) and previous_when is not None and when <= previous_when:
            warnings.append(
                f"{entry.get('tag')!r} (when: {when}) does not follow the previous entry's "
                f"timestamp {previous_when}; the migrator would skip it"
            )
        if isinstance(when, int):
            previous_when = when
        idx = entry.get("idx", entry.get("id"))
        if isinstance(idx, int) and idx != len(entries):
            warnings.append(f"{entry.get('tag')!r} has idx {idx} at position {len(entries)}")

        entries.append(
            MigrationEntry(
                idx=len(entries),
                tag=str(entry.get("tag") or snapshot_path.parent.name),
                when=when if isinstance(when, int) else None,
                breakpoints=bool(entry.get("breakpoints", True)),
                snapshot_path=snapshot_path,
                sql_path=sql_path,
                schema=schema,
                version=str(data.get("version")),
                prevIds=parents,
            )
        )

    return MigrationSeries(
        dialect=dialect or "postgresql",
        entries=entries,
        warnings=warnings,
        journal_version=journal_version,
        layout=layout,
    )
