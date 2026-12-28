"""`bloodflow generate` - turn schema changes into migration files and snapshots."""

from __future__ import annotations

from .. import history
from .. import planutil
from .. import sqltext
from ..errors import ConfirmationError, InvalidError
from . import common

NAME = "generate"
HELP = "Generate .sql migrations plus journal and snapshot entries"
DESCRIPTION = (
    "Compare the project schema against the latest snapshot (or --from) with diff.plan()\n"
    "and write a new numbered migration file, meta/<n>_snapshot.json and a journal entry.\n"
    "Nothing is executed against a database."
)


def add_arguments(parser) -> None:
    common.add_schema(parser)
    common.add_plan_args(parser)
    common.add_directory(parser)
    common.add_destructive(parser)
    parser.add_argument("--from", dest="base", default=None, metavar="PATH",
                        help="base schema/snapshot (default: latest snapshot, else an empty schema)")
    parser.add_argument("--name", default="", help="migration name, e.g. add_orders")
    parser.add_argument("--no-breakpoints", action="store_true", help="omit --> statement-breakpoint markers")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without writing files")


def run(args, ctx) -> int:
    ctx.require_config()
    dialect = ctx.dialect()
    migrations_dir = common.migration_dir(ctx, args)
    meta = common.meta_dir(ctx, args)
    target, target_source = common.target_schema(ctx, args)
    base, base_source = common.base_schema(ctx, args, allow_empty=True)

    steps = common.plan(ctx, base, target, args, action="generate")
    stats = planutil.summary(steps)
    existing = sqltext.read_sql_files(migrations_dir)
    journal = history.read_journal(meta)
    tags = [migration["stem"] for migration in existing]
    tags += [entry.get("tag", "") for entry in journal.get("entries", []) if entry.get("tag")]
    tag = "%s_%s" % (sqltext.next_tag(tags), sqltext.slugify(args.name, "migration"))
    index = len(journal.get("entries", []))
    snapshot_name = "%s_snapshot.json" % tag.split("_")[0]
    payload = {
        "ok": True,
        "command": "generate",
        "dialect": dialect,
        "base": base_source,
        "target": target_source,
        "directory": str(migrations_dir),
        "tag": tag,
        "changed": bool(steps),
        "summary": stats,
        "steps": steps,
        "files": {
            "sql": str(migrations_dir / ("%s.sql" % tag)),
            "snapshot": str(meta / snapshot_name),
            "journal": str(meta / sqltext.JOURNAL_NAME),
        },
        "dryRun": bool(args.dry_run),
    }

    def render(document):
        lines = ["generate %s" % document["tag"]]
        lines.append("  base:   %s" % document["base"])
        lines.append("  target: %s" % document["target"])
        if not document["changed"]:
            lines.append("  no schema changes; nothing to write")
            return lines
        lines.extend(planutil.render_summary(document["steps"], "plan"))
        lines.append("  writes: %s" % document["files"]["sql"])
        lines.append("          %s" % document["files"]["snapshot"])
        if args.dry_run:
            lines.extend("  " + line for line in planutil.render_steps(document["steps"]))
        if document.get("next"):
            lines.append("  next:   %s" % document["next"])
        return lines

    if not steps:
        ctx.emit(payload, render)
        return 0

    if args.fail_on_destructive and stats["destructive"]:
        raise ConfirmationError(
            "%d destructive change(s) in %s; refusing to write a migration with --fail-on-destructive"
            % (stats["destructive"], tag),
            hint="Review `bloodflow plan`, then re-run without --fail-on-destructive.",
        )

    if args.dry_run:
        ctx.emit(payload, render)
        return 0

    header = [
        "bloodflow migration %s" % tag,
        "dialect: %s" % dialect,
    ]
    if stats["destructive"]:
        header.append("contains %d destructive statement(s) - review before applying" % stats["destructive"])
    snapshot_text = _snapshot_text(ctx, target)
    sql_path = migrations_dir / ("%s.sql" % tag)
    snapshot_path = meta / snapshot_name
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    sqltext.write_sql(sql_path, steps, breakpoints=not args.no_breakpoints, header=header)
    snapshot_path.write_text(snapshot_text, encoding="utf-8")

    text = sql_path.read_text(encoding="utf-8")
    migration = {
        "name": sql_path.name,
        "stem": sql_path.stem,
        "tag": tag,
        "path": str(sql_path),
        "sql": text,
        "checksum": sqltext.checksum(text),
        "statements": planutil.statements(steps),
        "bytes": sql_path.stat().st_size,
        "index": index,
    }
    entry = history.new_entry(index, tag, dialect=dialect, breakpoints=not args.no_breakpoints,
                              checksum_value=migration["checksum"])
    history.add_entry(meta, entry, dialect=dialect)
    history.record_checksums(meta, existing + [migration])

    payload["written"] = {"sql": str(sql_path), "snapshot": str(snapshot_path),
                          "journal": str(meta / sqltext.JOURNAL_NAME), "checksum": migration["checksum"]}
    payload["journal"] = history.read_journal(meta)
    payload["next"] = "bloodflow migrate"
    ctx.emit(payload, render)
    return 0


def _snapshot_text(ctx, target: dict) -> str:
    dumps = ctx.siblings.snapshots.dumps
    rendered = dumps(target)
    if isinstance(rendered, (bytes, bytearray)):
        rendered = rendered.decode("utf-8")
    if not isinstance(rendered, str):
        raise InvalidError("snapshots.dumps() returned %s, expected str" % type(rendered).__name__)
    return rendered if rendered.endswith("\n") else rendered + "\n"
