"""`bloodflow explain` - explain a query on the database, or a planned change."""

from __future__ import annotations

import sys

from .. import history
from .. import planutil
from .. import results
from .. import sqltext
from ..errors import CliError, UsageError
from ..text import format_ms
from . import common

NAME = "explain"
HELP = "Explain a SQL query, a migration file, or the planned schema change"
DESCRIPTION = (
    "query mode:      bloodflow explain --sql 'select ...'  (-f FILE, or - for stdin)\n"
    "migration mode:  bloodflow explain --migration 0001_add_orders.sql\n"
    "plan mode:       bloodflow explain [--from snapshot --to schema]\n"
    "Query plans come from the server (EXPLAIN QUERY PLAN / EXPLAIN); migration and plan\n"
    "explanations combine diff.plan() reasons with a local statement classifier."
)
_POSTGRES_PLAN = "EXPLAIN (VERBOSE, FORMAT JSON) "
_SQLITE_PLAN = "EXPLAIN QUERY PLAN "


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_schema(parser)
    common.add_plan_args(parser)
    common.add_source_targets(parser)
    parser.add_argument("--sql", "-e", default=None, help="statement to explain on the database")
    parser.add_argument("-f", "--file", default=None, metavar="FILE", help="read statements from FILE")
    parser.add_argument("--migration", default=None, metavar="NAME", help="explain a migration file in the directory")


def run(args, ctx) -> int:
    if args.migration:
        return _explain_migration(ctx, args)
    text = _query_text(ctx, args)
    if text:
        return _explain_query(ctx, args, text)
    return _explain_plan(ctx, args)


def _query_text(ctx, args) -> str:
    if args.sql and args.file:
        raise UsageError("--sql and --file cannot be combined")
    if args.sql:
        return args.sql
    if args.file:
        path = common.resolve(ctx, args.file)
        if not path.is_file():
            raise CliError("%s not found" % path)
        return path.read_text(encoding="utf-8")
    if not sys.stdin or sys.stdin.isatty():
        return ""
    return sys.stdin.read()


def _explain_query(ctx, args, text: str) -> int:
    statements = sqltext.split_statements(text)
    if not statements:
        raise UsageError("no statement to explain")
    database = common.open_db(ctx, args, read_only=True)
    prefix = _SQLITE_PLAN if database.is_sqlite else _POSTGRES_PLAN
    entries = []
    for statement in statements:
        entry = {"sql": statement, "plan": None, "error": None, "notes": []}
        try:
            query = database.query(prefix + statement)
            entry["plan"] = {"columns": query["columns"], "rows": query["rows"], "elapsedMs": query["elapsedMs"]}
            entry["notes"] = plan_notes(query["rows"], database.is_sqlite)
        except Exception as exc:  # noqa: BLE001 - a bad query is user input
            entry["error"] = "%s: %s" % (type(exc).__name__, exc)
        entries.append(entry)
    payload = {
        "ok": all(entry["error"] is None for entry in entries),
        "command": "explain",
        "mode": "query",
        "connection": common.connection_payload(database),
        "results": entries,
    }

    def render(document):
        lines = []
        for entry in document["results"]:
            lines.append(sqltext.one_line(entry["sql"], 120))
            if entry["error"]:
                lines.append("  error: %s" % entry["error"])
                continue
            rows = entry["plan"]["rows"]
            for row in rows:
                lines.append("  " + " | ".join(str(cell) for cell in row))
            for note in entry["notes"]:
                lines.append("  note: %s" % note)
            lines.append("  (%s, %s)" % (document["connection"]["server"], format_ms(entry["plan"]["elapsedMs"])))
        return lines

    ctx.emit(payload, render)
    return 0 if payload["ok"] else 1


