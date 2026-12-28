"""The change record emitted by the differ.

``plan()`` renders these as plain dicts so callers never need to import them, but
they carry the metadata the three public keys cannot express: which expand/contract
phase a statement belongs to, what kind of operation it is, and which table it
touches. That is what lets a CLI group, gate or dry-run a plan safely.
"""

from __future__ import annotations

from dataclasses import dataclass

PRE = "pre"
EXPAND = "expand"
BACKFILL = "backfill"
CONTRACT = "contract"
POST = "post"

PHASES = (PRE, EXPAND, BACKFILL, CONTRACT, POST)


@dataclass(frozen=True)
class Change:
    """One executable SQL statement plus the safety information around it."""

    sql: str
    destructive: bool
    reason: str
    phase: str = EXPAND
    kind: str = "statement"
    table: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "sql": self.sql,
            "destructive": self.destructive,
            "reason": self.reason,
            "phase": self.phase,
            "kind": self.kind,
            "table": self.table,
        }

    def __str__(self) -> str:  # pragma: no cover - debugging helper
        flag = "destructive" if self.destructive else "safe"
        return f"[{self.phase}/{flag}] {self.sql}  # {self.reason}"


def changes_to_dicts(changes) -> list[dict[str, object]]:
    return [change.as_dict() if isinstance(change, Change) else dict(change) for change in changes]
