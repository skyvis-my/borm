"""`bloodflow plan` - show the migration SQL for a schema change, offline."""

from __future__ import annotations


from .. import history
from .. import planutil
from .. import sqltext
from ..errors import ConfirmationError
from . import common

NAME = "plan"
HELP = "Print the statements a generate would produce (no writes)"
DESCRIPTION = (
    "Runs diff.plan() between --from (latest snapshot by default) and --to (the project\n"
    "schema by default) and prints every statement with its reason and destructive flag."
)


def add_arguments(parser) -> None:
    common.add_schema(parser)
    common.add_plan_args(parser)
    common.add_source_targets(parser)
    common.add_directory(parser)
    common.add_destructive(parser)
    parser.add_argument("--sql-only", action="store_true", help="print SQL only, no annotations")
    parser.add_argument("--no-breakpoints", action="store_true", help="omit --> statement-breakpoint markers")
    parser.add_argument("-o", "--output", default=None, metavar="FILE", help="also write the SQL to FILE")


def run(args, ctx) -> int:
    ctx.require_config()
    target, target_source = common.target_schema(ctx, args)
    base, base_source = common.base_schema(ctx, args, allow_empty=True)
    steps = common.plan(ctx, base, target, args, action="plan")
    stats = planutil.summary(steps)
    migration_sql = sqltext.render_sql(steps, breakpoints=not args.no_breakpoints, header=[])
    payload = {
        "ok": True,
        "command": "plan",
        "dialect": ctx.dialect(),
        "from": base_source,
        "to": target_source,
        "directory": str(common.migration_dir(ctx, args)),
        "changed": bool(steps),
        "summary": stats,
        "steps": steps,
        "statements": planutil.statements(steps),
        "sql": migration_sql,
        "onDisk": _on_disk(ctx, args),
    }
    if args.fail_on_destructive and stats["destructive"]:
        raise ConfirmationError(
            "plan contains %d destructive change(s)\n%s"
            % (stats["destructive"], "\n".join("  " + line for line in planutil.render_steps(steps)[:10])),
            hint="Inspect with `bloodflow plan` and drop --fail-on-destructive to accept.",
        )
    if args.output:
        path = common.resolve(ctx, args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(migration_sql, encoding="utf-8")
        payload["output"] = str(path)
    ctx.emit(payload, _render(args, payload))
    return 0


def _render(args, payload: dict):
    def render(document):
        if args.sql_only:
            return document["sql"].rstrip().splitlines()
        lines = ["plan %s -> %s" % (document["from"], document["to"])]
        if not document["changed"]:
            lines.append("no changes")
            return lines
        lines.extend(planutil.render_summary(document["steps"], "summary"))
        lines.append("")
        lines.extend(planutil.render_steps(document["steps"]))
        if document.get("output"):
            lines.append("  wrote: %s" % document["output"])
        return lines

    return render


def _on_disk(ctx, args):
    directory = common.migration_dir(ctx, args)
    entries = history.read_journal(common.meta_dir(ctx, args)).get("entries", [])
    return {"directory": str(directory), "files": len(sqltext.read_sql_files(directory)),
            "journalEntries": len(entries)}
