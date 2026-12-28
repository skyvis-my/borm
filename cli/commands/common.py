"""Argument and helper plumbing shared by the commands."""

from __future__ import annotations

from pathlib import Path

from .. import db as db_module
from .. import history
from .. import planutil
from .. import schema as schema_module
from ..errors import InvalidError, SiblingUnavailableError
from ..siblings import call


def add_schema(parser) -> None:
    parser.add_argument(
        "-s", "--schema", action="append", dest="schema", metavar="PATH",
        help="schema or snapshot file/directory (repeatable); defaults to the config \"schema\" paths",
    )


def add_db(parser) -> None:
    parser.add_argument("--db-url", dest="db_url", default=None,
                        help="connection URL (sqlite path or postgresql://...); overrides config \"db\"/dbEnv")
    parser.add_argument("--dialect", dest="dialect", default=None,
                        help="override the configured dialect (sqlite, postgresql, d1)")


def add_directory(parser) -> None:
    parser.add_argument("-d", "--directory", "--migrations", dest="directory", default=None, metavar="DIR",
                        help="migration directory; defaults to the config \"out\" path")


def add_plan_args(parser) -> None:
    parser.add_argument("--rename", action="append", dest="renames_pairs", metavar="OLD:NEW",
                        help="declare a rename so diff keeps data instead of drop+add (repeatable)")
    parser.add_argument("--renames", dest="renames_file", default=None, metavar="FILE",
                        help="rename map file for diff.plan()")


def add_destructive(parser) -> None:
    parser.add_argument("--allow-destructive", action="store_true", default=None,
                        help="permit steps diff.plan() marks destructive")
    parser.add_argument("--fail-on-destructive", action="store_true",
                        help="exit non-zero when the plan contains destructive changes")


def add_source_targets(parser) -> None:
    parser.add_argument("--from", dest="base", default=None, metavar="PATH",
                        help="starting schema/snapshot (default: latest snapshot, or an empty schema)")
    parser.add_argument("--to", dest="target", default=None, metavar="PATH",
                        help="ending schema/snapshot (default: the project schema)")


def allow_destructive(ctx, args) -> bool:
    value = getattr(args, "allow_destructive", None)
    if value is None:
        return bool(ctx.config.allow_destructive)
    return bool(value)


def migration_dir(ctx, args) -> Path:
    directory = getattr(args, "directory", None)
    if directory:
        path = Path(directory)
        return path if path.is_absolute() else ctx.config.root / path
    return ctx.config.migrations_dir


def meta_dir(ctx, args) -> Path:
    """Journal/snapshot directory: config `meta`, or `<dir>/meta` for an override."""
    directory = migration_dir(ctx, args)
    if directory == ctx.config.migrations_dir:
        return ctx.config.meta_dir
    return directory / "meta"


def target_schema(ctx, args):
    explicit = getattr(args, "target", None)
    paths = getattr(args, "schema", None)
    dialect = getattr(args, "dialect", None) or ctx.config.dialect
    if explicit:
        return ctx.read_schema(explicit, "--to")[0], explicit
    merged = ctx.target_schema(paths=paths, dialect=dialect)
    return merged, ", ".join(paths or ctx.config.schema_entries)


def base_schema(ctx, args, allow_empty: bool = True):
    explicit = getattr(args, "base", None)
    if explicit:
        return ctx.read_schema(explicit, "--from")[0], explicit
    latest = history.latest_snapshot(meta_dir(ctx, args))
    if latest:
        return ctx.snapshot_schema(latest), str(latest)
    if allow_empty:
        return schema_module.empty(ctx.config.dialect or "sqlite"), "empty schema"
    raise InvalidError("no snapshot found in %s" % ctx.config.meta_dir,
                       hint="Run `bloodflow generate` first, or pass --from.")


def resolve(ctx, value) -> Path:
    """Project-relative path resolution for file arguments coming from argv."""
    path = Path(str(value))
    return path if path.is_absolute() else ctx.config.root / path


def pull_schema(ctx, database, include_bookkeeping: bool = False):
    """Read a live database through `introspect.pull()` into the canonical shape.

    Returns `(schema, excluded)`. Bookkeeping tables (the migration history table) are
    dropped unless asked for: they are scope-14 state, not user schema, and comparing them
    would make every online command report drift.
    """
    raw = ctx.siblings.introspect.pull(database.conn)
    if raw is None:
        raise InvalidError("introspect.pull() returned nothing")
    schema = schema_module.normalize(schema_module.unwrap_snapshot(raw, "introspect.pull()"), "introspect.pull()")
    if include_bookkeeping:
        return schema, []
    drop = set(ctx.config.live_ignore_tables())
    excluded = [table["name"] for table in schema.get("tables", []) if table["name"] in drop]
    if not excluded:
        return schema, []
    kept = {"dialect": schema["dialect"],
            "tables": [table for table in schema["tables"] if table["name"] not in drop]}
    return kept, excluded


def declared_renames(ctx, args):
    """The `renames` argument for these flags, or None when nothing was declared."""
    renames_file = getattr(args, "renames_file", None)
    return planutil.parse_renames(getattr(args, "renames_pairs", None),
                                  str(resolve(ctx, renames_file)) if renames_file else None)


def plan(ctx, before, after, args, action: str = "plan", renames=None):
    if renames is None:
        renames = declared_renames(ctx, args)
    try:
        diff_module = ctx.siblings.diff
    except SiblingUnavailableError as exc:
        raise SiblingUnavailableError("cannot %s schema changes: %s" % (action, exc.message), hint=exc.hint) from exc
    raw, dropped = call(diff_module.plan, before, after, renames=renames)
    if dropped:
        ctx.note("diff.plan() does not accept %s; rename hints were ignored" % ", ".join(sorted(dropped)))
    return planutil.normalize_plan(raw, "diff.plan()")


def missing_db_target(ctx, args):
    """Path of a configured SQLite file that does not exist yet, else None."""
    url = ctx.config.db_url(getattr(args, "db_url", None))
    if not url:
        return None
    try:
        parsed = db_module.parse_url(url)
    except db_module.DatabaseError:
        return None
    if parsed["driver"] != "sqlite" or parsed.get("memory"):
        return None
    path = Path(parsed["path"])
    if not path.is_absolute():
        path = ctx.config.root / path
    return None if path.exists() else path


def absent_connection(path) -> dict:
    """Connection report for a database that is not there yet, shaped like Database.describe()."""
    return {"driver": "sqlite", "dialect": "sqlite", "target": str(path), "readOnly": True, "exists": False,
            "server": None}


def open_db(ctx, args, read_only: bool = False):
    return ctx.open(url=getattr(args, "db_url", None), read_only=read_only,
                    dialect=getattr(args, "dialect", None))


def connection_payload(database) -> dict:
    return database.describe()
