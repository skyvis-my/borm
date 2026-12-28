"""Type normalisation, SQLite affinity rules and lossy-change classification.

Two different questions are answered here:

* **comparison** -- :func:`canonical_type` reduces a declared type to a form where
  equality means "no migration is needed" for that dialect. PostgreSQL keeps
  length/precision because they are enforced. SQLite collapses to one of the five
  storage affinities because length and unsignedness are not enforced at all, so
  ``varchar(50) -> varchar(255)`` is deliberately *not* a change for SQLite.
* **emission** -- :func:`emit_type` produces DDL text that is valid for the target
  dialect, mapping generic (Drizzle flavoured) type names onto dialect types.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schema import POSTGRES, SQLITE, Column

_TYPE_RE = re.compile(
    r"^\s*(?P<base>[a-zA-Z_][a-zA-Z_0-9 ]*?)\s*"
    r"(?:\(\s*(?P<params>[^)]*)\s*\))?\s*(?P<array>\[\s*\]*)?\s*$"
)

_PG_ALIASES = {
    "int": "integer",
    "int4": "integer",
    "int8": "bigint",
    "int2": "smallint",
    "serial": "integer",
    "bigserial": "bigint",
    "smallserial": "smallint",
    "serial8": "bigint",
    "serial4": "integer",
    "bool": "boolean",
    "character varying": "varchar",
    "varchar": "varchar",
    "character": "char",
    "bpchar": "char",
    "decimal": "numeric",
    "float8": "double precision",
    "float": "double precision",
    "float4": "real",
    "double precision": "double precision",
    "timestamp without time zone": "timestamp",
    "timestamp with time zone": "timestamptz",
    "time without time zone": "time",
    "time with time zone": "timetz",
    "interval": "interval",
    "bytea": "bytea",
    "text": "text",
    "uuid": "uuid",
    "json": "json",
    "jsonb": "jsonb",
    "date": "date",
    "money": "money",
    "inet": "inet",
    "cidr": "cidr",
    "macaddr": "macaddr",
    "xml": "xml",
    "tsvector": "tsvector",
    "bit": "bit",
}

_PG_DISPLAY = {
    "integer": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "boolean": "boolean",
    "double precision": "double precision",
    "real": "real",
    "varchar": "character varying",
    "char": "character",
}

_SERIAL_FOR = {"smallint": "smallserial", "integer": "serial", "bigint": "bigserial"}
SERIAL_NAMES = ("serial", "serial4", "serial2", "serial8", "bigserial", "smallserial")
INTEGER_TYPES = ("smallint", "integer", "bigint")

_INTEGER_RANK = {"smallint": 0, "integer": 1, "bigint": 2}

# Generic/Drizzle style type names mapped onto what each dialect understands.
_SQLITE_TYPES = {
    "integer": "INTEGER",
    "int": "INTEGER",
    "bigint": "INTEGER",
    "smallint": "INTEGER",
    "tinyint": "INTEGER",
    "mediumint": "INTEGER",
    "serial": "INTEGER",
    "bigserial": "INTEGER",
    "smallserial": "INTEGER",
    "boolean": "INTEGER",
    "bool": "INTEGER",
    "real": "REAL",
    "float": "REAL",
    "double": "REAL",
    "double precision": "REAL",
    "float4": "REAL",
    "float8": "REAL",
    "numeric": "NUMERIC",
    "decimal": "NUMERIC",
    "text": "TEXT",
    "clob": "TEXT",
    "character varying": "TEXT",
    "char": "TEXT",
    "timestamp": "TEXT",
    "timestamptz": "TEXT",
    "date": "TEXT",
    "time": "TEXT",
    "datetime": "TEXT",
    "uuid": "TEXT",
    "json": "TEXT",
    "jsonb": "TEXT",
    "bytea": "BLOB",
    "blob": "BLOB",
    "interval": "NUMERIC",
    "inet": "TEXT",
    "money": "NUMERIC",
    "xml": "TEXT",
}

@dataclass(frozen=True)
class ParsedType:
    base: str
    params: tuple[str, ...]
    array: int

    def render(self) -> str:
        out = self.base
        if self.params:
            out += "(" + ",".join(self.params) + ")"
        out += "[]" * self.array
        return out


def parse_type(declared: str) -> ParsedType:
    # PostgreSQL format_type puts precision before the time zone qualifier.
    declared = re.sub(
        r"^\s*(timestamp|time)\s*(\(\s*\d+\s*\))\s+(with(?:out)?\s+time\s+zone)",
        r"\1 \3\2", declared, flags=re.I,
    )
    match = _TYPE_RE.match(declared)
    if not match:  # pragma: no cover - regex accepts almost everything
        raise ValueError(f"cannot parse column type {declared!r}")
    base = re.sub(r"\s+", " ", match.group("base").strip().lower())
    params_raw = match.group("params")
    params = tuple(p.strip().lower() for p in params_raw.split(",") if p.strip()) if params_raw else ()
    array = match.group("array").count("[]") if match.group("array") else 0
    return ParsedType(base=base, params=params, array=array)


def sqlite_affinity(declared: str) -> str:
    """Storage affinity, following the rules in the SQLite datatype document."""
    type_text = declared.upper()
    if "INT" in type_text:
        return "INTEGER"
    if "CHAR" in type_text or "CLOB" in type_text or "TEXT" in type_text:
        return "TEXT"
    if "BLOB" in type_text or not type_text.strip():
        return "BLOB"
    if "REAL" in type_text or "FLOA" in type_text or "DOUB" in type_text:
        return "REAL"
    return "NUMERIC"


def canonical_type(dialect: str, declared: str) -> str:
    """Comparison form. Equal values mean no DDL is required for that dialect.

    For SQLite an explicitly known declaration wins (``boolean`` -> ``INTEGER``, the way
    every SQLite driver actually stores it) and unknown names fall back to the
    documented substring rule in :func:`sqlite_affinity`.
    """
    parsed = parse_type(declared)
    if dialect == SQLITE:
        if parsed.base in _SQLITE_TYPES:
            return _SQLITE_TYPES[parsed.base]
        return sqlite_affinity(parsed.base)
    base = _PG_ALIASES.get(parsed.base, parsed.base)
    if base in ("varchar", "char", "numeric", "bit") or parsed.params:
        params = parsed.params
        if base == "varchar" and not params:
            return "text"
        if base == "char" and not params:
            params = ("1",)
        if base == "numeric":
            params = _normalise_numeric_params(params)
        return ParsedType(base, params, parsed.array).render()
    if base == "text" and parsed.array == 0:
        return "text"
    return ParsedType(base, parsed.params, parsed.array).render()


def _normalise_numeric_params(params: tuple[str, ...]) -> tuple[str, ...]:
    if not params:
        return ()
    if len(params) == 1:
        return (params[0], "0")
    return (params[0], params[1])


def is_auto_increment(dialect: str, column: Column) -> bool:
    """Postgres spells identity out in the type name, so accept both forms."""
    if column.auto_increment:
        return True
    return dialect == POSTGRES and parse_type(column.type).base in SERIAL_NAMES


def integer_family(dialect: str, declared: str) -> bool:
    # SQLite canonicalises to upper case ("INTEGER"), so compare case-insensitively.
    return canonical_type(dialect, declared).split("(")[0].lower() in INTEGER_TYPES


def cast_type(dialect: str, column: Column) -> str:
    """Type text for ``SET DATA TYPE`` / ``CAST``: a real type, never ``serial``."""
    return canonical_type(dialect, column.type)


def emit_type(dialect: str, column: Column) -> str:
    """DDL text for ``column`` that is valid in ``dialect``."""
    parsed = parse_type(column.type)
    if dialect == SQLITE:
        # SQLite accepts any type name; only rewrite the ones whose canonical PG
        # spelling is not valid DDL there.
        if parsed.base in _SQLITE_TYPES:
            return _SQLITE_TYPES[parsed.base]
        return parsed.render()
    auto = is_auto_increment(dialect, column)
    base = _PG_ALIASES.get(parsed.base, parsed.base)
    if auto and not parsed.array and column.default is None and base in _SERIAL_FOR:
        return _SERIAL_FOR[base]
    if parsed.array:
        return _pg_array_render(parsed)
    return canonical_type(dialect, column.type)


def _pg_array_render(parsed: ParsedType) -> str:
    base = _PG_ALIASES.get(parsed.base, parsed.base)
    return ParsedType(base, parsed.params, parsed.array).render()


def type_change(dialect: str, source: str, target: str) -> str:
    """Classify a type change: ``equal``, ``widen``, ``narrow`` or ``cast``.

    ``narrow`` and ``cast`` can lose or misrepresent stored values.
    """
    src = canonical_type(dialect, source)
    dst = canonical_type(dialect, target)
    if src == dst:
        return "equal"
    if dialect == SQLITE:
        # Affinity change reinterprets comparisons and converts on write.
        return "cast"
    if src in _INTEGER_RANK and dst in _INTEGER_RANK:
        return "widen" if _INTEGER_RANK[src] < _INTEGER_RANK[dst] else "narrow"
    if src in _INTEGER_RANK:
        if dst in ("real", "double precision", "numeric"):
            return "widen"
        if dst == "text":
            return "cast"
    if dst in _INTEGER_RANK:
        if src in ("real", "double precision", "numeric"):
            return "narrow"
        if src == "text":
            return "narrow"
    if src == "boolean" and dst == "text":
        return "cast"
    if src.startswith("varchar(") and dst.startswith("varchar("):
        return "widen" if _char_len(src) <= _char_len(dst) else "narrow"
    if src.startswith("varchar(") and dst == "text":
        return "widen"
    if src == "text" and dst.startswith("varchar("):
        return "narrow"
    if src == "text" and dst.startswith("char("):
        return "narrow"
    if src.startswith("char(") and dst == "text":
        return "widen"
    if src.startswith("numeric") and dst.startswith("numeric"):
        return "widen" if _numeric_fits(_params(src), _params(dst)) else "narrow"
    if src == "date" and dst in ("timestamp", "timestamptz"):
        return "widen"
    if src == "timestamp" and dst == "timestamptz":
        return "cast"
    if src == "timestamptz" and dst in ("timestamp", "date"):
        return "narrow"
    if src in ("real", "double precision") and dst in ("real", "double precision"):
        return "widen" if src == "real" else "narrow"
    if src.startswith("varchar(") and dst.startswith("numeric"):
        return "cast"
    return "cast"


def _params(canonical: str) -> tuple[str, ...]:
    match = re.match(r"^[a-z ]*\((.*)\)$", canonical)
    if not match:
        return ()
    return tuple(p.strip() for p in match.group(1).split(","))


def _char_len(canonical: str) -> int:
    params = _params(canonical)
    try:
        return int(params[0])
    except (IndexError, ValueError):
        return 1 << 30


def _numeric_fits(src: tuple[str, ...], dst: tuple[str, ...]) -> bool:
    def split(params: tuple[str, ...]) -> tuple[int, int]:
        try:
            precision = int(params[0])
        except (IndexError, ValueError):
            return (1 << 30, 1 << 30)
        try:
            return (precision, int(params[1]))
        except (IndexError, ValueError):
            return (precision, 0)

    src_p, src_s = split(src)
    dst_p, dst_s = split(dst)
    return dst_p >= src_p and dst_s >= src_s
