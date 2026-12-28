"""Plan handling: normalize `diff.plan` output, gate destructive changes, render."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import ConfirmationError, InvalidError
from . import sqltext


def normalize_plan(raw, source: str = "diff.plan()") -> list:
    """Coerce the agreed `[{"sql","destructive","reason"}]` shape (and variants)."""
    if raw is None:
        return []
    if isinstance(raw, dict):
        for key in ("statements", "changes", "plan", "queries", "sql"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
        else:
            raise InvalidError("%s returned an object without a statement list" % source,
                               hint="Expected a list of {\"sql\", \"destructive\", \"reason\"}.")
    if not isinstance(raw, (list, tuple)):
        raise InvalidError("%s returned %s, expected a list" % (source, type(raw).__name__))
    steps = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            record = {"sql": item}
        elif isinstance(item, dict):
            record = item
        else:
            raise InvalidError("%s returned %s at position %d" % (source, type(item).__name__, index))
        sql = record.get("sql") or record.get("query") or record.get("statement") or ""
        if not isinstance(sql, str):
            raise InvalidError("%s returned a non-string \"sql\" at position %d" % (source, index))
        reason = record.get("reason") or record.get("message") or record.get("name") or ""
        destructive = record.get("destructive")
        if destructive is None:
            destructive = record.get("isDestructive") or record.get("danger")
        risks = sqltext.risks(sql)
        if destructive is None:
            # No verdict from the sibling: fall back to the local classifier.
            destructive = any(risk["severity"] == "destructive" for risk in risks)
        steps.append(
            {
                "index": index,
                "sql": sql.strip(),
                "destructive": bool(destructive),
                "reason": str(reason).strip(),
                "kind": record.get("kind") or sqltext.statement_kind(sql),
                "table": record.get("table") or _table_hint(sql),
                "risks": risks,
            }
        )
    return steps


def _table_hint(sql: str) -> str:
    match = re.search(
        r"\b(?:create\s+table(?:\s+if\s+not\s+exists)?|drop\s+table(?:\s+if\s+exists)?|alter\s+table|"
        r"create\s+(?:unique\s+)?index(?:\s+if\s+not\s+exists)?|on)\s+[\"'`]?([\w$.]+)",
        sql or "",
        re.IGNORECASE,
    )
    return match.group(1) if match else ""


def statements(steps) -> list:
    return sqltext.flatten_steps(steps)


def summary(steps) -> dict:
    destructive = [step for step in steps if step["destructive"]]
    kinds = {}
    for step in steps:
        kinds[step["kind"]] = kinds.get(step["kind"], 0) + 1
    return {
        "steps": len(steps),
        "statements": len(statements(steps)),
        "destructive": len(destructive),
        "destructiveSteps": [step["index"] for step in destructive],
        "kinds": kinds,
    }


def gate(steps, allow_destructive: bool, action: str = "apply", renames=None) -> tuple:
    """Split into (runnable, blocked); blocked is empty when allowed.

    Renames the user declared with --rename/--renames are approved intent, so a sibling that
    marks them destructive does not hold up the rest of the plan.
    """
    if allow_destructive:
        return list(steps), []
    runnable, blocked = [], []
    for step in steps:
        if step["destructive"] and not approved_rename(step, renames):
            blocked.append(step)
        else:
            runnable.append(step)
    return runnable, blocked


_RENAME_PATTERNS = (
    re.compile(r"^alter\s+table\s+(?P<source>[\w.\"`]+)\s+rename\s+to\s+(?P<target>[\w.\"`]+)", re.IGNORECASE),
    re.compile(r"^alter\s+table\s+[\w.\"`]+\s+rename\s+column\s+(?P<source>[\w.\"`]+)\s+"
               r"to\s+(?P<target>[\w.\"`]+)", re.IGNORECASE),
)


def _name(identifier) -> str:
    """Bare folded identifier: "public"."orders" and orders both give orders."""
    text = str(identifier).strip()
    if len(text) >= 2 and text[0] in "\"`" and text[-1] == text[0]:
        text = text[1:-1]
    return text.rsplit(".", 1)[-1].lower()


def approved_rename(step, renames) -> bool:
    """True when the step is one of the renames declared for this run."""
    if not renames or step.get("kind") != "rename":
        return False
    pairs = list(zip([_name(source) for source in renames.get("sources") or []],
                     [_name(target) for target in renames.get("targets") or []]))
    for pattern in _RENAME_PATTERNS:
        match = pattern.match((step.get("sql") or "").strip())
        if match and (_name(match["source"]), _name(match["target"])) in pairs:
            return True
    return False


def require_confirmation(steps, allow_destructive: bool, action: str = "apply") -> list:
    """Raise a confirmation error listing every destructive change."""
    runnable, blocked = gate(steps, allow_destructive)
    if blocked:
        detail = "\n".join(
            "  #%d %s%s"
            % (step["index"], sqltext.one_line(step["sql"], 72), (" - " + step["reason"]) if step["reason"] else "")
            for step in blocked[:12]
        )
        more = "\n  ... %d more destructive change(s)" % (len(blocked) - 12) if len(blocked) > 12 else ""
        raise ConfirmationError(
            "%d destructive change(s) blocked; refusing to %s\n%s%s" % (len(blocked), action, detail, more),
            hint="Re-run with --allow-destructive (or set \"allowDestructive\": true) once the data loss is accepted.",
        )
    return runnable


def render_steps(steps, show_sql: bool = True, numbered: bool = True) -> list:
    lines = []
    for step in steps:
        label = "#%d" % step["index"] if numbered else "-"
        flags = []
        if step["destructive"]:
            flags.append("DESTRUCTIVE")
        for risk in step["risks"]:
            if risk["severity"] == "attention":
                flags.append(risk["kind"])
        header = "%s %s%s" % (label, step["kind"], (" [" + ", ".join(flags) + "]") if flags else "")
        lines.append(header)
        if step["reason"]:
            lines.append("    reason: %s" % step["reason"])
        for risk in step["risks"]:
            if risk["severity"] in ("destructive", "breaking"):
                lines.append("    note: %s" % risk["detail"])
        if show_sql and step["sql"]:
            for chunk in step["sql"].splitlines() or [""]:
                lines.append("    %s" % chunk)
    return lines


def render_summary(steps, header: str = "plan") -> list:
    stats = summary(steps)
    lines = ["%s: %d step(s), %d statement(s), %d destructive" % (header, stats["steps"], stats["statements"],
                                                                  stats["destructive"])]
    if stats["kinds"]:
        lines.append("kinds: " + ", ".join("%s=%d" % (k, v) for k, v in sorted(stats["kinds"].items())))
    return lines


def parse_renames(pairs=None, path: str = None) -> dict:
    """Build the `renames` argument for `diff.plan`.

    `--rename old:new` becomes Drizzle-shaped parallel lists. `--renames file.json`
    passes the document through untouched so rename files authored elsewhere work.
    """
    if path:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(document, dict) and "sources" in document and "targets" in document:
            return document
        if isinstance(document, dict):
            return {"sources": sorted(document), "targets": [document[key] for key in sorted(document)]}
        if isinstance(document, list):
            return {"sources": [item["from"] for item in document], "targets": [item["to"] for item in document]}
        raise InvalidError("%s: expected an object or list of {from,to}" % path)
    if not pairs:
        return None
    sources, targets = [], []
    for pair in pairs:
        if ":" not in pair:
            raise InvalidError("--rename %r: expected old:new" % pair)
        left, right = pair.split(":", 1)
        left, right = left.strip(), right.strip()
        if not left or not right:
            raise InvalidError("--rename %r: both names are required" % pair)
        sources.append(left)
        targets.append(right)
    if len(set(sources)) != len(sources):
        raise InvalidError("--rename: duplicate source name")
    return {"sources": sources, "targets": targets}
