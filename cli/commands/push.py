"""`bloodflow push` - apply the project schema straight to a database."""

from __future__ import annotations


from .. import planutil
from .. import schema as schema_module
from .. import sqltext
from ..errors import CliError, ConfirmationError
from . import common

NAME = "push"
HELP = "Push the schema to the database without migration files"
DESCRIPTION = (
    "Introspects the target database, diffs it against the project schema with diff.plan()\n"
    "and executes the resulting statements in one transaction. Destructive statements are\n"
    "blocked unless --allow-destructive; when blocked nothing is applied at all."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_schema(parser)
    common.add_plan_args(parser)
    common.add_destructive(parser)
    parser.add_argument("--dry-run", action="store_true", help="open read-only and print the statements")
    parser.add_argument("--no-verify", action="store_true", help="skip the post-push re-introspection")
    parser.add_argument("--snapshot-out", default=None, metavar="FILE", help="record a snapshot after a successful push")


def run(args, ctx) -> int:
    ctx.require_config()
    target, target_source = common.target_schema(ctx, args)
    database = common.open_db(ctx, args, read_only=args.dry_run)
    actual, excluded = common.pull_schema(ctx, database)
    declared = common.declared_renames(ctx, args)
    steps = common.plan(ctx, actual, target, args, action="push", renames=declared)
    allowed = common.allow_destructive(ctx, args)
    runnable, blocked = planutil.gate(steps, allowed, renames=declared)
    if not allowed:
        approved = [step for step in runnable if step["destructive"]]
        if approved:
            ctx.note("running %d rename(s) declared with --rename/--renames without --allow-destructive"
                     % len(approved))
    stats = planutil.summary(steps)
    payload = {
        "ok": True,
        "command": "push",
        "connection": common.connection_payload(database),
        "target": target_source,
        "actualTables": len(actual.get("tables", [])),
        "excluded": excluded,
        "changed": bool(steps),
        "summary": stats,
        "steps": steps,
        "blocked": [step["index"] for step in blocked],
        "dryRun": bool(args.dry_run),
        "executed": None,
    }

    def render(document):
        lines = ["push %s -> %s" % (document["connection"]["target"], document["target"])]
        if document["excluded"]:
            lines.append("  excluded: %s (migration bookkeeping)" % ", ".join(document["excluded"]))
        if not document["changed"]:
            lines.append("database already matches the schema")
            return lines
        lines.extend(planutil.render_summary(document["steps"], "push"))
        if document["blocked"]:
            lines.append("%d destructive step(s) blocked" % len(document["blocked"]))
        lines.extend("  " + line for line in planutil.render_steps(document["steps"], numbered=True))
        if document["dryRun"]:
            lines.append("dry run: nothing executed")
        if document.get("verification"):
            lines.append("verified: %s" % document["verification"]["matches"])
        return lines

    if args.fail_on_destructive and stats["destructive"]:
        raise ConfirmationError(
            "%d destructive change(s) in the push; nothing was applied" % stats["destructive"],
            hint="Review `bloodflow diff`, then drop --fail-on-destructive to accept.",
            data=payload,
            detail=planutil.render_steps(steps, numbered=True),
        )
    if blocked and not args.dry_run:
        raise ConfirmationError(
            "%d destructive change(s) blocked; nothing was pushed" % len(blocked),
            hint="Review `bloodflow diff`, then re-run with --allow-destructive.",
            data=payload,
            detail=planutil.render_steps(blocked, numbered=True),
        )
    if args.dry_run or not runnable:
        ctx.emit(payload, render)
        return 0

    result = database.execute_statements(planutil.statements(runnable))
    if result["failed"]:
        raise CliError(
            "push failed on statement %r: %s" % (sqltext.one_line(result["failed"]["sql"], 60),
                                                 result["failed"]["error"]),
            hint="Transaction rolled back." if result.get("rolledBack") else "Statements before it were committed.",
        )
    payload["executed"] = {"statements": result["executed"], "elapsedMs": result["elapsedMs"],
                           "transactional": result["transactional"]}
    if not args.no_verify:
        after, _recheck = common.pull_schema(ctx, database)
        remaining = common.plan(ctx, after, target, args, action="verify push", renames=declared)
        comparison = schema_module.compare(after, target)
        payload["verification"] = {
            "matches": not remaining and not schema_module.has_changes(comparison),
            "remainingSteps": len(remaining),
            "changes": schema_module.describe_compare(comparison),
        }
    if args.snapshot_out:
        path = common.resolve(ctx, args.snapshot_out)
        text = ctx.siblings.snapshots.dumps(target)
        if isinstance(text, (bytes, bytearray)):
            text = text.decode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        payload["snapshotOut"] = str(path)
    ctx.emit(payload, render)
    return 0
