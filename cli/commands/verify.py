"""`bloodflow verify` - replay the migrations and prove they build the schema."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .. import history
from .. import results
from .. import schema as schema_module
from .. import sqltext
from ..db import open_database
from ..errors import EXIT_INVALID
from . import common

NAME = "verify"
HELP = "Replay migrations into a scratch database and prove they match the schema"
DESCRIPTION = (
    "Runs the acceptance loop offline: directory integrity, snapshot coverage, a full\n"
    "replay through migrate.apply(), recorded-history reconciliation, a second replay for\n"
    "idempotence, then introspect.pull() plus diff.plan() in both directions against the\n"
    "project schema. SQLite replays into a temporary file. D1 is skipped rather than\n"
    "approximated by SQLite; PostgreSQL needs --scratch-url pointing at an empty database."
)


def add_arguments(parser) -> None:
    common.add_db(parser)
    common.add_schema(parser)
    common.add_directory(parser)
    common.add_plan_args(parser)
    parser.add_argument("--scratch-url", default=None, metavar="URL",
                        help="empty database to replay into (required for postgresql)")
    parser.add_argument("--live", action="store_true", help="also compare the configured database with the schema")
    parser.add_argument("--skip-replay", action="store_true", help="only validate files, snapshots and history")


def run(args, ctx) -> int:
    ctx.require_config()
    directory = common.migration_dir(ctx, args)
    meta = common.meta_dir(ctx, args)
    dialect = ctx.dialect()
    migrations = sqltext.read_sql_files(directory)
    checks = []

    issues = history.integrity(directory, meta, dialect=dialect)
    errors = [item for item in issues if item["severity"] == "error"]
    checks.append(_check("integrity", "fail" if errors else "pass",
                         "%d error(s), %d warning(s)" % (len(errors), len(issues) - len(errors)),
                         details=issues))

    target = None
    try:
        target = ctx.target_schema(paths=args.schema, dialect=dialect)
        checks.append(_check("schema", "pass", "%d table(s)" % len(target.get("tables", [])),
                             details=[{"message": item.message, "severity": item.severity, "path": item.path}
                                      for item in schema_module.iter_issues(target, "target")]))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("schema", "fail", str(exc)))

    snapshot_state = _check_snapshots(ctx, meta, checks)

    if not migrations:
        checks.append(_check("replay", "skip", "no migration files in %s" % directory))
    elif args.skip_replay:
        checks.append(_check("replay", "skip", "--skip-replay"))
    else:
        _run_replay(ctx, args, directory, dialect, migrations, target, checks)

    if args.live:
        _check_live(ctx, args, target, checks)

    failed = [check for check in checks if check["status"] == "fail"]
    skipped = [check for check in checks if check["status"] == "skip"]
    warned = [check for check in checks if check["status"] == "warn"]
    payload = {
        "ok": not failed,
        "command": "verify",
        "directory": str(directory),
        "dialect": dialect,
        "files": len(migrations),
        "snapshots": snapshot_state,
        "checks": checks,
        "counts": {"pass": sum(1 for c in checks if c["status"] == "pass"),
                   "fail": len(failed), "skip": len(skipped), "warn": len(warned)},
    }
    ctx.emit(payload, _render(payload))
    return EXIT_INVALID if failed else 0


def _render(payload):
    def render(document):
        lines = ["verify %s (%s)" % (document["directory"], document["dialect"])]
        for check in document["checks"]:
            lines.append("  [%s] %-12s %s" % (check["status"].upper(), check["name"], check["detail"]))
            lines.extend("      " + _detail_line(item) for item in (check.get("details") or [])[:5])
        counts = document["counts"]
        lines.append("  %d pass, %d fail, %d warn, %d skip"
                     % (counts["pass"], counts["fail"], counts.get("warn", 0), counts["skip"]))
        return lines

    return render


def _detail_line(item) -> str:
    """One readable line per finding: SQL stays flat, and carries its reason with it."""
    if not isinstance(item, dict):
        return str(item)
    if item.get("sql"):
        return "%s%s" % (sqltext.one_line(item["sql"], 96),
                         " (%s)" % item["reason"] if item.get("reason") else "")
    label = item.get("path") or item.get("name") or item.get("file") or ""
    message = item.get("message") or item.get("reason") or ""
    return "%s%s" % (("%s: " % label) if label else "", message)


def _check(name: str, status: str, detail: str, details=None) -> dict:
    return {"name": name, "status": status, "detail": detail, "details": details or []}


def _check_snapshots(ctx, meta, checks):
    entries = history.read_journal(meta).get("entries", [])
    files = history.snapshot_files(meta)
    missing, unreadable, rejected = [], [], []
    for entry in entries:
        tag = entry.get("tag") if isinstance(entry, dict) else None
        prefix = history.tag_of(tag or "")
        candidates = [path for path in files if history.snapshot_tag(path) == prefix]
        if not candidates:
            missing.append(tag or "<no tag>")
            continue
        try:
            ctx.snapshot_schema(candidates[0])
        except Exception as exc:  # noqa: BLE001
            unreadable.append("%s: %s" % (candidates[0].name, exc))
            continue
        if ctx.siblings.has("snapshots"):
            try:
                ctx.siblings.snapshots.load(str(candidates[0]))
            except Exception as exc:  # noqa: BLE001 - the CLI can read it, the snapshot scope cannot
                rejected.append("%s: snapshots.load() refused it (%s)" % (candidates[0].name, exc))
    status = "fail" if unreadable else ("warn" if (missing or rejected) else "pass")
    checks.append(_check("snapshots", status,
                         "%d journal entr(y)(ies), %d snapshot file(s), %d missing, %d unreadable, %d rejected"
                         % (len(entries), len(files), len(missing), len(unreadable), len(rejected)),
                         details=[{"message": item} for item in (missing + unreadable + rejected)]))
    return {"entries": len(entries), "files": len(files), "missing": missing, "unreadable": unreadable,
            "rejected": rejected}


def _run_replay(ctx, args, directory, dialect, migrations, target, checks):
    if dialect == "d1":
        checks.append(_check("replay", "skip",
                             "d1 has no local replay harness (scopes 10 and 16 own D1 execution)"))
        return
    if dialect not in ("sqlite", "postgresql"):
        checks.append(_check("replay", "skip", "no local replay harness for %s" % dialect))
        return
    if dialect == "postgresql" and not args.scratch_url:
        checks.append(_check("replay", "skip", "postgresql replay needs --scratch-url with an empty database"))
        return
    url = args.scratch_url if dialect == "postgresql" else None
    if url:
        try:
            database = open_database(dialect=dialect, url=url, root=str(ctx.root))
        except Exception as exc:  # noqa: BLE001 - an unreachable scratch database is a check, not a crash
            checks.append(_check("replay", "fail", "cannot open %s scratch database: %s" % (dialect, exc)))
            return
        try:
            _replay_into(ctx, args, directory, migrations, target, checks, database)
        finally:
            database.close()
        return
    with tempfile.TemporaryDirectory(prefix="bloodflow-verify-") as scratch:
        database = open_database(dialect="sqlite", url=str(Path(scratch) / "verify.sqlite"))
        try:
            _replay_into(ctx, args, directory, migrations, target, checks, database)
        finally:
            database.close()


def _replay_into(ctx, args, directory, migrations, target, checks, database):
    try:
        first = results.normalize_apply(ctx.siblings.migrate.apply(database.conn, str(directory)), "migrate.apply()")
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("replay", "fail", "migrate.apply() raised %s: %s" % (type(exc).__name__, exc)))
        return
    if first["error"]:
        checks.append(_check("replay", "fail", "migrate.apply() reported: %s" % first["error"]))
        checks.append(_check("history", "skip", "the scratch database is not in a state worth reading"))
        return
    checks.append(_check("replay", "pass",
                         "%d file(s) applied into a scratch %s database (%s)"
                         % (len(migrations), database.dialect, database.display)))

    try:
        status = results.normalize_status(ctx.siblings.migrate.status(database.conn, str(directory)),
                                          "migrate.status()")
    except Exception as exc:  # noqa: BLE001 - a broken history reader is a finding, not a crash
        checks.append(_check("history", "fail", "migrate.status() raised %s: %s" % (type(exc).__name__, exc)))
        pending = ["<unknown>"]
    else:
        pending = [entry["name"] for entry in status["pending"]]
        checks.append(_check("history", "pass" if not pending else "fail",
                             "%d applied, %d pending" % (len(status["applied"]), len(pending)),
                             details=[{"message": "still pending: %s" % name} for name in pending]))

    # Re-applying must be a no-op. A sibling that executes again - or blows up trying - is
    # exactly the non-idempotent migration set this check exists to catch.
    try:
        second = results.normalize_apply(ctx.siblings.migrate.apply(database.conn, str(directory)),
                                         "migrate.apply()")
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("idempotence", "fail", "second apply() raised %s: %s" % (type(exc).__name__, exc)))
    else:
        reapplied = second["count"] or 0
        checks.append(_check("idempotence", "pass" if reapplied == 0 else "fail",
                             "second apply() executed %d migration(s)" % reapplied))
    if pending:
        # The scratch database is missing migrations, so the comparison below would only
        # repeat the history check.
        checks.append(_check("schemaMatch", "skip", "skipped until the pending migrations are applied"))
        return

    if target is None:
        checks.append(_check("schemaMatch", "skip", "no target schema to compare"))
        return
    try:
        replayed, excluded = common.pull_schema(ctx, database)
        forward = common.plan(ctx, replayed, target, args, action="verify")
        backward = common.plan(ctx, target, replayed, args, action="verify")
    except Exception as exc:  # noqa: BLE001 - a sibling that cannot answer is a failed acceptance check
        checks.append(_check("schemaMatch", "fail", str(exc)))
        return
    structural = schema_module.describe_compare(schema_module.compare(replayed, target))
    matches = not forward and not backward
    checks.append(_check("schemaMatch", "pass" if matches else "fail",
                         "replayed %d table(s)%s vs schema %d table(s); %d statement(s) missing, %d extra"
                         % (len(replayed.get("tables", [])),
                            "" if not excluded else " (excluded %s)" % ", ".join(excluded),
                            len(target.get("tables", [])), len(forward), len(backward)),
                         details=[{"sql": step["sql"], "reason": step["reason"], "destructive": step["destructive"]}
                                  for step in (forward + backward)[:10]]
                         + [{"message": item} for item in structural[:10]]))


def _check_live(ctx, args, target, checks):
    if target is None:
        checks.append(_check("live", "skip", "no target schema"))
        return
    try:
        database = common.open_db(ctx, args, read_only=True)
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("live", "skip", str(exc)))
        return
    try:
        actual, excluded = common.pull_schema(ctx, database)
        steps = common.plan(ctx, actual, target, args, action="verify live")
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("live", "fail", "%s: %s" % (database.display, exc)))
        database.close()
        return
    checks.append(_check("live", "pass" if not steps else "fail",
                         "%s%s: %d step(s) to reach the schema"
                         % (database.display, " (excluded %s)" % ", ".join(excluded) if excluded else "",
                            len(steps)),
                         details=[{"sql": step["sql"], "reason": step["reason"]} for step in steps[:10]]))
    database.close()