def plan_notes(rows, is_sqlite: bool) -> list:
    notes = []
    flat = " ".join(str(cell) for row in rows for cell in (row if isinstance(row, (list, tuple)) else [row]))
    if is_sqlite:
        if "SCAN" in flat.upper() and "USING INDEX" not in flat.upper():
            notes.append("full table scan: no index used for this plan")
        if "USE TEMP B-TREE" in flat.upper():
            notes.append("temporary B-tree: ORDER BY or GROUP BY is not index supported")
        if "SUBQUERY" in flat.upper() or "CORRELATED" in flat.upper():
            notes.append("subquery execution: check for a per-row cost")
    else:
        lowered = flat.lower()
        if "seq scan" in lowered:
            notes.append("sequential scan reported by the planner")
        if "sort" in lowered and "index" not in lowered:
            notes.append("explicit sort node: consider an index matching the order by")
        if "nested loop" in lowered:
            notes.append("nested loop join: verify the row estimates")
    return notes


def _explain_migration(ctx, args) -> int:
    directory = common.migration_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    wanted = args.migration
    match = next((m for m in migrations if m["name"] == wanted or m["stem"] == wanted or m["tag"] == wanted
                  or history.tag_of(m["tag"]) == wanted.zfill(4)), None)
    if not match:
        raise CliError("no migration %r in %s" % (wanted, directory),
                       hint="Available: %s" % (", ".join(m["name"] for m in migrations[:10]) or "none"))
    journal = history.read_journal(common.meta_dir(ctx, args))
    entry = history.entry_for_tag(journal, match["stem"])
    steps = planutil.normalize_plan([{"sql": statement} for statement in match["statements"]], "migration file")
    applied = None
    if args.db_url or ctx.config.db_url():
        try:
            database = common.open_db(ctx, args, read_only=True)
            status = results.normalize_status(
                ctx.siblings.migrate.status(database.conn, str(directory)), "migrate.status()")
            rows, _orphans = results.merge_states([match], status)
            applied = rows[0]["state"]
            database.close()
        except Exception as exc:  # noqa: BLE001 - history is optional context
            ctx.debug("history lookup failed: %s" % exc)
    payload = {
        "ok": True,
        "command": "explain",
        "mode": "migration",
        "file": match["path"],
        "checksum": match["checksum"],
        "bytes": match["bytes"],
        "journal": entry,
        "applied": applied,
        "summary": planutil.summary(steps),
        "steps": steps,
    }

    def render(document):
        lines = ["explain %s" % document["file"]]
        lines.append("  checksum %s  %d statement(s)" % (document["checksum"][:12], len(document["steps"])))
        if document.get("journal"):
            lines.append("  journal idx %s, when %s, breakpoints %s"
                         % (document["journal"].get("idx"), document["journal"].get("when"),
                            document["journal"].get("breakpoints")))
        if document.get("applied"):
            lines.append("  database history: %s" % document["applied"])
        lines.extend("  " + line for line in planutil.render_steps(document["steps"]))
        return lines

    ctx.emit(payload, render)
    return 0


def _explain_plan(ctx, args) -> int:
    ctx.require_config()
    target, target_source = common.target_schema(ctx, args)
    base, base_source = common.base_schema(ctx, args, allow_empty=True)
    steps = common.plan(ctx, base, target, args, action="explain")
    payload = {
        "ok": True,
        "command": "explain",
        "mode": "plan",
        "from": base_source,
        "to": target_source,
        "changed": bool(steps),
        "summary": planutil.summary(steps),
        "steps": steps,
    }

    def render(document):
        if not document["changed"]:
            return ["explain %s -> %s" % (document["from"], document["to"]), "  no pending changes"]
        lines = ["explain %s -> %s" % (document["from"], document["to"])]
        lines.extend(planutil.render_summary(document["steps"], "plan"))
        lines.append("")
        lines.extend("  " + line for line in planutil.render_steps(document["steps"]))
        lines.append("")
        lines.append("  apply with `bloodflow migrate` (destructive steps need --allow-destructive)")
        return lines

    ctx.emit(payload, render)
    return 0
