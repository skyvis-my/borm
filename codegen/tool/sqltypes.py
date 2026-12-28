"""Declared SQL types resolved to logical types, then to Blood types.

The mapping is deliberately narrow and total. A column whose type the tool does not know is a
diagnostic, never a silent `str`, because a wrong-but-compiling model type is worse than a build that
stops: the projection would decode real values into the wrong shape at run time and every caller
would inherit that. Unknown types become `str` only when a caller opts in with `--on-unknown text`,
the escape hatch for a type whose codec is not written yet.

Exact decimals and timestamps stay textual here on purpose. Scope 8 (`codecs`) owns their owned
representations; when it lands, only this table and the selector methods below change, because every
generated call site goes through one of the five Blood types here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from diagnostics import DiagnosticList

# logical name -> (Blood type, Value variant, Params push, Row read)
_BASE: dict[str, tuple[str, str, str, str]] = {
    "i64": ("i64", "I64", "push_i64", "i64_at"),
    "bool": ("bool", "Bool", "push_bool", "bool_at"),
    "f64": ("f64", "F64", "push_f64", "f64_at"),
    "str": ("str", "Text", "push_text", "text_at"),
    "Vec<u8>": ("Vec<u8>", "Bytes", "push_bytes", "bytes_at"),
}

# The Blood types that copy as words. A struct whose fields are all of these can be `@derive(Copy)`;
# `str` and `Vec<u8>` own a 24-byte buffer and copying one duplicates it.
_COPY_BLOOD = frozenset(("i64", "bool", "f64"))

# A resolved type: which Blood variant of LogicalType it names, and the Blood type it emits.
SMALLINT = "SmallInt"
INTEGER = "Integer"
BIGINT = "BigInt"
BOOLEAN = "Boolean"
REAL = "Real"
DOUBLE = "DoublePrecision"
TEXT = "Text"
BLOB = "Blob"
DATE = "Date"
TIMESTAMP = "Timestamp"
TIMESTAMPTZ = "TimestampWithZone"
DECIMAL = "Decimal"
UUID = "Uuid"
JSON = "Json"


@dataclass(frozen=True)
class LogicalType:
    variant: str
    blood: str
    params: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    @property
    def tag(self) -> str:
        return _BASE[self.blood][1]

    @property
    def push(self) -> str:
        return _BASE[self.blood][2]

    @property
    def read(self) -> str:
        return _BASE[self.blood][3]

    @property
    def expr(self) -> str:
        """Blood expression constructing this `LogicalType` value."""
        if not self.params:
            return f"LogicalType.{self.variant}"
        inner = ", ".join(f"{k}: {v}" for k, v in self.params)
        return f"LogicalType.{self.variant} {{ {inner} }}"

    def equals_name(self, other: "LogicalType") -> bool:
        return self.variant == other.variant and self.params == other.params


def _plain(variant: str, blood: str, *names: str) -> None:
    lt = LogicalType(variant, blood)
    for name in names:
        TYPE_NAMES[name] = lt


TYPE_NAMES: dict[str, LogicalType] = {}

_plain(SMALLINT, "i64", "smallint", "int2", "smallserial", "tinyint")
_plain(INTEGER, "i64", "integer", "int", "int4", "serial", "mediumint", "midint")
_plain(BIGINT, "i64", "bigint", "int8", "bigserial", "oid", "rowidentifier")
_plain(BOOLEAN, "bool", "boolean", "bool")
_plain(REAL, "f64", "real", "float4", "single")
_plain(DOUBLE, "f64", "double precision", "float8", "float", "double")
_plain(TEXT, "str", "text", "varchar", "character varying", "character", "char", "bpchar",
       "citext", "name", "clob", "nchar", "nvarchar", "native character",
       "varying character", "string", "enum", "domain.text")
_plain(BLOB, "Vec<u8>", "bytea", "blob", "binary", "varbinary", "binary_large_object",
       "varbinary_large_object", "image")
_plain(DATE, "str", "date")
_plain(TIMESTAMP, "str", "timestamp", "timestamp without time zone", "datetime", "smalldatetime")
_plain(TIMESTAMPTZ, "str", "timestamptz", "timestamp with time zone", "datetime with time zone",
       "timestampz")
_plain(UUID, "str", "uuid", "guid", "uniqueidentifier")
_plain(JSON, "str", "json", "jsonb", "jsonpath")
# Textual until scope 8 owns an exact decimal, but the size still has to survive into metadata.
_plain(DECIMAL, "str", "numeric", "decimal", "dec")

_SIZE_RE = re.compile(r"^(?P<base>.*?)\s*(?:\(\s*(?P<a>\d+)\s*(?:,\s*(?P<b>\d+)\s*)?\))?\s*$")
_ARRAY_RE = re.compile(r"^(?P<base>.+?)(?:\s*\[\s*\d*\s*\])+$")

# Names that are numeric-constrained, so a size modifier must survive into metadata.
_NUMERIC_VARIANTS = {DECIMAL}

# Types kept as text but worth naming so a diagnostic can point at the owning scope.
_OTHER_HINTS = {
    "interval": "intervals have no Blood type yet; scope 8 (codecs) will own them",
    "time": "times of day have no Blood type yet; scope 8 (codecs) will own them",
    "timetz": "times of day with a zone have no Blood type yet; scope 8 will own them",
    "inet": "network addresses map to text; add a codec to narrow them",
    "cidr": "network ranges map to text; add a codec to narrow them",
    "macaddr": "MAC addresses map to text; add a codec to narrow them",
    "xml": "XML maps to text until an XML codec exists",
    "bit": "bit strings map to text; a bitmap codec belongs to scope 8",
    "varbit": "bit strings map to text; a bitmap codec belongs to scope 8",
    "hstore": "hstore maps to text until a map codec exists",
    "tsvector": "text search vectors map to text",
    "tsquery": "text search queries map to text",
    "money": "money needs an exact decimal codec in scope 8",
    "array": "arrays need a list codec in scope 8 (codecs)",
    "null": "a column typed NULL carries no values",
    "serial": "handled as an integer",
}

UNKNOWN = "Other"


def resolve(raw: str, diags: DiagnosticList, *, where: str, source=None,
            offset: int | None = None, on_unknown: str = "error") -> LogicalType:
    """Turn a declared type name into a `LogicalType`, reporting anything it cannot honour.

    `where` names the thing being typed (`column users.bio`, `parameter id`) so the diagnostic reads
    as a sentence about the user's own input.
    """
    if not isinstance(raw, str) or not raw.strip():
        diags.error("missing_type", f"{where} declares no type", source=source, offset=offset,
                    hint='give it a "type" such as "int8", "text" or "timestamptz"')
        return _other(raw or "")

    text = raw.strip().lower()
    array = _ARRAY_RE.match(text)
    if array:
        diags.error("unsupported_type", f"{where} declares array type {raw!r}",
                    source=source, offset=offset,
                    hint=_OTHER_HINTS["array"] + f"; declare one column per element or keep it "
                                                 f"as text with --on-unknown text")
        return _other(raw)

    base, size_a, size_b = _split_size(text)
    known = TYPE_NAMES.get(base) or TYPE_NAMES.get(_collapse(base))
    if known is not None:
        if known.variant in _NUMERIC_VARIANTS:
            return _decimal(size_a, size_b)
        if size_a is not None and base not in ("character", "char", "varchar", "bpchar",
                                               "character varying", "nchar", "nvarchar"):
            diags.warning("ignored_modifier",
                          f"{where} declares type {raw!r}; the size modifier has no effect on "
                          f"{known.variant}",
                          source=source, offset=offset,
                          hint="the emitted Blood type is the same with or without it")
        return known

    if on_unknown == "text":
        diags.warning("mapped_unknown_type",
                      f"{where} declares unknown type {raw!r}; mapped to text by --on-unknown text",
                      source=source, offset=offset,
                      hint=_OTHER_HINTS.get(base, "add it to tool/sqltypes.py once a codec exists"))
        return _other(raw)

    diags.error("unsupported_type", f"{where} declares unsupported type {raw!r}",
                source=source, offset=offset,
                hint=_OTHER_HINTS.get(base, "supported: smallint, integer, bigint, boolean, real, "
                                           "double precision, text, varchar, bytea, date, timestamp, "
                                           "timestamptz, numeric, uuid, json"))
    return _other(raw)


def _split_size(text: str) -> tuple[str, str | None, str | None]:
    m = _SIZE_RE.match(text)
    if not m:
        return text, None, None
    base = (m.group("base") or "").strip().rstrip()
    return base, m.group("a"), m.group("b")


def _collapse(base: str) -> str:
    return re.sub(r"\s+", " ", base).strip()


def _decimal(a: str | None, b: str | None) -> LogicalType:
    precision = a or "0"
    scale = b or "0"
    return LogicalType(DECIMAL, "str", (("precision", precision), ("scale", scale)))


def _other(raw: str) -> LogicalType:
    inner = raw.replace("\\", "\\\\").replace('"', '\\"')
    return LogicalType(UNKNOWN, "str", (("name", f'"{inner}"'),))


def value_expr(logical: LogicalType, inner: str) -> str:
    """Blood expression wrapping an owned value in the matching `Value` variant."""
    if logical.blood == "Vec<u8>":
        return f"Value.Bytes {{ v: {inner} }}"
    if logical.blood == "str":
        return f"Value.Text {{ v: {inner} }}"
    tag = logical.tag
    return f"Value.{tag} {{ v: {inner} }}"


def blood_type(logical: LogicalType, nullable: bool) -> str:
    return f"Option<{logical.blood}>" if nullable else logical.blood


def is_copy(logical: LogicalType) -> bool:
    """Whether a field of this shape copies as words.

    A nullable scalar is still a scalar, so `Option` of one qualifies too.
    """
    return logical.blood in _COPY_BLOOD


def read_method(logical: LogicalType, nullable: bool) -> str:
    return ("opt_" if nullable else "") + logical.read


def push_method(logical: LogicalType, nullable: bool) -> str:
    return ("push_opt_" if nullable else "push_") + logical.tag.lower()


def accepts(logical: LogicalType, declared: LogicalType) -> bool:
    """Whether a declared projection type agrees with a derived one.

    Integer widths are interchangeable: a query that projects an `int4` column but declares `int8`
    still decodes into `i64`, and rejecting that would be noise. Decimal scale is compared, because
    there a difference is a real loss of precision.
    """
    if logical.equals_name(declared):
        return True
    ints = {SMALLINT, INTEGER, BIGINT}
    if logical.variant in ints and declared.variant in ints:
        return True
    floats = {REAL, DOUBLE}
    if logical.variant in floats and declared.variant in floats:
        return True
    return False
