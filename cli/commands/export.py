"""`bloodflow export` - write the schema out as JSON, snapshot, SQL or docs."""

from __future__ import annotations

import json
from pathlib import Path

from .. import __version__
from .. import schema as schema_module
from .. import sqltext
from ..errors import InvalidError, UsageError
from ..text import human_bytes
from . import common

NAME = "export"
HELP = "Export the schema as json, snapshot, sql, markdown or a bundle"
DESCRIPTION = (
    "sql     DDL derived from diff.plan(empty schema -> project schema)\n"
    "snapshot  snapshots.dumps(project schema)\n"
    "json    the normalized project schema (no sibling modules needed)\n"
    "markdown table documentation\n"
    "all     write every artifact into a directory (--out DIR)"
)
FORMATS = ("sql", "snapshot", "json", "markdown", "all")


def add_arguments(parser) -> None:
    common.add_schema(parser)
    parser.add_argument("--format", default="json", choices=FORMATS, help="output format (default: json)")
    parser.add_argument("-o", "--out", default=None, metavar="PATH",
                        help="output file, or directory with --format all; stdout when omitted")
    parser.add_argument("--title", default="", help="document title for markdown")
    parser.add_argument("--force", action="store_true", help="overwrite an existing output")


def run(args, ctx) -> int:
    ctx.require_config()
    dialect = ctx.dialect()
    target = ctx.target_schema(paths=args.schema, dialect=dialect)
    summary = schema_module.summarize(target)
    title = args.title or ctx.config.project_name or "Bloodflow schema"

    if args.format == "all":
        return _export_all(ctx, args, target, dialect, summary, title)

    artifact = build(ctx, args.format, target, dialect, title)
    payload = {
        "ok": True,
        "command": "export",
        "format": args.format,
        "dialect": dialect,
        "summary": summary,
        "out": None,
        "bytes": len(artifact["text"].encode("utf-8")),
    }
    if args.out:
        path = _resolve(ctx, args.out)
        if path.exists() and not args.force:
            raise InvalidError("%s already exists" % path, hint="Pass --force to overwrite.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(artifact["text"], encoding="utf-8")
        payload["out"] = str(path)
        ctx.emit(payload, ["exported %s (%s) -> %s" % (artifact["name"], human_bytes(payload["bytes"]), path)])
        return 0
    if ctx.json_mode:
        payload["text"] = artifact["text"]
        ctx.emit(payload, None)
        return 0
    ctx.write(artifact["text"].rstrip("\n"))
    return 0


def build(ctx, fmt: str, target: dict, dialect: str, title: str) -> dict:
    if fmt == "json":
        return {"name": "schema.json", "text": json_text(target)}
    if fmt == "snapshot":
        dumps = ctx.siblings.snapshots.dumps
        rendered = dumps(target)
        if isinstance(rendered, (bytes, bytearray)):
            rendered = rendered.decode("utf-8")
        if not isinstance(rendered, str):
            raise InvalidError("snapshots.dumps() returned %s, expected str" % type(rendered).__name__)
        return {"name": "schema.snapshot.json", "text": rendered if rendered.endswith("\n") else rendered + "\n"}
    if fmt == "sql":
        steps = common.plan(ctx, schema_module.empty(dialect), target, None, action="export")
        header = ["bloodflow schema export", "dialect: %s" % dialect]
        return {"name": "schema.sql", "text": sqltext.render_sql(steps, breakpoints=True, header=header)}
    if fmt == "markdown":
        return {"name": "schema.md", "text": to_markdown(target, title)}
    raise UsageError("unknown export format %r" % fmt, hint="Choose one of: %s" % ", ".join(FORMATS))


def _export_all(ctx, args, target: dict, dialect: str, summary: dict, title: str) -> int:
    if not args.out:
        raise UsageError("--format all needs --out DIR")
    directory = _resolve(ctx, args.out)
    if any(directory.glob("*")) and not args.force:
        raise InvalidError("%s is not empty" % directory, hint="Pass --force to overwrite the bundle.")
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for fmt in ("json", "snapshot", "sql", "markdown"):
        try:
            artifact = build(ctx, fmt, target, dialect, title)
        except Exception as exc:  # noqa: BLE001 - report the skipped artifact
            ctx.warn("%s skipped: %s" % (fmt, exc))
            continue
        path = directory / artifact["name"]
        path.write_text(artifact["text"], encoding="utf-8")
        written.append(str(path))
    manifest = {"version": 1, "generator": "bloodflow-cli %s" % __version__, "dialect": dialect,
                "summary": summary, "files": [Path(path).name for path in written]}
    sqltext.write_json(directory / "manifest.json", manifest)
    written.append(str(directory / "manifest.json"))
    payload = {"ok": True, "command": "export", "format": "all", "directory": str(directory),
               "summary": summary, "written": written}
    ctx.emit(payload, ["exported %d file(s) to %s" % (len(written), directory)] +
             ["  %s" % path for path in written])
    return 0


def json_text(schema: dict) -> str:
    return json.dumps(schema, indent=2) + "\n"


def to_markdown(schema: dict, title: str) -> str:
    lines = ["# %s" % title, ""]
    summary = schema_module.summarize(schema)
    lines.append("Dialect `%s` - %d table(s), %d column(s), %d index(es), %d foreign key(s)."
                 % (summary["dialect"], summary["tables"], summary["columns"], summary["indexes"],
                    summary["foreignKeys"]))
    lines.append("")
    for table in schema.get("tables", []):
        lines.append("## %s" % table["name"])
        pk = set((table.get("primaryKey") or {}).get("columns", []))
        fk_columns = {column for key in table.get("foreignKeys", []) for column in key.get("columns", [])}
        lines.append("")
        lines.append("| column | type | null | default | keys |")
        lines.append("| --- | --- | --- | --- | --- |")
        for column in table.get("columns", []):
            keys = []
            if column["name"] in pk:
                keys.append("PK")
            if column["name"] in fk_columns:
                keys.append("FK")
            default = column.get("default")
            lines.append("| `%s` | `%s` | %s | %s | %s |" % (
                column["name"], column["type"], "yes" if column.get("nullable", True) else "no",
                "`%s`" % default if default is not None else "-", ", ".join(keys) or "-"))
        if table.get("indexes"):
            lines.append("")
            for index in table["indexes"]:
                flags = "unique" if index.get("unique") else "index"
                lines.append("- %s `%s` (%s)" % (flags, index["name"], ", ".join(index["columns"])))
        for key in table.get("foreignKeys", []):
            lines.append("- foreign key `%s`: (%s) -> %s(%s)%s%s" % (
                key["name"], ", ".join(key["columns"]), key["table"], ", ".join(key["foreignColumns"]),
                " on delete %s" % key["onDelete"] if key.get("onDelete") else "",
                " on update %s" % key["onUpdate"] if key.get("onUpdate") else ""))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _resolve(ctx, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ctx.config.root / path
