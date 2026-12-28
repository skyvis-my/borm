"""Deterministic serialization for the canonical snapshot format.

``dumps`` is a pure function of the model: the same schema always produces the same
bytes, independently of the order the source document happened to use. Nothing here
reads the filesystem or the clock.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .errors import MalformedSnapshotError, UnsupportedVersionError
from .model import FORMAT_NAME, FORMAT_VERSION, Schema

TRAILING_NEWLINE = True


def to_dict(schema: Schema) -> dict:
    """The canonical mapping for ``schema``, in canonical key order."""
    return schema.to_dict()


def dumps(schema: Schema, *, indent: int = 2) -> str:
    """Serialize ``schema`` to canonical JSON text.

    Key order comes from :meth:`Schema.to_dict`, which is built in a fixed order, so
    ``sort_keys`` is deliberately not used: it would reorder the document away from the
    documented layout while adding nothing to determinism.
    """
    if not isinstance(schema, Schema):
        raise TypeError(f"dumps expects a Schema, got {type(schema).__name__}")
    text = json.dumps(
        to_dict(schema),
        indent=indent,
        ensure_ascii=False,
        separators=(",", ": ") if indent else (",", ":"),
    )
    return text + ("\n" if TRAILING_NEWLINE else "")


def dumps_bytes(schema: Schema, *, indent: int = 2) -> bytes:
    return dumps(schema, indent=indent).encode("utf-8")


def digest(schema: Schema) -> str:
    """SHA-256 of the canonical bytes; two schemas agree iff the digests do."""
    return hashlib.sha256(dumps_bytes(schema)).hexdigest()


def from_dict(data: Any, *, path: str | None = None) -> Schema:
    if not isinstance(data, dict):
        raise MalformedSnapshotError("a snapshot must be a JSON object", entity="snapshot", path=path)
    declared = data.get("format")
    if declared is not None and declared != FORMAT_NAME:
        raise MalformedSnapshotError(
            f"unknown snapshot format {declared!r}; expected {FORMAT_NAME!r}",
            entity="snapshot",
            field="format",
            path=path,
        )
    version = data.get("formatVersion", FORMAT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool):
        raise MalformedSnapshotError(
            f"snapshot formatVersion {version!r} must be an integer",
            entity="snapshot",
            field="formatVersion",
            path=path,
        )
    if version != FORMAT_VERSION:
        raise UnsupportedVersionError(
            f"snapshot formatVersion {version} is not the {FORMAT_VERSION} this tool writes",
            version=version,
            kind="format",
        )
    return Schema.from_dict(data, path=path)


def dump(schema: Schema, path: str | Path, *, indent: int = 2) -> Path:
    """Write canonical JSON to ``path`` and return it."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dumps(schema, indent=indent), encoding="utf-8")
    return target
