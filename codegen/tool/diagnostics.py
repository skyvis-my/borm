"""Structured build-time diagnostics.

Every refusal the compiler makes carries a stable code, a file, and a character offset when one
is known, so a caller can render the same failure as human text or machine JSON without losing
the location. Codes are part of the tool's contract: they are named in tests and in fixture
comments, so renaming one is a breaking change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable

SEVERITIES = ("error", "warning", "info")


@dataclass
class Source:
    """Text used to turn an offset into a line, a column and a caret.

    `label` qualifies the location when the text is not the whole file, which is how SQL is carried:
    an offset inside a query's `sql` string would otherwise point at an unrelated byte of the JSON.
    """

    path: str
    text: str
    label: str | None = None
    _line_starts: list[int] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        starts = [0]
        for i, ch in enumerate(self.text):
            if ch == "\n":
                starts.append(i + 1)
        self._line_starts = starts

    def locate(self, offset: int | None) -> tuple[int, int] | None:
        if offset is None or offset < 0 or offset > len(self.text):
            return None
        lo, hi = 0, len(self._line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._line_starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, offset - self._line_starts[lo] + 1

    def line_slice(self, offset: int | None) -> tuple[int, str, int] | None:
        """(line number, full line text, column) for an offset, for rendering a caret."""
        at = self.locate(offset)
        if at is None:
            return None
        line, col = at
        start = self._line_starts[line - 1]
        end = self.text.find("\n", start)
        if end == -1:
            end = len(self.text)
        return line, self.text[start:end], col


@dataclass
class Diagnostic:
    severity: str
    code: str
    message: str
    source: Source | None = None
    offset: int | None = None
    hint: str | None = None
    related: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown severity {self.severity!r}")

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def location(self) -> tuple[str, int, int] | None:
        if self.source is None:
            return None
        at = self.source.locate(self.offset)
        path = self.source.path if self.source.label is None else \
            f"{self.source.path} ({self.source.label})"
        if at is None:
            return (path, 0, 0)
        return (path, at[0], at[1])

    def to_dict(self) -> dict[str, Any]:
        loc = self.location()
        out: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if loc is not None:
            out["file"], out["line"], out["column"] = loc
            if self.source.label:
                out["context"] = self.source.label
        if self.hint:
            out["hint"] = self.hint
        if self.related:
            out["related"] = list(self.related)
        return out


class DiagnosticList:
    """Collected diagnostics with rendering and exit-status policy."""

    def __init__(self) -> None:
        self.items: list[Diagnostic] = []

    def add(self, severity: str, code: str, message: str, *, source: Source | None = None,
           offset: int | None = None, hint: str | None = None,
           related: Iterable[str] = ()) -> Diagnostic:
        d = Diagnostic(severity, code, message, source=source, offset=offset, hint=hint,
                       related=list(related))
        self.items.append(d)
        return d

    def error(self, code: str, message: str, **kw: Any) -> Diagnostic:
        return self.add("error", code, message, **kw)

    def warning(self, code: str, message: str, **kw: Any) -> Diagnostic:
        return self.add("warning", code, message, **kw)

    def info(self, code: str, message: str, **kw: Any) -> Diagnostic:
        return self.add("info", code, message, **kw)

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.items if d.is_error]

    @property
    def ok(self) -> bool:
        return not self.errors

    def extend(self, other: "DiagnosticList") -> None:
        self.items.extend(other.items)

    def render_text(self) -> str:
        out: list[str] = []
        for d in self.items:
            head = f"{d.severity}[{d.code}]: {d.message}"
            out.append(head)
            if d.source is not None:
                found = d.source.line_slice(d.offset)
                if found is None:
                    out.append(f"  --> {d.source.path}")
                else:
                    line, text, col = found
                    shown, pad = _window(text, col)
                    where = d.source.path if d.source.label is None else \
                        f"{d.source.path} ({d.source.label})"
                    out.append(f"  --> {where}:{line}:{col}")
                    out.append(f" {line:>3} | {shown}")
                    out.append(f"     | {' ' * pad}^")
            for rel in d.related:
                out.append(f"   = {rel}")
            if d.hint:
                out.append(f"  hint: {d.hint}")
        return "\n".join(out)

    def render_json(self) -> str:
        return json.dumps([d.to_dict() for d in self.items], indent=2, ensure_ascii=False)

    def summary(self) -> str:
        n_err = len(self.errors)
        n_warn = len([d for d in self.items if d.severity == "warning"])
        n_info = len([d for d in self.items if d.severity == "info"])
        return f"errors={n_err} warnings={n_warn} info={n_info}"


def _window(text: str, col: int, span: int = 72) -> tuple[str, int]:
    """Clip a long line around the caret, keeping the caret aligned with what is shown."""
    if len(text) <= span:
        return text, col - 1
    start = max(0, col - 1 - span // 2)
    stop = min(len(text), start + span)
    start = max(0, stop - span)
    lead = "" if start == 0 else "..."
    tail = "" if stop == len(text) else "..."
    shown = lead + text[start:stop] + tail
    return shown, len(lead) + (col - 1 - start)


def nearest(name: str, candidates: Iterable[str], *, limit: int = 3) -> list[str]:
    """Closest candidate names by shared-prefix/edit similarity, for `did you mean` hints.

    Small and dependency free: a schema never has enough names for this to matter, and avoiding
    difflib's SequenceMatcher keeps the ranking stable and explainable in tests.
    """
    target = name.lower()
    scored: list[tuple[int, str]] = []
    for cand in candidates:
        low = cand.lower()
        if low == target:
            score = 0
        elif low.startswith(target) or target.startswith(low):
            score = 1 + abs(len(low) - len(target))
        else:
            shared = _common_subsequence_len(target, low)
            score = 2 + (len(low) - shared) + abs(len(low) - len(target))
        scored.append((score, cand))
    scored.sort(key=lambda pair: (pair[0], pair[1]))
    return [cand for score, cand in scored if score <= 6][:limit]


def _common_subsequence_len(a: str, b: str) -> int:
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, start=1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
            else:
                cur[j] = max(prev[j], cur[j - 1])
        prev = cur
    return prev[len(b)]
