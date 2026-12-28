"""Placeholder-aware SQL scanning without a full grammar.

The tool never needs to execute or fully parse SQL. It needs four things, and each one is decided
by knowing exactly which bytes are code and which are data:

1. where the parameter markers are, so a `$2` written inside a string literal is not a parameter;
2. where the top-level commas and parentheses are, so a projection list can be split;
3. which words are keywords, so `from` inside `'from'` does not end a projection list;
4. which identifiers qualify a column reference, so a typo can be reported.

`mask` solves all four at once: it returns a string of the *same length* as the input in which the
interior of every string literal, quoted identifier and comment is `\\x00`, and newlines are kept.
Structure is searched in the mask; text is sliced from the original.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MASK = "\x00"

_IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
_QUOTED = r'"(?:[^"]|"")*"'
_IDENT_PART = rf"(?:{_IDENT}|{_QUOTED})"


@dataclass(frozen=True)
class Region:
    start: int
    end: int
    kind: str  # string | ident | comment | dstring


@dataclass(frozen=True)
class Marker:
    start: int
    end: int
    style: str  # dollar | qmark
    number: int | None  # None for a bare `?`, numbered in `number_slots`


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int
    depth: int


def find_regions(sql: str) -> list[Region]:
    """String literals, quoted identifiers, comments and dollar-quoted bodies, in order."""
    out: list[Region] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "'":
            end = _scan_delimited(sql, i, "'")
            out.append(Region(i, end, "string"))
            i = end
            continue
        if c == '"':
            end = _scan_delimited(sql, i, '"')
            out.append(Region(i, end, "ident"))
            i = end
            continue
        if c == "`":
            end = _scan_delimited(sql, i, "`")
            out.append(Region(i, end, "ident"))
            i = end
            continue
        if c == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(Region(i, end, "comment"))
            i = end
            continue
        if c == "/" and sql.startswith("/*", i):
            end = _scan_block_comment(sql, i + 2)
            out.append(Region(i, end, "comment"))
            i = end
            continue
        if c == "$":
            tag = _dollar_tag(sql, i + 1)
            if tag is not None:
                body = i + 1 + len(tag) + 1
                close = sql.find("$" + tag + "$", body)
                end = n if close == -1 else close + len(tag) + 2
                out.append(Region(i, end, "dstring"))
                i = end
                continue
        i += 1
    return out


def _after_ident(sql: str, at: int) -> bool:
    """Whether a `$` at `at` continues an identifier, which is legal in PostgreSQL names."""
    return at > 0 and (sql[at - 1].isalnum() or sql[at - 1] in "_$")


def _scan_delimited(sql: str, start: int, quote: str) -> int:
    """Offset past a run of `quote`-delimited text; a doubled quote is an escaped quote."""
    i = start + 1
    n = len(sql)
    while i < n:
        if sql[i] == quote:
            if i + 1 < n and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _scan_block_comment(sql: str, i: int) -> int:
    n = len(sql)
    depth = 1
    while i < n and depth:
        if sql.startswith("/*", i):
            depth += 1
            i += 2
        elif sql.startswith("*/", i):
            depth -= 1
            i += 2
        else:
            i += 1
    return n if depth else i


def _dollar_tag(sql: str, i: int) -> str | None:
    """Tag of a dollar quote opening at `i`, or None. `$$` has an empty tag."""
    n = len(sql)
    if i >= n:
        return None
    if sql[i] == "$":
        return ""
    if not (sql[i].isalpha() or sql[i] == "_"):
        return None
    j = i
    while j < n and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    return sql[i:j] if j < n and sql[j] == "$" else None


def mask(sql: str, regions: list[Region] | None = None) -> str:
    """Same-length view of `sql` with the interior of data regions blanked out."""
    regions = find_regions(sql) if regions is None else regions
    if not regions:
        return sql
    chars = list(sql)
    for reg in regions:
        for k in range(reg.start, reg.end):
            if chars[k] != "\n":
                chars[k] = MASK
    return "".join(chars)


def find_markers(sql: str, regions: list[Region] | None = None) -> list[Marker]:
    """Every `$n` and `?`/`?n` outside data regions, in order of appearance.

    Deliberately dialect-agnostic: the tool has to see both styles in one statement to report
    `mixed_placeholder_style`, and it bakes either form from either input. The runtime counterpart
    `bloodflow_codegen.scan_placeholders` is dialect-*filtered*, because PostgreSQL reads `?` as an
    operator and so a baked `$n` statement must not report one. The two agree on any single-style
    statement, which is all the tool ever emits; `tool/tests/test_scanners.py` pins that.
    """
    regions = find_regions(sql) if regions is None else regions
    covered = [False] * len(sql)
    for reg in regions:
        for k in range(reg.start, reg.end):
            covered[k] = True

    out: list[Marker] = []
    i, n = 0, len(sql)
    while i < n:
        if covered[i]:
            i += 1
            continue
        c = sql[i]
        if c == "$" and not _after_ident(sql, i):
            m = re.match(r"\$\d+", sql[i:])
            if m:
                out.append(Marker(i, i + m.end(), "dollar", int(sql[i + 1:i + m.end()])))
                i += m.end()
                continue
        elif c == "?":
            m = re.match(r"\?\d+", sql[i:])
            if m:
                out.append(Marker(i, i + m.end(), "qmark", int(sql[i + 1:i + m.end()])))
                i += m.end()
                continue
            out.append(Marker(i, i + 1, "qmark", None))
            i += 1
            continue
        i += 1
    return out


def number_slots(markers: list[Marker]) -> list[int]:
    """1-based slot per marker, in order. A bare `?` takes one more than the largest slot so far,
    which is SQLite's own rule and matches `bloodflow_codegen.scan_placeholders`."""
    highest = 0
    out: list[int] = []
    for m in markers:
        if m.number is None:
            value = highest + 1
        else:
            value = m.number
        highest = max(highest, value)
        out.append(value)
    return out


