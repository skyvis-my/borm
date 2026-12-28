"""`bloodflow diff` - compare two schema or snapshot documents."""

from __future__ import annotations


from .. import planutil
from .. import schema as schema_module
from .. import sqltext
from ..errors import InvalidError, UsageError
from . import common

NAME = "diff"
HELP = "Diff two schema/snapshot files and print the statements"
DESCRIPTION = (
    "Positional form: bloodflow diff before.json after.json\n"
    "Flags:   bloodflow diff --from a.json --to b.json\n"
    "SQL, destructive flags and reasons come from diff.plan(); the name-level summary\n"
    "is computed locally so it is readable without the diff scope installed."
)


def add_arguments(parser) -> None:
    parser.add_argument("before", nargs="?", help="schema or snapshot to start from")
    parser.add_argument("after", nargs="?", help="schema or snapshot to compare against")
    common.add_source_targets(parser)
    common.add_plan_args(parser)
    common.add_destructive(parser)
    parser.add_argument("--sql-only", action="store_true", help="print SQL only")
    parser.add_argument("--summary-only", action="store_true", help="skip the SQL")
    parser.add_argument("--fail-on-change", action="store_true", help="exit 3 when the documents differ")
    parser.add_argument("-o", "--output", default=None, metavar="FILE", help="write the SQL to FILE")


def run(args, ctx) -> int:
    before_path = args.before or args.base
    after_path = args.after or args.target
    if not before_path or not after_path:
        raise UsageError(
            "diff needs two documents",
            hint="bloodflow diff before.json after.json  (or --from/--to)",
        )
    before, before_origin = ctx.read_schema(before_path, str(before_path))
    after, after_origin = ctx.read_schema(after_path, str(after_path))
    before_resolved = str(common.resolve(ctx, before_path))
    after_resolved = str(common.resolve(ctx, after_path))
    summary = schema_module.compare(before, after)
    steps = common.plan(ctx, before, after, args, action="diff")
    stats = planutil.summary(steps)
    rendered = sqltext.render_sql(steps, breakpoints=True, header=[])
    payload = {
        "ok": True,
        "command": "diff",
        "before": {"path": before_resolved, "origin": before_origin, "summary": schema_module.summarize(before)},
        "after": {"path": after_resolved, "origin": after_origin, "summary": schema_module.summarize(after)},
        "changed": schema_module.has_changes(summary) or bool(steps),
        "structural": summary,
        "summary": stats,
        "steps": steps,
        "sql": rendered,
    }

    if args.fail_on_change and payload["changed"]:
        raise InvalidError(
            "documents differ: %s\n%s" % (ctx.display(after_resolved), "\n".join(
                "  " + item for item in (schema_module.describe_compare(summary) or ["%d plan step(s)" % len(steps)]))),
            hint="Drop --fail-on-change to accept the difference.",
        )

    def render(document):
        if args.sql_only:
            return document["sql"].rstrip().splitlines()
        lines = ["diff %s -> %s" % (ctx.display(document["before"]["path"]), ctx.display(document["after"]["path"]))]
        names = schema_module.describe_compare(document["structural"])
        if names:
            lines.append("changes:")
            lines.extend("  " + item for item in names)
        else:
            lines.append("changes: none at name level")
        if not args.summary_only:
            lines.append("")
            lines.extend(planutil.render_summary(document["steps"], "plan"))
            lines.extend(planutil.render_steps(document["steps"]))
        if document.get("output"):
            lines.append("wrote %s" % document["output"])
        return lines

    if args.output:
        path = common.resolve(ctx, args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        payload["output"] = str(path)
    ctx.emit(payload, render)
