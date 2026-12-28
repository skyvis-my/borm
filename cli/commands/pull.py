"""`bloodflow pull` - introspect a live database into a schema file."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from .. import schema as schema_module
from .. import sqltext
from ..errors import InvalidError
from . import common

NAME = "pull"
HELP = "Pull the database schema into a schema/snapshot file"
DESCRIPTION = (
    "Calls introspect.pull(conn) on the configured database, normalizes the result to\n"
    "the canonical schema shape and writes it out. Existing files need --force."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    parser.add_argument("-o", "--out", default=None, metavar="FILE", help="schema file to write")
    parser.add_argument("--snapshot-out", default=None, metavar="FILE", help="also write a snapshot via snapshots.dumps")
    parser.add_argument("--print", dest="print_only", action="store_true", help="do not write files")
    parser.add_argument("--include", action="append", default=[], metavar="GLOB", help="only these tables (repeatable)")
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip these tables (repeatable)")
    parser.add_argument("--compare", action="store_true", help="also diff against the project schema")
    parser.add_argument("--force", action="store_true", help="overwrite an existing output file")
    parser.add_argument("--with-history-table", action="store_true",
                        help="keep the migration history table in the pulled schema")


def run(args, ctx) -> int:
    ctx.require_config()
    database = common.open_db(ctx, args, read_only=True)
    pulled, excluded = common.pull_schema(ctx, database, include_bookkeeping=args.with_history_table)
    kept, filtered = filter_tables(pulled, args.include, args.exclude)
    summary = schema_module.summarize(kept)
    default_out = common.resolve(ctx, args.out) if args.out else _default_output(ctx, kept["dialect"])
    payload = {
        "ok": True,
        "command": "pull",
        "connection": common.connection_payload(database),
        "dialect": kept["dialect"],
        "summary": summary,
        "filtered": filtered,
        "excluded": excluded,
        "out": None if args.print_only else str(default_out),
        "schema": kept,
    }
    if args.compare:
        try:
            project = ctx.target_schema()
        except Exception as exc:  # noqa: BLE001 - comparison is optional
            ctx.warn("project schema unavailable for comparison: %s" % exc)
            project = None
        if project is not None:
            comparison = schema_module.compare(kept, project)
            payload["comparison"] = {
                "matchesProject": not schema_module.has_changes(comparison),
                "changes": schema_module.describe_compare(comparison),
            }
    if not args.print_only:
        target = Path(default_out)
        if target.exists() and not args.force:
            raise InvalidError("%s already exists" % target, hint="Pass --force to overwrite, or --print to preview.")
        target.parent.mkdir(parents=True, exist_ok=True)
        sqltext.write_json(target, kept)
        if args.snapshot_out:
            snapshot_path = common.resolve(ctx, args.snapshot_out)
            dumps = ctx.siblings.snapshots.dumps
            text = dumps(kept)
            if isinstance(text, (bytes, bytearray)):
                text = text.decode("utf-8")
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
            payload["snapshotOut"] = str(snapshot_path)

    def render(document):
        lines = ["pulled %d table(s), %d column(s) from %s"
                 % (document["summary"]["tables"], document["summary"]["columns"],
                    document["connection"]["target"])]
        if document["filtered"]:
            lines.append("filtered out: %s" % ", ".join(document["filtered"]))
        if document["excluded"]:
            lines.append("excluded: %s (migration bookkeeping)" % ", ".join(document["excluded"]))
        for table in document["schema"]["tables"][:40]:
            columns = ", ".join(column["name"] for column in table["columns"][:6])
            more = "" if len(table["columns"]) <= 6 else ", +%d" % (len(table["columns"]) - 6)
            lines.append("  %s(%s%s)" % (table["name"], columns, more))
        if document["out"]:
            lines.append("wrote %s" % document["out"])
        comparison = document.get("comparison")
        if comparison:
            lines.append("project match: %s" % ("yes" if comparison["matchesProject"] else "no"))
            lines.extend("  " + item for item in comparison["changes"][:20])
        return lines

    ctx.emit(payload, render)
    return 0


def filter_tables(kept: dict, include, exclude):
    names = [table["name"] for table in kept.get("tables", [])]
    dropped = []
    selected = []
    for name in names:
        if include and not any(fnmatch.fnmatch(name, pattern) for pattern in include):
            dropped.append(name)
            continue
        if exclude and any(fnmatch.fnmatch(name, pattern) for pattern in exclude):
            dropped.append(name)
            continue
        selected.append(name)
    tables = [table for table in kept["tables"] if table["name"] in set(selected)]
    return {"dialect": kept["dialect"], "tables": tables}, dropped


def _default_output(ctx, dialect: str) -> Path:
    entries = ctx.config.schema_entries
    first = Path(str(entries[0])) if entries else Path("schema")
    if not first.is_absolute():
        first = ctx.config.root / first
    if first.is_dir() or str(entries[0]).endswith("/") or first.suffix == "":
        return first / ("introspected.%s.json" % dialect)
    return first.with_name("%s.introspected.json" % first.stem)
