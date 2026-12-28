"""SQL text handling: statement splitting, checksums, migration files, risk scan.

Splitting honours Drizzle's `--> statement-breakpoint` marker when present and
otherwise scans for semicolons outside string literals, comments and PostgreSQL
dollar-quoted bodies. The CLI never rewrites statement text.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

BREAKPOINT = "--> statement-breakpoint"
SQL_SUFFIX = ".sql"
JOURNAL_NAME = "_journal.json"
CHECKSUM_NAME = "checksums.json"

_KIND_RULES = (
    (r"^create\s+table\b", "create-table"),
    (r"^create\s+(?:unique\s+)?index\b", "create-index"),
    (r"^create\s+view\b", "create-view"),
    (r"^drop\s+table\b", "drop-table"),
    (r"^drop\s+index\b", "drop-index"),
    (r"^drop\s+view\b", "drop-view"),
    (r"^alter\s+table\b[\s\S]*\badd\s+column\b", "add-column"),
    (r"^alter\s+table\b[\s\S]*\bdrop\s+column\b", "drop-column"),
    (r"^alter\s+table\b[\s\S]*\balter\s+column\b", "alter-column"),
    (r"^alter\s+table\b[\s\S]*\brename\b", "rename"),
    (r"^alter\s+table\b", "alter-table"),
    (r"^insert\b", "insert"),
    (r"^update\b", "update"),
    (r"^delete\b", "delete"),
    (r"^truncate\b", "truncate"),
    (r"^with\b", "query-with"),
    (r"^select\b", "query"),
)

# (pattern, kind, severity, detail) - local advisory only, `diff` stays authoritative.
_RISK_RULES = (
    (r"\bdrop\s+table\b", "drop-table", "destructive", "removes the table and every row in it"),
    (r"\bdrop\s+column\b", "drop-column", "destructive", "removes column data permanently"),
    (r"\btruncate\b", "truncate", "destructive", "deletes all rows"),
    (r"\bdelete\s+from\b(?![\s\S]*\bwhere\b)", "delete-all", "destructive", "DELETE without WHERE removes every row"),
    (r"\bdrop\s+database\b|\bdrop\s+schema\b", "drop-scope", "destructive", "removes a whole schema or database"),
    (r"\bdrop\s+constraint\b", "drop-constraint", "destructive", "removes an enforced invariant"),
    (r"\brename\s+(?:to|column|table|constraint)\b", "rename", "breaking", "renames an object; references to the old name break"),
    (r"\bdrop\s+index\b", "drop-index", "breaking", "removes an index; queries may regress"),
    (r"\balter\s+column\b[\s\S]*\b(?:type|set\s+data\s+type)\b", "change-type", "attention", "type conversion can rewrite the table or fail to cast existing rows"),
    (r"\badd\s+column\b(?![\s\S]*\bdefault\b)[\s\S]*\bnot\s+null\b", "add-required-column", "attention", "NOT NULL without a default fails on a non-empty table"),
    (r"\bset\s+not\s+null\b", "set-not-null", "attention", "fails if existing rows contain NULL"),
    (r"\bdrop\s+not\s+null\b", "drop-not-null", "attention", "relaxes a constraint; application assumptions may be wrong"),
    (r"\bcreate\s+unique\b", "create-unique", "attention", "fails if duplicate values already exist"),
    (r"\bupdate\b[\s\S]*\bset\b(?![\s\S]*\bwhere\b)", "update-all", "attention", "UPDATE without WHERE rewrites every row"),
    (r"\b_tmp\b|\b_new\b|\brebuild\b", "rebuild", "attention", "SQLite rebuild sequence: re-check foreign keys, triggers and views afterwards"),
)

_COMPILED_KINDS = [(re.compile(pattern, re.IGNORECASE), kind) for pattern, kind in _KIND_RULES]
_COMPILED_RISKS = [
    (re.compile(pattern, re.IGNORECASE), kind, severity, detail) for pattern, kind, severity, detail in _RISK_RULES
]


def checksum(text) -> str:
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    return hashlib.sha256(data).hexdigest()


def _dollar_tag(text: str, start: int) -> int:
    """Length of a dollar-quote opener at `start`, or 0 when not an opener."""
    index = start + 1
    while index < len(text) and (text[index].isalnum() or text[index] == "_"):
        index += 1
    if index < len(text) and text[index] == "$":
        return index + 1 - start
    return 0


def _copy_quoted(text: str, index: int, out: list):
    """Copy a quoted literal starting at `index`; returns the new index."""
    quote = text[index]
    out.append(quote)
    index += 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\" and index + 1 < length:
            out.append(text[index:index + 2])
            index += 2
            continue
        if char == quote:
            if index + 1 < length and text[index + 1] == quote:
                out.append(text[index:index + 2])
                index += 2
                continue
            out.append(quote)
            return index + 1
        out.append(char)
        index += 1
    return index


def iter_raw_statements(sql: str):
    """Split on semicolons outside quotes and comments, preserving comments."""
    buffer = []
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        nxt = sql[index + 1] if index + 1 < length else ""
        if char == "-" and nxt == "-":
            end = sql.find("\n", index)
            end = length if end == -1 else end
            buffer.append(sql[index:end])
            index = end
            continue
        if char == "/" and nxt == "*":
            end = sql.find("*/", index + 2)
            end = length if end == -1 else end + 2
            buffer.append(sql[index:end])
            index = end
            continue
        if char in ("'", '"', "`"):
            index = _copy_quoted(sql, index, buffer)
            continue
        if char == "$":
            size = _dollar_tag(sql, index)
            if size:
                tag = sql[index:index + size]
                end = sql.find(tag, index + size)
                if end != -1:
                    buffer.append(sql[index:end + size])
                    index = end + size
                    continue
        if char == ";":
            yield "".join(buffer)
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    yield "".join(buffer)


def _strip_chunk(text: str) -> str:
    out = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        nxt = text[index + 1] if index + 1 < length else ""
        if char == "-" and nxt == "-":
            end = text.find("\n", index)
            index = length if end == -1 else end
            continue
        if char == "/" and nxt == "*":
            end = text.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        if char in ("'", '"', "`"):
            index = _copy_quoted(text, index, out)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def split_statements(sql, dialect: str = "sqlite") -> list:
    """Statements in execution order, comments removed, no trailing semicolons."""
    if sql is None:
        return []
    if not isinstance(sql, str):
        raise TypeError("split_statements expects str, got %s" % type(sql).__name__)
    chunks = sql.split(BREAKPOINT) if BREAKPOINT in sql else [sql]
    parts = []
    for chunk in chunks:
        parts.extend(iter_raw_statements(chunk))
    statements = []
    for part in parts:
        code = _strip_chunk(part).strip().rstrip(";").strip()
        if code:
            statements.append(code)
    return statements


def one_line(sql: str, width: int = 96) -> str:
    flat = re.sub(r"\s+", " ", sql or "").strip()
    return flat if len(flat) <= width else flat[: width - 1] + "…"


def statement_kind(sql: str) -> str:
    normalized = re.sub(r"\s+", " ", sql or "").strip().lower()
    for pattern, kind in _COMPILED_KINDS:
        if pattern.search(normalized):
            return kind
    return "other"


def risks(sql: str) -> list:
    hits = []
    for pattern, kind, severity, detail in _COMPILED_RISKS:
        if pattern.search(sql or ""):
            hits.append({"kind": kind, "severity": severity, "detail": detail})
    return hits


def annotate_risk(statements) -> list:
    annotated = []
    for statement in statements:
        text = statement if isinstance(statement, str) else str(statement.get("sql", ""))
        annotated.append({"sql": text, "kind": statement_kind(text), "risks": risks(text)})
    return annotated


def flatten_steps(steps) -> list:
    """Plan steps or plain strings into one ordered statement list."""
    statements = []
    for step in steps or []:
        if isinstance(step, str):
            statements.extend(split_statements(step))
        else:
            statements.extend(split_statements(step.get("sql", "")))
    return statements


def render_sql(steps, breakpoints: bool = True, header=None) -> str:
    """Render plan steps into migration file text (one statement per chunk)."""
    statements = flatten_steps(steps)
    if not statements:
        return "\n".join("-- %s" % line for line in (header or [])) + ("\n" if header else "")
    chunks = [statement if statement.endswith(";") else statement + ";" for statement in statements]
    separator = "\n\n%s\n\n" % BREAKPOINT if breakpoints else "\n\n"
    body = separator.join(chunks)
    prefix = "".join("-- %s\n" % line for line in (header or []))
    return (prefix + "\n" + body if header else body) + "\n"


def write_sql(path, steps, breakpoints: bool = True, header=None) -> str:
    text = render_sql(steps, breakpoints=breakpoints, header=header)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return text


def read_sql_files(directory, pattern: str = "*" + SQL_SUFFIX) -> list:
    """Migration `.sql` files in name order, with checksums and statements."""
    base = Path(directory)
    if not base.is_dir():
        return []
    files = sorted((f for f in base.glob(pattern) if f.is_file()), key=lambda f: f.name)
    migrations = []
    for index, path in enumerate(files):
        text = path.read_text(encoding="utf-8")
        migrations.append(
            {
                "index": index,
                "name": path.name,
                "stem": path.stem,
                "tag": path.stem,
                "path": str(path),
                "sql": text,
                "checksum": checksum(text),
                "statements": split_statements(text),
                "bytes": len(text.encode("utf-8")),
            }
        )
    return migrations


def next_tag(existing, width: int = 4) -> str:
    highest = -1
    for item in existing:
        name = item.get("stem") if isinstance(item, dict) else str(item)
        match = re.match(r"^(\d+)", name or "")
        if match:
            highest = max(highest, int(match.group(1)))
    return str(highest + 1).zfill(width)


def slugify(value: str, fallback: str = "migration") -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (value or "").strip()).strip("_").lower()
    return slug or fallback


def journal_path(migrations_dir) -> Path:
    return Path(migrations_dir) / "meta" / JOURNAL_NAME


def checksum_path(migrations_dir) -> Path:
    return Path(migrations_dir) / "meta" / CHECKSUM_NAME


def read_json(path, default=None):
    p = Path(path)
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def write_json(path, payload) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return p


def quote_ident(name: str, dialect: str = "sqlite") -> str:
    return '"%s"' % str(name).replace('"', '""')


def is_read_only_sql(sql: str) -> bool:
    """True when every statement is a plain read."""
    statements = split_statements(sql)
    if not statements:
        return False
    allowed = re.compile(r"^(select|with|explain|pragma|show)\b", re.IGNORECASE)
    return all(allowed.search(statement) for statement in statements)
