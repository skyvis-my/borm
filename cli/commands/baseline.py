"""`bloodflow baseline` - record existing migrations as applied without running them."""

from __future__ import annotations

from .. import history
from .. import results
from .. import sqltext
from ..errors import CliError, ConfirmationError
from ..siblings import call
from . import common

NAME = "baseline"
HELP = "Mark existing migrations as applied on a database that is already up to date"
DESCRIPTION = (
    "Calls migrate.baseline(conn, directory). Use it when the schema was created outside\n"
    "the CLI, so `migrate` and `status` stop replaying history onto existing tables.\n"
    "Requires --yes because it writes database history."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_directory(parser)
    parser.add_argument("--to", default=None, metavar="TAG",
                        help="baseline only up to this migration tag/name (if migrate.baseline supports it)")
    parser.add_argument("--dry-run", action="store_true", help="show what would be marked")
    parser.add_argument("--yes", action="store_true", help="confirm writing history")
    parser.add_argument("--force", action="store_true", help="baseline even when history already exists")


def run(args, ctx) -> int:
    ctx.require_config()
    directory = common.migration_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    if not migrations:
        raise CliError("%s has no migration files to baseline" % directory,
                       hint="Generate them first: `bloodflow generate`.")
    database = common.open_db(ctx, args, read_only=args.dry_run)
    status = results.normalize_status(
        ctx.siblings.migrate.status(database.conn, str(directory)), "migrate.status()")
    already = [entry["name"] for entry in status["applied"]]
    if already and not args.force:
        raise ConfirmationError(
            "database already records %d migration(s)" % len(already),
            hint="Baseline is for untracked databases. Pass --force to add history anyway.",
        )
    selected = _select(migrations, args.to)
    payload = {
        "ok": True,
        "command": "baseline",
        "directory": str(directory),
        "connection": common.connection_payload(database),
        "files": len(migrations),
        "selected": [migration["name"] for migration in selected],
        "alreadyApplied": already,
        "existingTables": None,
        "dryRun": bool(args.dry_run),
        "result": None,
    }

    def render(document):
        lines = ["baseline %s" % document["connection"]["target"]]
        lines.append("  would mark %d migration(s) as applied without executing them:" % len(document["selected"]))
        for name in document["selected"][:20]:
            lines.append("    %s" % name)
        if document["alreadyApplied"]:
            lines.append("  history already present: %s" % ", ".join(document["alreadyApplied"][:10]))
        if document["existingTables"] is not None:
            lines.append("  tables in database now: %d" % document["existingTables"])
        if document["dryRun"]:
            lines.append("  dry run: nothing written")
        if document["result"] is not None:
            lines.append("  marked: %s" % document["result"])
        lines.append("  history rows are owned by the migrate scope; verify with `bloodflow status`")
        return lines

    if args.dry_run:
        payload["existingTables"] = _table_count(ctx, database)
        ctx.emit(payload, render)
        return 0
    if not args.yes:
        raise ConfirmationError(
            "baseline will write history for %d migration(s) to %s" % (len(selected), database.display),
            hint="Re-run with --yes (add --to %s to stop earlier)." % (selected[-1]["tag"]),
        )
    raw, dropped = call(ctx.siblings.migrate.baseline, database.conn, str(directory), to=selected[-1]["name"])
    if dropped:
        ctx.note("migrate.baseline() does not accept --to; the whole directory was baselined")
    normalized = results.normalize_baseline(raw, "migrate.baseline()")
    after = results.normalize_status(ctx.siblings.migrate.status(database.conn, str(directory)), "migrate.status()")
    payload["result"] = {"count": normalized["count"], "names": [entry["name"] for entry in normalized["marked"]],
                         "reported": normalized["reported"]}
    payload["remainingPending"] = [entry["name"] for entry in after["pending"]]
    payload["journalLatest"] = history.tag_of(migrations[-1]["tag"])
    ctx.emit(payload, render)
    return 0


def _select(migrations, to: str):
    if not to:
        return list(migrations)
    wanted = str(to)
    for position, migration in enumerate(migrations):
        if (migration["name"] == wanted or migration["stem"] == wanted or migration["tag"] == wanted
                or history.tag_of(migration["tag"]) == wanted.zfill(4)):
            return migrations[: position + 1]
    raise CliError("no migration matches %r" % wanted,
                   hint="Known: %s" % ", ".join(migration["name"] for migration in migrations[:10]))


def _table_count(ctx, database):
    try:
        raw = ctx.siblings.introspect.pull(database.conn)
    except Exception as exc:  # noqa: BLE001 - only used for a dry-run hint
        ctx.debug("introspect.pull() failed during baseline dry-run: %s" % exc)
        return None
    return len((raw or {}).get("tables", []) if isinstance(raw, dict) else [])
