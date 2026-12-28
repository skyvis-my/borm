"""`bloodflow drift` - compare a live database against the expected schema."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .. import history
from .. import planutil
from .. import schema as schema_module
from .. import sqltext
from ..db import open_database
from ..errors import CliError, EXIT_DRIFT, InvalidError
from . import common

NAME = "drift"
HELP = "Report differences between the database and the snapshots or migrations"
DESCRIPTION = (
    "Reads the live schema with introspect.pull(conn) and diffs it against:\n"
    "  snapshot  the newest meta/*_snapshot.json (default)\n"
    "  schema    the project schema files\n"
    "  replay    a scratch database built by executing the migration files in order\n"
    "Exit code 4 means drift was found."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_schema(parser)
    common.add_directory(parser)
    common.add_plan_args(parser)
    parser.add_argument("--against", default="snapshot", choices=("snapshot", "schema", "replay"),
                        help="expected state to compare with the database (default: snapshot)")
    parser.add_argument("--zero-on-drift", action="store_true", help="return 0 even when drift is found")


def run(args, ctx) -> int:
    ctx.require_config()
    database = common.open_db(ctx, args, read_only=True)
    actual, excluded = common.pull_schema(ctx, database)
    expected, origin = _expected(ctx, args)
    forward = common.plan(ctx, actual, expected, args, action="drift")
    backward = common.plan(ctx, expected, actual, args, action="drift")
    structural = schema_module.compare(actual, expected)
    drifted = bool(forward or backward)
    # Name-level split: "+ table x" in the report means the database is missing it.
    missing = structural["tables"]["added"]
    extra = structural["tables"]["removed"]
    payload = {
        "ok": not drifted or bool(args.zero_on_drift),
        "command": "drift",
        "connection": common.connection_payload(database),
        "against": args.against,
        "expectedOrigin": origin,
        "drift": drifted,
        "databaseTables": len(actual.get("tables", [])),
        "excluded": excluded,
        "expectedTables": len(expected.get("tables", [])),
        "missingInDatabase": missing,
        "extraInDatabase": extra,
        "repair": forward,
        "reverse": backward,
        "structural": schema_module.describe_compare(structural),
        "summary": {"missing": planutil.summary(forward), "extra": planutil.summary(backward)},
    }

    def render(document):
        lines = ["drift check %s vs %s" % (document["connection"]["target"], document["expectedOrigin"])]
        if document["excluded"]:
            lines.append("  excluded: %s (migration bookkeeping)" % ", ".join(document["excluded"]))
        if not document["drift"]:
            lines.append("  no drift: database matches the expected schema")
            return lines
        lines.append("  DRIFT FOUND")
        if document["missingInDatabase"]:
            lines.append("  missing in database: %s" % ", ".join(document["missingInDatabase"]))
        if document["extraInDatabase"]:
            lines.append("  extra in database: %s" % ", ".join(document["extraInDatabase"]))
        for label, steps in (("repair (database -> expected)", document["repair"]),
                             ("reverse (expected -> database)", document["reverse"])):
            lines.append("  %s: %d step(s)" % (label, len(steps)))
            lines.extend("    " + line for line in planutil.render_steps(steps))
        if document["structural"]:
            lines.append("  name level:")
            lines.extend("    " + item for item in document["structural"][:20])
        return lines

    ctx.emit(payload, render)
    if drifted and not args.zero_on_drift:
        return EXIT_DRIFT
    return 0


def pull(ctx, database) -> dict:
    """Live schema for replay comparisons, without the bookkeeping tables."""
    return common.pull_schema(ctx, database)[0]


def _expected(ctx, args):
    if args.against == "schema":
        return common.target_schema(ctx, args)[0], "project schema"
    if args.against == "replay":
        return _replay(ctx, args), "replayed migrations"
    latest = history.latest_snapshot(common.meta_dir(ctx, args))
    if not latest:
        raise CliError("no snapshot in %s to compare against" % common.meta_dir(ctx, args),
                       hint="Run `bloodflow generate`, or use --against schema|replay.")
    return ctx.snapshot_schema(latest), str(latest)


def _replay(ctx, args):
    dialect = ctx.config.dialect
    if dialect == "d1":
        raise CliError(
            "replay is not supported for d1",
            hint="D1 execution belongs to scopes 10 and 16. Use --against snapshot or schema.",
        )
    directory = common.migration_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    if not migrations:
        raise InvalidError("%s has no migration files" % directory)
    if dialect == "sqlite":
        with tempfile.TemporaryDirectory(prefix="bloodflow-drift-") as scratch:
            scratch_db = open_database(dialect="sqlite", url=str(Path(scratch) / "replay.sqlite"))
            try:
                _apply_all(migrations, scratch_db)
                return pull(ctx, scratch_db)
            finally:
                scratch_db.close()
    scratch_db = common.open_db(ctx, args)
    ctx.warn("replay executes the migration files against the configured database")
    _apply_all(migrations, scratch_db)
    return pull(ctx, scratch_db)


def _apply_all(migrations, database) -> None:
    for migration in migrations:
        result = database.execute_statements(migration["statements"])
        if result["failed"]:
            raise CliError(
                "replay of %s failed: %s" % (migration["name"], result["failed"]["error"]),
                hint="The migration set does not build a usable database from empty.",
            )
