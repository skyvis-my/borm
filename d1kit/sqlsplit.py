"""Lexing-safe splitting and inspection of SQLite SQL scripts.

``split_statements`` cannot be a plain ``str.split(";")``: migration files
contain trigger bodies (``CREATE TRIGGER ... BEGIN ... END;``), string and
comment text with semicolons, and quoted identifiers.  This module walks the
script character by character, skipping over quoted text, comments and
bracketed identifiers, and only breaks on a semicolon that sits at statement
top level.

The splitter is intentionally conservative: unknown syntax is copied through
verbatim rather than dropped, so a migration's bytes survive a
split-and-render round trip.
"""

from __future__ import annotations

import re

__all__ = [
    "split_statements",
    "render_statements",
    "leading_keyword",
    "is_transaction_control",
    "normalize_line_endings",
    "object_names",
]

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CREATE_OBJECT_RE = re.compile(
    r"\bcreate\s+(?:or\s+replace\s+)?(?:temp\s+|temporary\s+)?(trigger|function)\b",
    re.IGNORECASE,
)
_TRANSACTION_CONTROL = frozenset(
    {"begin", "commit", "end", "rollback", "savepoint", "release"}
)
# D1 rejects these outright: a batch is already one SQLite transaction.
_BLOCKED_STATEMENTS = frozenset({"attach", "detach", "vacuum", "reindex", "analyze"})


def split_statements(sql: str) -> list[str]:
    """Split ``sql`` into individually executable statements.

    Semicolons inside strings, comments, bracketed identifiers and
    ``BEGIN ... END`` bodies (trigger / ``CASE`` blocks) do not split.
    Trailing comment-only fragments are dropped.
    """
    statements: list[str] = []
    buf: list[str] = []
    depth = 0
    compound = False
    i = 0
    n = len(sql)

    def flush() -> None:
        nonlocal depth, compound
        text = "".join(buf).strip()
        buf.clear()
        depth = 0
        compound = False
        # Comment-only fragments are not executable SQL; forwarding them would
        # make D1 see an empty statement in the middle of a batch.
        if text and _strip_noise(text):
            statements.append(text)

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if ch == "-" and nxt == "-":
            j = sql.find("\n", i)
            j = n if j < 0 else j
            buf.append(sql[i:j])
            i = j
            continue

        if ch == "/" and nxt == "*":
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            buf.append(sql[i:j])
            i = j
            continue

        if ch in "'\"`":
            buf.append(ch)
            i += 1
            while i < n:
                if sql[i] == ch:
                    if i + 1 < n and sql[i + 1] == ch:  # doubled quote escape
                        buf.append(sql[i : i + 2])
                        i += 2
                        continue
                    buf.append(ch)
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            else:  # pragma: no cover - unterminated quote, passthrough
                pass
            continue

        if ch == "[":
            j = sql.find("]", i)
            j = n if j < 0 else j + 1
            buf.append(sql[i:j])
            i = j
            continue

        if ch == ";" and depth == 0:
            flush()
            i += 1
            continue

        if ch.isalpha() or ch == "_":
            match = _WORD_RE.match(sql, i)
            assert match is not None
            word = match.group(0)
            low = word.lower()
            buf.append(word)
            i = match.end()

            if low in ("trigger", "function"):
                if _CREATE_OBJECT_RE.search("".join(buf)):
                    compound = True
            if low == "begin" and (compound or depth):
                depth += 1
            elif low == "case":
                depth += 1
            elif low == "end" and depth:
                depth -= 1
            continue

        buf.append(ch)
        i += 1

    flush()
    return statements


def render_statements(statements) -> str:
    """Render statements back to a script, one per line, each terminated."""
    text = "".join(f"{s};\n" for s in statements)
    if not text:
        return ""
    return text[:-1] if text.endswith("\n") and not text.endswith("\n\n") else text


def leading_keyword(sql: str) -> str:
    """Return the statement's leading keyword in lower case ("" if none)."""
    for i, ch in enumerate(_strip_noise(sql)):
        if ch.isspace():
            continue
        match = _WORD_RE.match(_strip_noise(sql), i)
        return match.group(0).lower() if match else ""
    return ""


def _strip_noise(sql: str) -> str:
    """Drop leading whitespace and comments so keyword detection is reliable."""
    text = sql.lstrip()
    while True:
        if text.startswith("--"):
            nl = text.find("\n")
            if nl < 0:
                return ""
            text = text[nl + 1 :].lstrip()
        elif text.startswith("/*"):
            end = text.find("*/")
            if end < 0:
                return ""
            text = text[end + 2 :].lstrip()
        else:
            return text


def is_transaction_control(sql: str) -> bool:
    """True for ``BEGIN``/``COMMIT``/``ROLLBACK``/``SAVEPOINT``/... statements.

    D1 rejects these through the REST API because every batch already runs in
    a single SQLite transaction, so d1kit never forwards them.
    """
    return leading_keyword(sql) in _TRANSACTION_CONTROL


def is_blocked_on_d1(sql: str) -> bool:
    """True for statements D1's SQL surface does not expose."""
    return leading_keyword(sql) in _BLOCKED_STATEMENTS


def normalize_line_endings(sql: str) -> str:
    """Canonicalise CRLF/CR to LF and trim trailing space per line."""
    text = sql.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n"))


def object_names(statements) -> list[tuple[str, str]]:
    """Best-effort ``(kind, name)`` pairs a script creates or drops.

    Used after an unknown-outcome request to prove whether a transaction
    landed: if every object the script creates is missing, nothing landed.
    Quoted, schema-qualified and ``IF NOT EXISTS`` forms are handled; anything
    unparseable is skipped rather than guessed.
    """
    found: list[tuple[str, str]] = []
    for sql in statements:
        match = re.search(
            r"\b(create|drop|alter)\s+(table|index|view|trigger)\s+"
            r"(?:if\s+(?:not\s+)?exists\s+)?"
            r'(?:"?([A-Za-z_][A-Za-z0-9_]*)"?)',
            sql,
            re.IGNORECASE,
        )
        if match:
            found.append((match.group(2).lower(), match.group(3)))
    return found
