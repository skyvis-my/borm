"""D1 SQL-surface restrictions applied to migration scripts.

These checks mirror the documented D1 SQL surface so a migration that can
never run remotely is refused before a request is sent.  They are lint rules
backed by Cloudflare's public documentation, not behaviour verified against a
live database in this repository (see ``d1kit/README.md``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from .sqlsplit import leading_keyword

__all__ = ["Violation", "check_d1_compatibility", "PRAGMA_ALLOWLIST"]

#: PRAGMAs that are documented as supported by D1.  Anything else is reported
#: as a warning because D1 supports only a subset and ignores the rest.
PRAGMA_ALLOWLIST = frozenset(
    {
        "foreign_keys",
        "defer_foreign_keys",
        "table_info",
        "table_list",
        "index_list",
        "index_info",
        "index_xinfo",
        "foreign_key_list",
        "foreign_key_check",
        "quick_check",
        "optimize",
        "case_sensitive_like",
        "recursive_triggers",
    }
)

_HARD_ERRORS = {
    "attach": "D1 does not support ATTACH",
    "detach": "D1 does not support DETACH",
    "vacuum": "D1 does not support VACUUM",
    "reindex": "D1 does not support REINDEX",
    "load_extension": "D1 does not support load_extension",
    "pragma": None,  # handled separately
}


@dataclass(frozen=True)
class Violation:
    """A compatibility problem found in one statement."""

    code: str
    severity: str  # "error" | "warning"
    message: str
    statement_index: int
    sql_preview: str

    def __str__(self) -> str:
        return f"[{self.severity}] {self.code} (statement {self.statement_index}): {self.message}"


def _preview(sql: str, limit: int = 70) -> str:
    flat = re.sub(r"\s+", " ", sql).strip()
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def check_d1_compatibility(
    statements: Sequence[str],
    *,
    pragma_allowlist: frozenset[str] = PRAGMA_ALLOWLIST,
    max_statement_bytes: int | None = None,
) -> list[Violation]:
    """Lint ``statements`` for known D1 limitations.

    ``max_statement_bytes`` optionally enforces a per-statement size cap
    (D1's free plan documents a limit; the value is caller-supplied because it
    varies by plan and is not verified from this repository).
    """
    violations: list[Violation] = []
    for index, sql in enumerate(statements):
        keyword = leading_keyword(sql)

        if keyword in ("begin", "commit", "rollback", "savepoint", "release", "end"):
            violations.append(
                Violation(
                    code="transaction_control",
                    severity="error",
                    message=(
                        "D1 rejects transaction control statements; a batch is "
                        "already one transaction"
                    ),
                    statement_index=index,
                    sql_preview=_preview(sql),
                )
            )
        elif keyword in ("attach", "detach", "vacuum", "reindex"):
            violations.append(
                Violation(
                    code=f"unsupported_{keyword}",
                    severity="error",
                    message=_HARD_ERRORS[keyword] or f"{keyword.upper()} is unsupported",
                    statement_index=index,
                    sql_preview=_preview(sql),
                )
            )
        elif keyword == "pragma":
            name = _pragma_name(sql)
            if name and name not in pragma_allowlist:
                violations.append(
                    Violation(
                        code="pragma_unsupported",
                        severity="warning",
                        message=(
                            f"PRAGMA {name} is not in D1's documented supported "
                            "set and may be ignored"
                        ),
                        statement_index=index,
                        sql_preview=_preview(sql),
                    )
                )

        if max_statement_bytes is not None and len(sql.encode("utf-8")) > max_statement_bytes:
            violations.append(
                Violation(
                    code="statement_too_large",
                    severity="error",
                    message=(
                        f"statement is {len(sql.encode('utf-8'))} bytes, over the "
                        f"{max_statement_bytes} byte limit"
                    ),
                    statement_index=index,
                    sql_preview=_preview(sql),
                )
            )
    return violations


def _pragma_name(sql: str) -> str | None:
    match = re.search(r"\bpragma\s+([A-Za-z_][A-Za-z0-9_]*)", sql, re.IGNORECASE)
    return match.group(1).lower() if match else None