def rewrite_markers(sql: str, markers: list[Marker], slots: list[int], dialect: str) -> str:
    """Bake `sql` for `dialect` (`pg` -> `$n`, `sqlite` -> `?n`), leaving all other bytes alone."""
    lead = "$" if dialect == "pg" else "?"
    parts: list[str] = []
    at = 0
    for marker, slot in zip(markers, slots):
        parts.append(sql[at:marker.start])
        parts.append(f"{lead}{slot}")
        at = marker.end
    parts.append(sql[at:])
    return "".join(parts)


def depths(masked: str) -> list[int]:
    """Parenthesis depth at each offset, ignoring data regions (already blanked in the mask)."""
    out = []
    depth = 0
    for c in masked:
        if c == "(":
            depth += 1
            out.append(depth)
        elif c == ")":
            out.append(depth)
            depth = max(0, depth - 1)
        else:
            out.append(depth)
    return out


def words(masked: str, original: str, *, at_depth: int | None = None) -> list[Token]:
    """Identifier and keyword tokens, with the depth they sit at.

    Text comes from the original so an unquoted identifier keeps its case; quoted ones never appear
    here, because the mask blanks them.
    """
    out: list[Token] = []
    n = len(masked)
    d = None
    if at_depth is not None:
        d = depths(masked)
    i = 0
    while i < n:
        c = masked[i]
        if c.isalpha() or c == "_":
            j = i
            while j < n and (masked[j].isalnum() or masked[j] in "_$"):
                j += 1
            if d is None or d[i] == at_depth:
                out.append(Token(original[i:j], i, j, d[i] if d is not None else 0))
            i = j
            continue
        i += 1
    return out


def top_level_split(masked: str, start: int, end: int, sep: str = ",") -> list[tuple[int, int]]:
    """Split [start, end) on `sep` occurring at the same depth as `start`."""
    d = depths(masked)
    base = d[start] if start < len(d) else 0
    spans: list[tuple[int, int]] = []
    at = start
    i = start
    while i < end:
        if masked[i] == sep and d[i] == base:
            spans.append((at, i))
            at = i + 1
        elif masked[i] == "'" or masked[i] == '"':
            i += 1
        i += 1
    spans.append((at, end))
    return [(a, b) for a, b in spans if b > a]


def find_word(masked_tokens: list[Token], name: str, *, depth: int = 0,
              after: int = 0) -> Token | None:
    for tok in masked_tokens:
        if tok.start >= after and tok.depth == depth and tok.text.lower() == name:
            return tok
    return None


