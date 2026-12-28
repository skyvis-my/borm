"""Migration file discovery and the checksum that anchors drift detection."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field

from .errors import AmbiguousOrderError, SourceError
from ._sqlsplit import Statement, code_mask, split_statements

__all__ = ["Migration", "Directives", "discover", "checksum", "normalize"]

_SEQUENCE = re.compile(r"^(?P<seq>\d+)(?:[-_].*)?$")
_DIRECTIVE_HEAD = re.compile(
    r"^[ \t]*--[ \t]*bloodflow:[ \t]*(?P<rest>.*?)[ \t]*$", re.IGNORECASE | re.MULTILINE
)
_DIRECTIVE_PART = re.compile(r"^(?P<key>[a-z0-9_-]+)(?:[ \t]*=[ \t]*(?P<val>\S+))?$", re.IGNORECASE)
_DURATION = re.compile(r"^(?P<num>\d+(?:\.\d+)?)(?P<unit>ms|s|m)?$", re.IGNORECASE)
_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0"}


@dataclass(frozen=True)
class Directives:
    """Per-file policy parsed from ``-- bloodflow: key=value`` header comments."""

    transactional: bool = True
    concurrent_index: bool = False
    resumable: bool = False
    timeout: float | None = None
    lock_timeout: float | None = None
    max_passes: int | None = None
    initial_cursor: str = ""


@dataclass(frozen=True)
class Migration:
    """One ``.sql`` file on disk, ready to be applied."""

    filename: str
    sequence: int
    checksum: str
    statements: tuple[Statement, ...]
    directives: Directives = field(default_factory=Directives)

    @property
    def migration_id(self) -> str:
        return self.filename[:-4]

    @property
    def transactional(self) -> bool:
        return self.directives.transactional

    @property
    def resumable(self) -> bool:
        return self.directives.resumable

    @property
    def concurrent_index(self) -> bool:
        return self.directives.concurrent_index

    @property
    def max_passes(self) -> int | None:
        return self.directives.max_passes

    @property
    def initial_cursor(self) -> str:
        return self.directives.initial_cursor


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    mask = code_mask(text)
    lines = []
    offset = 0
    for line in text.split("\n"):
        offset += len(line)
        # Whitespace before a newline inside a literal is part of the value.
        lines.append(line.rstrip() if offset == len(text) or mask[offset] else line)
        offset += 1
    return "\n".join(lines).strip() + "\n"


def checksum(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def _duration(value: str) -> float:
    m = _DURATION.match(value)
    if not m:
        raise SourceError(f"invalid duration {value!r}; use e.g. 30s, 250ms, 5m")
    num = float(m.group("num"))
    unit = (m.group("unit") or "s").lower()
    return num * {"ms": 0.001, "s": 1, "m": 60}[unit]


def parse_directives(sql: str, *, origin: str) -> Directives:
    args: dict[str, str | None] = {}
    mask = None
    for match in _DIRECTIVE_HEAD.finditer(sql):
        # Only a newline outside a quoted construct or block comment starts
        # a new SQL line. A directive in a function body is data.
        if match.start():
            if mask is None:
                mask = code_mask(sql, origin=origin)
            if not mask[match.start() - 1]:
                continue
        rest = match.group("rest")
        part = _DIRECTIVE_PART.match(rest)
        if part is None:
            raise SourceError(
                f"{origin}: cannot parse 'bloodflow: {rest}'. Use one key per line, for "
                "example 'bloodflow: resumable' or 'bloodflow: timeout=30s'."
            )
        key = part.group("key").lower().replace("-", "_")
        args[key] = part.group("val")
    known = {
        "transactional",
        "non_transactional",
        "concurrent_index",
        "resumable",
        "timeout",
        "lock_timeout",
        "max_passes",
        "cursor",
    }
    unknown = set(args) - known
    if unknown:
        raise SourceError(f"{origin}: unknown directive(s): {', '.join(sorted(unknown))}")

    def bool_of(key: str, default: bool) -> bool:
        if key not in args:
            return default
        val = args[key]
        if val is None:
            return True
        low = val.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise SourceError(f"{origin}: bloodflow: {key}={val!r} is not a boolean")

    timeout = args.get("timeout")
    lock = args.get("lock_timeout")
    passes = args.get("max_passes")
    cursor = args.get("cursor")
    explicit_transactional = "transactional" in args or "non_transactional" in args
    transactional = bool_of("transactional", True)
    if bool_of("non_transactional", False):
        transactional = False
    concurrent = bool_of("concurrent_index", False)
    if concurrent:
        # PostgreSQL refuses CREATE INDEX CONCURRENTLY inside a transaction block,
        # so the directive implies the policy unless the file argues for the opposite.
        if explicit_transactional and transactional:
            raise SourceError(
                f"{origin}: concurrent_index=true conflicts with transactional=true"
            )
        transactional = False
    try:
        return Directives(
            transactional=transactional,
            concurrent_index=concurrent,
            resumable=bool_of("resumable", False),
            timeout=_duration(timeout) if timeout else None,
            lock_timeout=_duration(lock) if lock else None,
            max_passes=int(passes) if passes else None,
            initial_cursor="" if cursor is None else cursor,
        )
    except ValueError as exc:
        raise SourceError(f"{origin}: {exc}") from exc


def discover(directory: str) -> list[Migration]:
    """Return every ``*.sql`` in *directory*, oldest first.

    Ordering is by leading integer sequence in the filename. A file without a
    numeric prefix, or two files sharing one, is an error.
    """
    if not os.path.isdir(directory):
        raise SourceError(f"migration directory not found: {directory}")
    names = sorted(
        n for n in os.listdir(directory) if n.endswith(".sql") and not n.startswith(".")
    )
    seen: dict[int, list[str]] = {}
    out: list[Migration] = []
    for name in names:
        stem = name[:-4]
        m = _SEQUENCE.match(stem)
        if not m:
            raise SourceError(
                f"{name}: filename must start with a sequence number, e.g. 0001_init.sql"
            )
        seq = int(m.group("seq"))
        seen.setdefault(seq, []).append(name)
        path = os.path.join(directory, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except UnicodeDecodeError as exc:
            raise SourceError(f"{name}: not valid UTF-8: {exc}") from exc
        statements = tuple(split_statements(raw, origin=name))
        if not statements:
            raise SourceError(f"{name}: contains no executable statements")
        out.append(
            Migration(
                filename=name,
                sequence=seq,
                checksum=checksum(raw),
                statements=statements,
                directives=parse_directives(raw, origin=name),
            )
        )
    dupes = {s: ns for s, ns in seen.items() if len(ns) > 1}
    if dupes:
        seq, names_list = sorted(dupes.items())[0]
        raise AmbiguousOrderError(seq, names_list)
    out.sort(key=lambda mig: (mig.sequence, mig.filename))
    return out
