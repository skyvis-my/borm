"""SQL text scanning: statement splitting and placeholder rewriting.

The engine has to turn one ``.sql`` file into individual statements without a
parser, so it uses a lexical scan that knows about the constructs that hide a
semicolon: single-quoted strings, double-quoted identifiers, dollar-quoted
bodies, line comments and nestable block comments.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import SourceError

__all__ = ["Statement", "split_statements", "code_mask", "rewrite_named_placeholders"]

_DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")


@dataclass(frozen=True)
class Statement:
    """One executable statement, plus the file line its first character is on."""

    text: str
    line: int

    @property
    def code(self) -> str:
        """This statement without the whitespace and comments in front of it.

        Directives live in comment lines above the SQL they describe, so pattern matching on
        a statement has to start at the first token the database will parse.
        """
        return self.text[_code_offset(self.text):]


def code_mask(sql: str, *, origin: str = "<sql>") -> bytearray:
    """Return a per-character mask that is 1 where a ``;`` really splits.

    Positions inside a string literal, quoted identifier, dollar-quoted body or
    comment are masked 0. A construct that is never closed raises
    :class:`SourceError`, because that always means the file is broken.
    """
    mask = bytearray(len(sql))
    i = 0
    n = len(sql)
    line = 1
    block_depth = 0
    while i < n:
        ch = sql[i]
        if ch == "\n":
            line += 1
            if block_depth == 0:
                mask[i] = 1
            i += 1
            continue
        if block_depth:
            if sql.startswith("*/", i):
                block_depth -= 1
                i += 2
            elif sql.startswith("/*", i):
                block_depth += 1
                i += 2
            else:
                i += 1
            continue
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and sql.startswith("/*", i):
            block_depth = 1
            i += 2
            continue
        if ch in ("'", '"'):
            i = _skip_quoted(sql, i, line, origin)
            continue
        if ch == "$":
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                i = _skip_dollar(sql, m.group(0), i, line, origin)
                continue
        mask[i] = 1
        i += 1
    if block_depth:
        raise SourceError(f"{origin}: unterminated block comment near line {line}")
    return mask


def _skip_quoted(sql: str, start: int, line_at_start: int, origin: str) -> int:
    """Skip a ``'`` or ``"`` delimited run, honouring doubled delimiters."""
    quote = sql[start]
    # PostgreSQL E'...' treats backslash as an escape character; plain strings
    # (and all SQLite strings) do not.
    backslash_escapes = quote == "'" and start > 0 and sql[start - 1] in "eE"
    i = start + 1
    n = len(sql)
    while i < n:
        ch = sql[i]
        if backslash_escapes and ch == "\\":
            i += 2
            continue
        if ch == quote:
            if i + 1 < n and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    raise SourceError(
        f"{origin}: unterminated {quote} quoted string opened near line {line_at_start}"
    )


def _skip_dollar(sql: str, tag: str, start: int, line_at_start: int, origin: str) -> int:
    end = sql.find(tag, start + len(tag))
    if end < 0:
        raise SourceError(
            f"{origin}: unterminated dollar quote {tag} opened near line {line_at_start}"
        )
    return end + len(tag)


def split_statements(sql: str, *, origin: str = "<sql>") -> list[Statement]:
    """Split SQL into statements, dropping whitespace-only and comment-only chunks."""
    mask = code_mask(sql, origin=origin)
    out: list[Statement] = []
    n = len(sql)
    start = 0
    start_line = 0
    line = 1
    i = 0

    def flush(stop: int) -> None:
        chunk = sql[start:stop]
        if not _executable(chunk):
            return
        offset = _code_offset(chunk)
        out.append(Statement(chunk.strip(), sql.count("\n", 0, start + offset) + 1))

    while i < n:
        ch = sql[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if not ch.isspace() and start_line == 0:
            start_line = line
        if ch == ";" and mask[i]:
            flush(i)
            i += 1
            start = i
            start_line = 0
            continue
        i += 1
    flush(n)
    return out


def _code_offset(text: str) -> int:
    """Offset of the first character the database will actually parse.

    Statements are reported by their executable token, not the comment lines above
    them, so an error message points at the SQL that failed.
    """
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        return i
    return 0


def _executable(text: str) -> bool:
    """True when a chunk holds something other than whitespace and comments."""
    stripped = text.strip()
    while stripped:
        if stripped.startswith("--"):
            stripped = stripped.split("\n", 1)[1].strip() if "\n" in stripped else ""
            continue
        if stripped.startswith("/*"):
            end = stripped.find("*/")
            if end < 0:
                return False
            stripped = stripped[end + 2 :].strip()
            continue
        return True
    return False


def rewrite_named_placeholders(sql: str, names: set[str], *, origin: str = "<sql>") -> str:
    """Turn ``:name`` into ``%(name)s`` so psycopg can bind the same file text."""
    if not names:
        return sql
    mask = code_mask(sql, origin=origin)
    pattern = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
    pieces: list[str] = []
    last = 0
    hit = False
    for m in pattern.finditer(sql):
        if not mask[m.start()] or m.group(1) not in names:
            continue
        if m.start() > 0 and sql[m.start() - 1] == ":":
            continue  # PostgreSQL cast operator: x::text
        if m.start() + len(m.group(0)) < len(sql) and sql[m.end()] == ":":
            continue
        pieces.append(sql[last : m.start()])
        pieces.append("%(" + m.group(1) + ")s")
        last = m.end()
        hit = True
    if not hit:
        return sql
    pieces.append(sql[last:])
    return "".join(pieces)
