"""`bloodflow migrate` - apply migration files through the migrate scope."""

from __future__ import annotations

from .. import results
from .. import sqltext
from ..errors import CliError, ConfirmationError
from . import common

NAME = "migrate"
HELP = "Apply pending migrations from the migration directory"
DESCRIPTION = (
    "Executes migrate.apply(conn, directory). The CLI records nothing in the database\n"
    "itself: applied history, locking and checksums belong to the migrate scope (14).\n"
    "Pending SQL is scanned locally for destructive statements and blocked unless\n"
    "--allow-destructive is given."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_directory(parser)
    common.add_destructive(parser)
    parser.add_argument("--dry-run", action="store_true", help="list pending migrations without executing")
    parser.add_argument("--skip-risk-check", action="store_true",
                        help="apply even if the local destructive scan finds drops or truncates")


def run(args, ctx) -> int:
    ctx.require_config()
    directory = common.migration_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    if not migrations:
        payload = {"ok": True, "command": "migrate", "directory": str(directory), "files": 0, "applied": [],
                   "pending": [], "message": "no migration files found"}
        ctx.emit(payload, ["no migrations in %s" % directory])
        return 0

    database = None
    absent = common.missing_db_target(ctx, args) if args.dry_run else None
    if absent is None:
        database = common.open_db(ctx, args, read_only=args.dry_run)
    if database is None:
        status = {"applied": [], "pending": [], "reported": False, "shape": "none"}
        rows, orphans = results.merge_states(migrations, status)
        connection = common.absent_connection(absent)
    else:
        raw_status = ctx.siblings.migrate.status(database.conn, str(directory))
        status = results.normalize_status(raw_status, "migrate.status()")
        rows, orphans = results.merge_states(migrations, status)
        connection = common.connection_payload(database)
    pending = [row for row in rows if row["state"] == "pending"]
    risks = scan([migration for migration in migrations if migration["name"] in {row["name"] for row in pending}])

    # "applied"/"pending" describe the state found before applying; "result"/"remaining" the run itself.
    payload = {
        "ok": True,
        "command": "migrate",
        "directory": str(directory),
        "connection": connection,
        "files": len(migrations),
        "applied": [row["name"] for row in rows if row["state"] == "applied"],
        "pending": [row["name"] for row in pending],
        "orphans": orphans,
        "risks": risks,
        "dryRun": bool(args.dry_run),
        "result": None,
        "remaining": None,
    }
    if absent is not None:
        ctx.note("database file %s does not exist yet; every migration would be applied" % absent)

    # A dry run executes nothing, so it reports the risks instead of being gated on them.
    if (pending and risks["destructive"] and not args.dry_run
            and not (common.allow_destructive(ctx, args) or args.skip_risk_check)):
        raise ConfirmationError(
            "%d pending migration(s) contain destructive statements" % len(pending),
            hint="Review them (`bloodflow plan`), then re-run with --allow-destructive.",
            data=payload, detail=summary_lines(payload),
        )

    if args.dry_run:
        ctx.emit(payload, _render(payload))
        return 0

    raw_apply = ctx.siblings.migrate.apply(database.conn, str(directory))
    applied = results.normalize_apply(raw_apply, "migrate.apply()")
    payload["result"] = {"count": applied["count"], "names": [entry["name"] for entry in applied["applied"]],
                         "reported": applied["reported"]}
    if applied["error"]:
        raise CliError("migrate.apply() failed: %s" % applied["error"],
                       hint="Inspect `bloodflow status` and repair history with `baseline` if needed.",
                       data=payload, detail=summary_lines(payload))
    after_raw = ctx.siblings.migrate.status(database.conn, str(directory))
    after = results.normalize_status(after_raw, "migrate.status()")
    remaining = [entry["name"] for entry in after["pending"]]
    payload["remaining"] = remaining
    payload["ok"] = not remaining
    if remaining:
        raise CliError("%d migration(s) still pending after apply: %s" % (len(remaining), ", ".join(remaining[:5])),
                       hint="`bloodflow status` shows the recorded history.",
                       data=payload, detail=summary_lines(payload))
    ctx.emit(payload, _render(payload))
    return 0


def scan(migrations) -> dict:
    hits = []
    for migration in migrations:
        for statement in migration["statements"]:
            for risk in sqltext.risks(statement):
                if risk["severity"] in ("destructive",):
                    hits.append({"file": migration["name"], "kind": risk["kind"], "detail": risk["detail"],
                                 "statement": sqltext.one_line(statement, 80)})
    return {"destructive": hits, "count": len(hits)}


def summary_lines(payload: dict) -> list:
    """The rendered report, reused for the error block so a failed run still explains itself."""
    return _render(payload)(payload)


def _render(payload: dict):
    def render(document):
        lines = ["migrate %s (%s)" % (document["directory"], document["connection"]["target"])]
        lines.append("  files: %d, applied: %d, pending: %d"
                     % (document["files"], len(document["applied"]), len(document["pending"])))
        for row in document["pending"]:
            lines.append("  pending %s" % row)
        if document["orphans"]:
            lines.append("  in database history but not on disk: %s" % ", ".join(document["orphans"]))
        if document["risks"]["count"]:
            lines.append("  destructive statements: %d" % document["risks"]["count"])
            for hit in document["risks"]["destructive"][:8]:
                lines.append("    %s: %s (%s)" % (hit["file"], hit["kind"], hit["detail"]))
        if document["dryRun"]:
            lines.append("  dry run: nothing executed")
        if document["result"] is not None:
            count = document["result"]["count"]
            lines.append("  applied: %s" % ("unknown (migrate.apply reported nothing)" if count is None else count))
        if document["remaining"] is not None:
            lines.append("  still pending: %d" % len(document["remaining"]))
        return lines

    return render
