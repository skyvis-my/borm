"""Shared paths and helpers for the snapshots tests."""

from __future__ import annotations

import functools
import json
import pathlib
from typing import Any

import snapshots

FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "fixtures"
DRIZZLE = FIXTURES / "drizzle"
NATIVE = FIXTURES / "native"
INVALID = FIXTURES / "invalid"

#: Every Drizzle fixture folder, and how each one stores its migrations.
JOURNAL_LAYOUT = (
    "mysql-v5",
    "pg-v5-features",
    "pg-v6-rename",
    "pg-v7-chain",
    "pg-v7-features",
    "pg-v7-pair",
    "pg-v7-rename",
    "sqlite-v6",
)
FOLDER_LAYOUT = (
    "v10-entities-chain",
    "v10-entities-indexdeltas",
    "v10-entities-pair",
    "v8-entities-chain",
    "v8-entities-features",
    "v8-entities-pair",
    "v9-entities-features",
)
DRIZZLE_FIXTURES = JOURNAL_LAYOUT + FOLDER_LAYOUT
ENTITY_FIXTURES = FOLDER_LAYOUT
NATIVE_FIXTURES = ("basic.snapshot.json", "full.snapshot.json", "sqlite.snapshot.json")

MISSING = "<missing>"


def read(path: str | pathlib.Path) -> Any:
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def documents(name: str) -> tuple[pathlib.Path, ...]:
    """The snapshot documents of a fixture, in series order."""
    folder = DRIZZLE / name
    meta = folder / "meta"
    journal = meta / "_journal.json"
    if journal.exists():
        return tuple(meta / f"{int(entry['idx']):04d}_snapshot.json" for entry in read(journal)["entries"])
    return tuple(sorted(p / "snapshot.json" for p in folder.iterdir() if (p / "snapshot.json").is_file()))


def entity(name: str, index: int = 0) -> dict:
    """The raw 1.x snapshot document of one entry."""
    return read(documents(name)[index])


@functools.lru_cache(maxsize=None)
def rows_per_file(name: str) -> tuple[tuple[dict, ...], ...]:
    """The ``ddl`` of every document in a fixture; a delta contributes no rows of its own."""
    return tuple(tuple(entity(name, index).get("ddl") or () for index in range(len(documents(name)))))


def rows(name: str, index: int = 0) -> list[dict]:
    """Copies, because several tests hand edited rows to derived fixtures."""
    return [dict(row) for row in rows_per_file(name)[index]]


def index_names(schema: snapshots.Schema) -> list[str]:
    return [index.name for table in schema.tables for index in table.indexes]


@functools.lru_cache(maxsize=None)
def series(name: str) -> snapshots.MigrationSeries:
    """The loaded fixture series. Cached objects are shared between tests: read, do not mutate."""
    return snapshots.load_migrations(DRIZZLE / name)


@functools.lru_cache(maxsize=None)
def latest(name: str) -> snapshots.Schema:
    return series(name).latest


@functools.lru_cache(maxsize=None)
def entry(name: str, index: int) -> snapshots.MigrationEntry:
    return series(name).entries[index]


@functools.lru_cache(maxsize=None)
def native(name: str) -> snapshots.Schema:
    filename = name if name.endswith(".json") else f"{name}.snapshot.json"
    return snapshots.load(NATIVE / filename)


def canonical(name: str, index: int = -1) -> dict:
    """The canonical mapping of a fixture entry, without the fields that identify the file."""
    data = snapshots.to_dict(series(name).entries[index].schema)
    data.pop("id")
    data.pop("prevIds")
    return data


def diff(left: Any, right: Any, path: str = "") -> list[tuple[str, Any, Any]]:
    """Every leaf that differs between two canonical mappings, as ``(path, left, right)``."""
    if isinstance(left, dict) and isinstance(right, dict):
        found: list[tuple[str, Any, Any]] = []
        for key in sorted(set(left) | set(right)):
            found += diff(left.get(key, MISSING), right.get(key, MISSING), f"{path}/{key}")
        return found
    if isinstance(left, list) and isinstance(right, list):
        found = []
        if len(left) != len(right):
            found.append((f"{path}#len", len(left), len(right)))
        for index, (a, b) in enumerate(zip(left, right)):
            found += diff(a, b, f"{path}[{index}]")
        return found
    if left != right:
        return [(path, left, right)]
    return []


def divergence(name_a: str, name_b: str, index_a: int = -1, index_b: int = -1) -> list[tuple[str, Any, Any]]:
    """The canonical-level differences between two fixtures, ignoring snapshot identity."""
    return diff(canonical(name_a, index_a), canonical(name_b, index_b))