def parse_column_ref(text: str) -> tuple[str | None, str] | None:
    """`a.b`, `b`, `"a"."b"` -> (qualifier, name); None when the text is not a plain column ref."""
    if not text:
        return None
    if not re.fullmatch(rf"{_IDENT_PART}(?:\.{_IDENT_PART})*", text):
        return None
    parts = _split_dotted(text)
    if len(parts) == 1:
        return (None, _unquote(parts[0]))
    if len(parts) == 2:
        return (_unquote(parts[0]), _unquote(parts[1]))
    return (_unquote(parts[-2]), _unquote(parts[-1]))


def _split_dotted(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            j = _scan_delimited(text, i, '"')
            buf.append(text[i:j])
            i = j
            continue
        if text[i] == ".":
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(text[i])
        i += 1
    parts.append("".join(buf))
    return parts


def _unquote(name: str) -> str:
    if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
        return name[1:-1].replace('""', '"')
    return name


def is_quoted(name: str) -> bool:
    return len(name) >= 2 and name.startswith('"') and name.endswith('"')


def strip_alias_keyword(text: str) -> str:
    """Drop a trailing `AS` word from a slice like `expr AS name` handled by callers."""
    return text.strip()


def bare_ident(text: str) -> str | None:
    """A single unquoted or quoted identifier, else None."""
    if re.fullmatch(rf"{_IDENT_PART}", text):
        return _unquote(text)
    return None


@dataclass(frozen=True)
class CodeToken:
    """One code token, with its original text, so quoted identifiers survive."""

    text: str
    start: int
    end: int
    kind: str  # word | quoted | string | marker | punct
    depth: int

    @property
    def word(self) -> str:
        return self.text.lower() if self.kind == "word" else ""


_PUNCT = set("(),.;*=-+/<>=!~|&%^{}[]:?")


def tokenize(sql: str, regions: list[Region] | None = None) -> list[CodeToken]:
    """Split SQL into code tokens, skipping the interior of data regions.

    Keywords keep their source case in `text`; compare `word` for a case-insensitive match. A
    bracketed subquery or list is emitted as `punct` tokens at increasing depth, so a caller can
    tell a top-level comma from one inside `coalesce(a, b)`.
    """
    regions = find_regions(sql) if regions is None else regions
    by_start = {r.start: r for r in regions}
    out: list[CodeToken] = []
    depth = 0
    i, n = 0, len(sql)
    while i < n:
        reg = by_start.get(i)
        if reg is not None:
            kind = "quoted" if reg.kind == "ident" else "string"
            out.append(CodeToken(sql[i:reg.end], i, reg.end, kind, depth))
            i = reg.end
            continue
        c = sql[i]
        if c.isspace():
            i += 1
            continue
        if c == "(":
            depth += 1
            out.append(CodeToken(c, i, i + 1, "punct", depth - 1))
            i += 1
            continue
        if c == ")":
            out.append(CodeToken(c, i, i + 1, "punct", max(0, depth - 1)))
            depth = max(0, depth - 1)
            i += 1
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            out.append(CodeToken(sql[i:j], i, j, "word", depth))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and (sql[j].isalnum() or sql[j] == "."):
                j += 1
            out.append(CodeToken(sql[i:j], i, j, "word", depth))
            i = j
            continue
        if c in "$?":
            m = re.match(r"[$?]\d+", sql[i:])
            if m:
                out.append(CodeToken(sql[i:i + m.end()], i, i + m.end(), "marker", depth))
                i += m.end()
                continue
            if c == "?":
                out.append(CodeToken(c, i, i + 1, "marker", depth))
                i += 1
                continue
        if c == "`":
            end = _scan_delimited(sql, i, "`")
            out.append(CodeToken(sql[i:end], i, end, "quoted", depth))
            i = end
            continue
        out.append(CodeToken(c, i, i + 1, "punct", depth))
        i += 1
    return out


def untokenize(tokens: list[CodeToken], sql: str) -> str:
    """Original text covered by `tokens`, preserving the source exactly."""
    if not tokens:
        return ""
    return sql[tokens[0].start:tokens[-1].end]


def column_path(tokens: list[CodeToken]) -> tuple[str | None, str] | None:
    """`(alias, column)` for a token run shaped `a.b`, `schema.a.b` or `b`; else None."""
    parts: list[str] = []
    for tok in tokens:
        if tok.kind in ("word", "quoted"):
            parts.append(_unquote(tok.text))
        elif tok.kind == "punct" and tok.text == ".":
            continue
        else:
            return None
    if not parts or len(parts) > 3:
        return None
    return (parts[-2] if len(parts) >= 2 else None, parts[-1])
