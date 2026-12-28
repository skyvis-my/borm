"""`bloodflow init` - scaffold a project the other commands can operate on."""

from __future__ import annotations

from pathlib import Path

from .. import config as config_module
from .. import schema as schema_module
from .. import sqltext
from ..errors import ConfirmationError

NAME = "init"
HELP = "Create bloodflow.json plus schema and migration directories"
DESCRIPTION = (
    "Write a bloodflow.json, an example schema file and the migrations/meta layout.\n"
    "Existing files are never overwritten without --force."
)

_EXAMPLE_TYPES = {
    "sqlite": {"id": "text", "email": "text", "name": "text", "total": "numeric", "createdAt": "text"},
    "postgresql": {"id": "text", "email": "text", "name": "text", "total": "numeric",
                   "createdAt": "timestamp with time zone"},
}


def add_arguments(parser) -> None:
    parser.add_argument("--dir", default=None, metavar="DIR", help="project directory (default: current)")
    parser.add_argument("--dialect", default="sqlite", help="sqlite, postgresql or d1 (default: sqlite)")
    parser.add_argument("--db-url", dest="db_url", default=None, help="connection URL to record in the config")
    parser.add_argument("--name", dest="project_name", default="", help="project name for the config")
    parser.add_argument("--schema-dir", default="schema", help="schema directory (default: schema)")
    parser.add_argument("-d", "--directory", "--migrations", dest="directory", default="migrations",
                        help="migration directory (default: migrations)")
    parser.add_argument("--no-example", action="store_true", help="skip the example schema file")
    parser.add_argument("--force", action="store_true", help="overwrite bloodflow.json if it exists")
    parser.add_argument("--dry-run", action="store_true", help="report what would be written")


def example_schema(dialect: str) -> dict:
    types = _EXAMPLE_TYPES.get(dialect, _EXAMPLE_TYPES["sqlite"])
    return {
        "dialect": dialect,
        "tables": [
            {
                "name": "users",
                "columns": [
                    {"name": "id", "type": types["id"], "nullable": False},
                    {"name": "email", "type": types["email"], "nullable": False},
                    {"name": "name", "type": types["name"], "nullable": True, "default": None},
                    {"name": "createdAt", "type": types["createdAt"], "nullable": False, "default": "CURRENT_TIMESTAMP"},
                ],
                "primaryKey": ["id"],
                "indexes": [{"name": "users_email_unique", "columns": ["email"], "unique": True}],
                "foreignKeys": [],
            },
            {
                "name": "orders",
                "columns": [
                    {"name": "id", "type": types["id"], "nullable": False},
                    {"name": "userId", "type": types["id"], "nullable": False},
                    {"name": "total", "type": types["total"], "nullable": False, "default": 0},
                ],
                "primaryKey": ["id"],
                "indexes": [{"name": "orders_user_idx", "columns": ["userId"]}],
                "foreignKeys": [
                    {"name": "orders_user_fk", "columns": ["userId"], "references":
                        {"table": "users", "columns": ["id"]}, "onDelete": "cascade"}
                ],
            },
        ],
    }


def run(args, ctx) -> int:
    root = Path(args.dir).resolve() if args.dir else Path(ctx.cwd).resolve()
    dialect = schema_module.normalize_dialect(args.dialect or "sqlite", "--dialect")
    config_target = root / config_module.DEFAULT_FILENAMES[0]
    schema_file = root / args.schema_dir / "0001_core.json"
    migrations_dir = root / args.directory
    meta_dir = migrations_dir / "meta"

    if args.dry_run:
        payload = {
            "ok": True,
            "command": "init",
            "dryRun": True,
            "root": str(root),
            "dialect": dialect,
            "wouldWrite": [str(config_target)] + ([str(schema_file)] if not args.no_example else [])
            + [str(migrations_dir) + "/", str(meta_dir) + "/"],
            "created": [],
            "skipped": [],
        }
        ctx.emit(payload, _lines(payload))
        return 0

    if config_target.exists() and not args.force:
        raise ConfirmationError(
            "%s already exists" % config_target,
            hint="Re-run with --force to replace the config, or edit it directly. Other files are left untouched.",
        )

    created, skipped = [], []
    document = config_module.default_document(
        dialect=dialect,
        db_url=args.db_url or "",
        migrations_dir=args.directory,
        schema_entries=[args.schema_dir],
        project_name=args.project_name or root.name,
    )
    sqltext.write_json(config_target, document)
    created.append(str(config_target))

    if not args.no_example and not schema_file.exists():
        sqltext.write_json(schema_file, example_schema(dialect))
        created.append(str(schema_file))
    elif schema_file.exists():
        skipped.append(str(schema_file))

    for directory in (migrations_dir, meta_dir):
        directory.mkdir(parents=True, exist_ok=True)
    journal = meta_dir / sqltext.JOURNAL_NAME
    if not journal.exists():
        sqltext.write_json(journal, {"version": str(7), "dialect": dialect, "entries": []})
        created.append(str(journal))
    else:
        skipped.append(str(journal))
    stamp = meta_dir / "README"
    if not stamp.exists():
        stamp.write_text(
            "Generated by `bloodflow init`.\n"
            "*.sql migrations are ordered by file name; meta/_journal.json and\n"
            "meta/NNNN_snapshot.json are written by `bloodflow generate`.\n"
            "Applied history lives in the database and is owned by the migrate scope.\n",
            encoding="utf-8",
        )
        created.append(str(stamp))
    else:
        skipped.append(str(stamp))

    payload = {
        "ok": True,
        "command": "init",
        "root": str(root),
        "config": str(config_target),
        "dialect": dialect,
        "schemaFile": str(schema_file) if schema_file.exists() else None,
        "migrationsDir": str(migrations_dir),
        "metaDir": str(meta_dir),
        "created": created,
        "skipped": skipped,
        "next": ["bloodflow generate", "bloodflow migrate --db-url %s" % (args.db_url or "dev.db")],
    }
    ctx.emit(payload, _lines(payload))
    return 0


def _lines(payload: dict) -> list:
    lines = ["initialized %s (%s)" % (payload["root"], payload["dialect"])]
    for path in payload["created"]:
        lines.append("  created %s" % path)
    for path in payload["skipped"]:
        lines.append("  kept    %s" % path)
    for step in payload.get("next", []):
        lines.append("  next:   %s" % step)
    return lines
