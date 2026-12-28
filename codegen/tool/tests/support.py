"""Shared setup for the generator's own tests.

The tool modules import each other by bare name (`import sqlscan as S`) because `gen.py` puts its own
directory on `sys.path` before importing them. Doing that here means every test file reaches the real
modules with one import of its own.

Run from the repository root:

    python3 -m unittest discover -s codegen/tool/tests -t codegen/tool/tests
"""

from __future__ import annotations

import os
import sys

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(TOOL))
if TOOL not in sys.path:
    sys.path.insert(0, TOOL)

import codes as C  # noqa: E402
import emit as E  # noqa: E402
import gen as G  # noqa: E402
import manifest as X  # noqa: E402
import model as M  # noqa: E402
import sqlscan as S  # noqa: E402
import sqltypes as T  # noqa: E402
from diagnostics import DiagnosticList, Source, nearest  # noqa: E402

# The six aliases above are re-exported on purpose; a test that needs a module imports it through
# here rather than repeating the path setup.

FIXTURES = os.path.join(REPO, "codegen", "fixtures")
GENERATED = os.path.join(REPO, "codegen", "gen")
CONFIG = os.path.join(FIXTURES, "codegen.json")


def column(spec: str) -> M.Column:
    """`"id bigint"`, `"bio text null"`, `"total numeric(10,2) null"`."""
    words = spec.split()
    name, rest = words[0], words[1:]
    nullable = "null" in rest
    raw = " ".join(w for w in rest if w != "null")
    logical = T.resolve(raw, DiagnosticList(), where=f"column {name}")
    return M.Column(name, logical, nullable, None)


def table(name: str, *specs: str) -> M.Table:
    return M.Table(name, tuple(column(spec) for spec in specs))


def users_table(*extra: str) -> M.Table:
    return table("users", "id bigint", "email text", "bio text null", "age integer",
                 "type varchar null", *extra)


def compile_sql(sql: str, *, tables=(), params=None, columns=None, name: str = "q"):
    """Compile one statement and hand back both the result and what was said about it."""
    diags = DiagnosticList()
    src = Source("inline.blood", sql, label=f"query {name!r}")
    item = {"name": name, "sql": sql, "params": list(params or []), "columns": columns}
    return M.compile_query(item, list(tables), src, diags), diags


def param(name: str, raw: str, nullable: bool = False) -> dict:
    out = {"name": name, "type": raw}
    if nullable:
        out["nullable"] = True
    return out


def declared(name: str, raw: str, nullable: bool | None = None) -> dict:
    out = {"name": name, "type": raw}
    if nullable is not None:
        out["nullable"] = nullable
    return out


def codes_of(diags: DiagnosticList) -> list[str]:
    return [d.code for d in diags.items]


def code_counts(diags: DiagnosticList) -> dict[str, int]:
    seen: dict[str, int] = {}
    for item in codes_of(diags):
        seen[item] = seen.get(item, 0) + 1
    return seen


def message(diags: DiagnosticList, code: str) -> str:
    """The message for `code`, so a test asserts on the sentence a user would read."""
    for item in diags.items:
        if item.code == code:
            return item.message
    raise AssertionError(f"nothing reported {code!r}; got {codes_of(diags)}")


def hint(diags: DiagnosticList, code: str) -> str:
    for item in diags.items:
        if item.code == code:
            return item.hint or ""
    raise AssertionError(f"nothing reported {code!r}; got {codes_of(diags)}")
