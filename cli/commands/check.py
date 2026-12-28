"""`bloodflow check` - offline validation of config, schema, migrations and links."""

from __future__ import annotations

from .. import history
from .. import schema as schema_module
from .. import sqltext
from ..errors import EXIT_INVALID, SiblingUnavailableError
from . import common

NAME = "check"
HELP = "Validate config, schema files, migration metadata and sibling modules"
DESCRIPTION = (
    "Offline: no database connection is opened. Reports errors and warnings for the\n"
    "config document, schema shape, migration directory integrity and whether the\n"
    "sibling modules (snapshots, introspect, diff, migrate) expose the agreed interface."
)


def add_arguments(parser) -> None:
    common.add_schema(parser)
    common.add_directory(parser)
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    parser.add_argument("--pending", action="store_true", help="also fail when the schema is ahead of the snapshots")


def run(args, ctx) -> int:
    findings = []
    config = ctx.config
    findings.extend(_issue(item["severity"], item["path"], item["message"]) for item in config.issues())

    dialect = ""
    if config.exists:
        try:
            dialect = ctx.dialect()
        except Exception as exc:  # noqa: BLE001 - collect instead of aborting
            findings.append(_issue("error", str(config.path), str(exc)))

    schema_summary = None
    if config.exists:
        try:
            paths = schema_module.expand_paths(config.root, args.schema or config.schema_entries)
        except Exception as exc:  # noqa: BLE001 - check reports instead of aborting
            findings.append(_issue("error", str(config.root), str(exc)))
            paths = []
        if not paths:
            findings.append(_issue("error", str(config.root), "no schema files found"))
        for path in paths:
            try:
                raw = schema_module.load_file(path)
            except Exception as exc:  # noqa: BLE001 - the message repeats the path
                findings.append(_issue("error", str(path), _without_path(str(exc), str(path))))
                continue
            for item in schema_module.iter_issues(raw, str(path)):
                findings.append(_issue(item.severity, item.path, item.message))
            if dialect:
                part_dialect = raw.get("dialect") if isinstance(raw, dict) else None
                if part_dialect:
                    try:
                        if schema_module.normalize_dialect(part_dialect, str(path)) != dialect:
                            findings.append(_issue("error", str(path),
                                                   "dialect %r != config dialect %r" % (part_dialect, dialect)))
                    except Exception as exc:  # noqa: BLE001
                        findings.append(_issue("error", str(path), str(exc)))
        try:
            schema_summary = schema_module.summarize(ctx.target_schema(paths=args.schema, dialect=dialect))
        except SiblingUnavailableError:
            pass
        except Exception as exc:  # noqa: BLE001
            findings.append(_issue("error", str(config.root), "schema merge failed: %s" % exc))

    directory = common.migration_dir(ctx, args)
    meta = common.meta_dir(ctx, args)
    if config.exists:
        for item in history.integrity(directory, meta, dialect=dialect):
            findings.append(_issue(item["severity"], item["path"], item["message"]))

    siblings = ctx.siblings.report()
    for name, info in siblings.items():
        if not info["available"]:
            findings.append(_issue("warning", name, "%s unavailable: %s" % (name, info["error"])))

    pending_changes = None
    if config.exists and schema_summary:
        pending_changes = _pending_changes(ctx, args, dialect, findings)

    errors = [item for item in findings if item["severity"] == "error"]
    warnings = [item for item in findings if item["severity"] == "warning"]
    failed = bool(errors) or (args.strict and bool(warnings)) or (args.pending and pending_changes)
    payload = {
        "ok": not failed,
        "command": "check",
        "config": str(config.path) if config.path else None,
        "root": str(config.root),
        "dialect": dialect or None,
        "schema": schema_summary,
        "migrations": history.reconcile(directory, meta) if config.exists else None,
        "pendingChanges": pending_changes,
        "siblings": siblings,
        "counts": {"errors": len(errors), "warnings": len(warnings)},
        "findings": findings,
        "strict": bool(args.strict),
    }
    ctx.emit(payload, _render(payload))
    return EXIT_INVALID if failed else 0


def _pending_changes(ctx, args, dialect, findings):
    """Is the project schema ahead of the newest snapshot?"""
    try:
        target = ctx.target_schema(paths=args.schema, dialect=dialect)
    except Exception as exc:  # noqa: BLE001 - already reported above
        ctx.debug("pending check skipped: %s" % exc)
        return None
    latest = history.latest_snapshot(common.meta_dir(ctx, args))
    if not latest:
        return {"snapshot": None, "changed": bool(target.get("tables")),
                "detail": "no snapshot yet; the first generate will create one"}
    try:
        base = ctx.snapshot_schema(latest)
    except Exception as exc:  # noqa: BLE001
        findings.append(_issue("warning", str(latest), "snapshot could not be read: %s" % exc))
        return None
    try:
        steps = common.plan(ctx, base, target, args, action="check")
    except SiblingUnavailableError:
        same = schema_module.fingerprint(base) == schema_module.fingerprint(target)
        return {"snapshot": str(latest), "changed": not same,
                "detail": "compared fingerprints because diff is unavailable"}
    return {"snapshot": str(latest), "changed": bool(steps), "steps": len(steps)}


def _render(payload):
    def render(document):
        lines = ["check %s" % (document["config"] or "no config")]
        if document["schema"]:
            summary = document["schema"]
            lines.append("  schema: %d table(s), %d column(s), %d index(es), %d fk(s) [%s]"
                         % (summary["tables"], summary["columns"], summary["indexes"], summary["foreignKeys"],
                            summary["dialect"]))
        if document["migrations"]:
            migrations = document["migrations"]
            lines.append("  migrations: %d file(s), %d journal entries, %d snapshot(s)"
                         % (migrations["files"], migrations["journalEntries"], migrations["snapshots"]))
        unavailable = sorted(name for name, info in document["siblings"].items() if not info["available"])
        lines.append("  siblings: %s" % ("all available" if not unavailable else "missing " + ", ".join(unavailable)))
        if document["pendingChanges"] is not None:
            lines.append("  schema vs latest snapshot: %s"
                         % ("changes pending" if document["pendingChanges"]["changed"] else "in sync"))
        counts = document["counts"]
        lines.append("  findings: %d error(s), %d warning(s)" % (counts["errors"], counts["warnings"]))
        for item in document["findings"][:25]:
            lines.append("    [%s] %s: %s" % (item["severity"], item["path"], item["message"]))
        if len(document["findings"]) > 25:
            lines.append("    ... %d more" % (len(document["findings"]) - 25))
        lines.append("  %s" % ("FAILED" if not document["ok"] else "ok"))
        return lines

    return render


def _without_path(message: str, path: str) -> str:
    """Drop a duplicated "<path>: " prefix so a finding reads as one sentence."""
    prefix = "%s: " % path
    return message[len(prefix):] if message.startswith(prefix) else message


def _issue(severity: str, path, message: str) -> dict:
    return {"severity": severity, "path": str(path), "message": message}
