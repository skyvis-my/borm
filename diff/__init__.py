"""Offline schema diffing for Bloodflow (PLAN.md scope 13).

Pure Python standard library, no database service and no third party packages. The entry
point is :func:`plan`::

    from diff import plan
    for change in plan(before, after, renames={"tables": {"user": "users"}}):
        print("!" if change["destructive"] else " ", change["sql"], "--", change["reason"])

``before`` and ``after`` are schema documents (the shape in :mod:`diff.schema`), a JSON
string or an already parsed :class:`diff.schema.Schema`.

``plan`` returns one dict per executable statement, in the order they must run:

``sql``
    a single statement, no trailing semicolon, ready for ``execute()``.
``destructive``
    ``True`` when the statement can lose stored data or remove an enforced guarantee
    that cannot be recovered afterwards (dropping a table or column, narrowing a type,
    dropping a primary key, unique index or foreign key, or an entire SQLite rebuild
    group that cannot carry a column forward). Ordering already implements
    expand/contract: additive work runs first, data movement next, destructive work last.
``reason``
    why the statement is needed and what it does to existing rows, including any rename
    the tool suspects but was not told about.

Also present: ``phase`` (``pre``/``expand``/``backfill``/``contract``/``post``), ``kind``
and ``table``.

Public API
    :func:`plan`, :func:`diff`, :func:`suggest_renames`, :func:`to_sql`,
    :func:`connect`, :func:`apply_plan`, :func:`parse_schema`, :func:`summary`
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .changes import EXPAND, PHASES, Change
from .compare import diff, plan
from .rename import RenameError, normalize_renames, suggest
from .schema import Schema, SchemaError, parse_schema
from .sqlite import apply_plan, connect

__all__ = [
    "plan",
    "diff",
    "suggest_renames",
    "to_sql",
    "summary",
    "connect",
    "apply_plan",
    "parse_schema",
    "SchemaError",
    "RenameError",
    "Change",
    "PHASES",
]


def _as_dicts(changes: Iterable[Any]) -> list[dict[str, Any]]:
    return [change.as_dict() if isinstance(change, Change) else dict(change) for change in changes]


def suggest_renames(before: Any, after: Any, renames: Any = None) -> list[dict[str, Any]]:
    """Ranked rename candidates for every drop/add pairing the plan does not apply.

    ``ambiguous`` means two candidates scored within the decision margin, so the tool
    refuses to guess; ``recommended`` means it is confident and unambiguous.
    """
    b = parse_schema(before)
    a = parse_schema(after)
    if b.dialect != a.dialect:
        raise ValueError(f"cannot diff a {b.dialect} schema against a {a.dialect} schema")
    resolved = normalize_renames(renames, b, a)
    return [suggestion.as_dict() for suggestion in suggest(b, a, resolved)]


def to_sql(changes: Sequence[Any], *, dialect: str | None = None, breakpoint: str = "--> statement-breakpoint") -> str:
    """Render a plan as a runnable script, one statement per line group."""
    del dialect  # statements carry their own dialect; the separator is the same for both
    blocks = []
    for change in changes:
        sql = change.sql if isinstance(change, Change) else change["sql"]
        text = sql.strip().rstrip(";")
        blocks.append(f"{text};")
    return ("\n" + breakpoint + "\n").join(blocks) + "\n"


def summary(changes: Sequence[Any]) -> dict[str, Any]:
    """Counts a CLI can print, grouped by phase and by destructive flag."""
    dicts = _as_dicts(changes)
    by_phase = {phase: 0 for phase in PHASES}
    by_kind: dict[str, int] = {}
    destructive = [d for d in dicts if d["destructive"]]
    for change in dicts:
        by_phase[change.get("phase", EXPAND)] = by_phase.get(change.get("phase", EXPAND), 0) + 1
        by_kind[change["kind"]] = by_kind.get(change["kind"], 0) + 1
    return {
        "statements": len(dicts),
        "destructive": len(destructive),
        "tables_affected": sorted({str(d["table"]) for d in dicts if d.get("table")}),
        "by_phase": by_phase,
        "by_kind": by_kind,
        "destructive_statements": [str(d["sql"]).splitlines()[0] for d in destructive],
    }
