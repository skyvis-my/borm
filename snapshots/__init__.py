"""Deterministic schema snapshots and Drizzle snapshot import.

Plan scope 12: deterministic schema serialization, Drizzle journal and snapshot import
for 0.x and 1.x, and the compatibility fixtures that prove it. Standard library only;
nothing here opens a network connection or a database.

    >>> import snapshots
    >>> schema = snapshots.load("snapshots/fixtures/drizzle/pg-v7-features/meta/0000_snapshot.json")
    >>> text = snapshots.dumps(schema)

:func:`load` accepts a canonical Bloodflow snapshot, a Drizzle 0.x nested snapshot, a
Drizzle 1.x entity snapshot, a ``_journal.json``, or a migration folder (which yields its
latest state). Use :func:`load_migrations` when the whole series is wanted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .drizzle import (
    ENTITY_KEYS,
    ENTITY_VERSIONS,
    NESTED_VERSIONS,
    ORIGIN_ID,
    UNMAPPED_ENTITIES,
    apply_deltas,
    entity_key,
    from_drizzle,
    is_bloodflow,
    is_derived_name,
    is_drizzle_journal,
    is_drizzle_snapshot,
    is_entity_snapshot,
    merge_states,
    normalize_dialect,
    snapshot_rows,
    split_entity_key,
)
from .errors import (
    DeltaRequiresParentError,
    DuplicateEntityError,
    FormatConflictError,
    InvalidReferenceError,
    MalformedSnapshotError,
    SnapshotChainError,
    SnapshotError,
    UnsupportedDialectError,
    UnsupportedVersionError,
)
from .journal import MigrationEntry, MigrationSeries, load_migrations, read_json
from .model import (
    FORMAT_NAME,
    FORMAT_VERSION,
    REFERENTIAL_ACTIONS,
    SUPPORTED_DIALECTS,
    CheckConstraint,
    Column,
    EnumType,
    ForeignKey,
    Index,
    IndexColumn,
    Policy,
    PrimaryKey,
    Rename,
    Role,
    Schema,
    Sequence,
    Table,
    UniqueConstraint,
    View,
)
from .serialize import digest, dump, dumps, dumps_bytes, from_dict, to_dict

__all__ = [
    # core
    "load",
    "loads",
    "dump",
    "dumps",
    "dumps_bytes",
    "to_dict",
    "from_dict",
    "digest",
    "format_of",
    # model
    "Schema",
    "Table",
    "Column",
    "PrimaryKey",
    "Index",
    "IndexColumn",
    "ForeignKey",
    "UniqueConstraint",
    "CheckConstraint",
    "View",
    "EnumType",
    "Sequence",
    "Role",
    "Policy",
    "Rename",
    "SUPPORTED_DIALECTS",
    "REFERENTIAL_ACTIONS",
    "FORMAT_NAME",
    "FORMAT_VERSION",
    # drizzle import
    "from_drizzle",
    "load_migrations",
    "MigrationSeries",
    "MigrationEntry",
    "normalize_dialect",
    "is_drizzle_snapshot",
    "is_drizzle_journal",
    "is_entity_snapshot",
    "is_bloodflow",
    "is_derived_name",
    "NESTED_VERSIONS",
    "ENTITY_VERSIONS",
    "UNMAPPED_ENTITIES",
    "ENTITY_KEYS",
    "ORIGIN_ID",
    "entity_key",
    "split_entity_key",
    "apply_deltas",
    "merge_states",
    "snapshot_rows",
    # errors
    "SnapshotError",
    "MalformedSnapshotError",
    "UnsupportedVersionError",
    "UnsupportedDialectError",
    "DuplicateEntityError",
    "InvalidReferenceError",
    "SnapshotChainError",
    "DeltaRequiresParentError",
    "FormatConflictError",
]


def format_of(data: Any, *, path: str | None = None) -> str:
    """``"bloodflow"``, ``"drizzle-nested"``, ``"drizzle-entities"`` or ``"journal"``."""
    if not isinstance(data, dict):
        raise MalformedSnapshotError("a snapshot must be a JSON object", path=path)
    if is_bloodflow(data):
        return "bloodflow"
    if is_drizzle_journal(data):
        return "journal"
    if data.get("format") is not None:
        raise FormatConflictError(
            f"unknown snapshot format {data['format']!r}", path=path
        )
    if is_entity_snapshot(data):
        return "drizzle-entities"
    if is_drizzle_snapshot(data):
        return "drizzle-nested"
    raise MalformedSnapshotError(
        "unrecognized document: expected a bloodflow snapshot, a Drizzle snapshot "
        "or a migration journal",
        path=path,
    )


def loads(text: str, *, path: str | None = None) -> Schema:
    """Parse snapshot JSON of any supported format into a canonical :class:`Schema`."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise MalformedSnapshotError(f"invalid JSON: {error}", path=path) from error
    return load_dict(data, path=path)


def load_dict(data: Any, *, path: str | None = None, state: list[dict] | None = None) -> Schema:
    """Convert an already-parsed document of any supported format."""
    try:
        kind = format_of(data, path=path)
    except SnapshotError as error:
        raise error.locate(path) from None
    if kind == "bloodflow":
        try:
            return from_dict(data, path=path)
        except SnapshotError as error:
            raise error.locate(path) from None
    if kind == "journal":
        raise SnapshotChainError(
            f"{path or 'this file'} is a migration journal; call load() with its folder or "
            "load_migrations() for the whole series"
        )
    try:
        return from_drizzle(data, path=path, state=state)
    except SnapshotError as error:
        raise error.locate(path) from None


def load(path: str | Path, *, state: list[dict] | None = None) -> Schema:
    """Load ``path`` as a canonical :class:`Schema`.

    Accepts a snapshot file in any supported format, a ``_journal.json``, or a migration
    folder — for the latter two the latest state of the series is returned.
    """
    target = Path(path)
    if target.is_dir():
        return load_migrations(target).latest
    if not target.exists():
        raise MalformedSnapshotError(f"no such snapshot: {target}", path=str(target))
    data = read_json(target)
    if format_of(data, path=str(target)) == "journal":
        folder = target.parent.parent if target.parent.name == "meta" else target.parent
        return load_migrations(folder).latest
    return load_dict(data, path=str(target), state=state)


__version__ = "0.1.0"
