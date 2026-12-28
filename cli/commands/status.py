"""`bloodflow status` - applied vs pending migrations for a directory."""

from __future__ import annotations

from .. import history
from .. import results
from .. import sqltext
from ..errors import EXIT_DRIFT
from ..text import short_sha, table
from . import common

NAME = "status"
HELP = "Show applied and pending migrations plus directory health"
DESCRIPTION = (
    "Asks migrate.status(conn, directory) for the recorded history and joins it with the\n"
    "files on disk. Also reports journal/checksum integrity found locally."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_directory(parser)
    parser.add_argument("--exit-code", action="store_true", help="exit %d when migrations are pending" % EXIT_DRIFT)
    parser.add_argument("--quiet-summary", action="store_true", help="only print counts")


def run(args, ctx) -> int:
    ctx.require_config()
    directory = common.migration_dir(ctx, args)
    meta = common.meta_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    absent = common.missing_db_target(ctx, args)
    database = None if absent is not None else common.open_db(ctx, args, read_only=True)
    if database is None:
        status = {"applied": [], "pending": [], "reported": False, "shape": "none"}
        connection = common.absent_connection(absent)
    else:
        raw = ctx.siblings.migrate.status(database.conn, str(directory))
        status = results.normalize_status(raw, "migrate.status()")
        connection = common.connection_payload(database)
    rows, orphans = results.merge_states(migrations, status)
    issues = history.integrity(directory, meta, dialect=ctx.config.dialect)
    pending = [row for row in rows if row["state"] == "pending"]
    applied = [row for row in rows if row["state"] == "applied"]
    if absent is not None:
        ctx.note("database file %s does not exist yet; every migration is pending" % absent)
    payload = {
        "ok": True,
        "command": "status",
        "connection": connection,
        "directory": str(directory),
        "counts": {"files": len(migrations), "applied": len(applied), "pending": len(pending),
                   "orphans": len(orphans)},
        "migrations": rows,
        "orphans": orphans,
        "journal": history.reconcile(directory, meta),
        "integrity": {"errors": sum(1 for i in issues if i["severity"] == "error"),
                      "warnings": sum(1 for i in issues if i["severity"] == "warning")},
        "issues": issues,
        "siblings": ctx.siblings.report(),
    }

    def render(document):
        lines = ["status %s" % document["connection"]["target"]]
        counts = document["counts"]
        lines.append("  %d file(s): %d applied, %d pending, %d recorded but missing on disk"
                     % (counts["files"], counts["applied"], counts["pending"], counts["orphans"]))
        if document["orphans"]:
            lines.append("  orphaned history entries: %s" % ", ".join(document["orphans"]))
        if document["migrations"] and not args.quiet_summary:
            lines.append("")
            lines.extend("  " + line for line in table(
                [[row["name"], row["state"], short_sha(row["localChecksum"]),
                  short_sha(row["checksum"]) if row["checksum"] else "-",
                  row["statements"], row["appliedAt"] or "-"] for row in document["migrations"]],
                ["migration", "state", "local", "recorded", "stmts", "appliedAt"]))
        integrity = document["integrity"]
        if integrity["errors"] or integrity["warnings"]:
            lines.append("  integrity: %d error(s), %d warning(s)" % (integrity["errors"], integrity["warnings"]))
            for issue in document["issues"][:8]:
                lines.append("    [%s] %s: %s" % (issue["severity"], issue["path"], issue["message"]))
        unavailable = [name for name, info in document["siblings"].items() if not info["available"]]
        if unavailable:
            lines.append("  unavailable sibling modules: %s" % ", ".join(sorted(unavailable)))
        return lines

    ctx.emit(payload, render)
    if args.exit_code and pending:
        return EXIT_DRIFT
    return 0
