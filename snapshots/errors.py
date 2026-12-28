"""Errors raised by the snapshots tooling.

Every error carries a human-readable message and, when the tool knows it, the ``path`` of the
document that caused the failure. :meth:`SnapshotError.locate` attaches that path once, at the
public entry point, so the converters deep below do not each have to remember it.
"""


class SnapshotError(Exception):
    """Base class for every failure in this package."""

    code = "snapshot_error"
    path = None

    def __init__(self, message: str, *, path: str | None = None):
        self.message = message
        self.path = path
        super().__init__(self._render())

    def _render(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message

    def locate(self, path) -> "SnapshotError":
        """Name the file this error came from, unless it already does."""
        if path and self.path is None:
            self.path = str(path)
            self.args = (self._render(),)
        return self


class MalformedSnapshotError(SnapshotError):
    """A document is missing a required field or has a field of the wrong type."""

    code = "malformed_snapshot"

    def __init__(self, message: str, *, path=None, entity=None, field=None):
        self.entity = entity
        self.field = field
        location = " ".join(part for part in (entity and f"[{entity}]", field and f"at '{field}'") if part)
        super().__init__(f"{message}{(' ' + location) if location else ''}", path=path)


class UnsupportedVersionError(SnapshotError):
    """The snapshot or journal declares a version this tool cannot read."""

    code = "unsupported_version"

    def __init__(self, message: str, *, version=None, kind=None, path=None):
        self.version = version
        self.kind = kind
        super().__init__(message, path=path)


class UnsupportedDialectError(SnapshotError):
    """The document uses a dialect this tool does not map."""

    code = "unsupported_dialect"

    def __init__(self, message: str, *, dialect=None, path=None):
        self.dialect = dialect
        super().__init__(message, path=path)


class DuplicateEntityError(SnapshotError):
    """Two entries claim the same identity; a snapshot lists each entity once."""

    code = "duplicate_entity"

    def __init__(self, message: str, *, entity_type=None, key=None, path=None):
        self.entity_type = entity_type
        self.key = key
        super().__init__(message, path=path)


class InvalidReferenceError(SnapshotError):
    """An index, key or constraint points at something the snapshot does not declare."""

    code = "invalid_reference"


class SnapshotChainError(SnapshotError):
    """The journal and snapshot parent links do not form the claimed series."""

    code = "chain_error"


class DeltaRequiresParentError(SnapshotError):
    """A delta snapshot was loaded on its own and cannot be materialized."""

    code = "delta_requires_parent"


class FormatConflictError(SnapshotError):
    """A document claims more than one snapshot format at once."""

    code = "format_conflict"
