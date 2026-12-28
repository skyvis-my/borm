"""Test doubles for the sibling scope modules (PLAN.md scopes 12-15).

These are *isolated* mocks in the sense the brief asks for: they are injected as
module objects into `sys.modules` / `Siblings(modules=...)`, never installed into
the repository. They implement the agreed interface faithfully enough to drive
the CLI end to end against a real `sqlite3` database:

    snapshots.load(path) / snapshots.dumps(schema)
    introspect.pull(conn)          -> reads the real SQLite catalog
    diff.plan(before, after, renames=None)
    migrate.apply/status/baseline(conn, directory)
"""

from __future__ import annotations

import json
import re
import types
from pathlib import Path

from cli import schema as schema_module
from cli import sqltext

HISTORY_TABLE = "bloodflow_migrations"


def quote(name: str) -> str:
    return '"%s"' % str(name).replace('"', '""')


def make_schema(dialect: str = "sqlite", tables=None) -> dict:
    return {"dialect": dialect, "tables": list(tables or [])}


def make_table(name, columns=None, primary_key=None, indexes=None, foreign_keys=None) -> dict:
    return {
        "name": name,
        "columns": list(columns or []),
        "primaryKey": {"name": "", "columns": list(primary_key or [])},
        "indexes": list(indexes or []),
        "foreignKeys": list(foreign_keys or []),
    }


def column(name, type="text", nullable=True, default=None) -> dict:  # noqa: A002 - matches the schema key
    record = {"name": name, "type": type, "nullable": nullable}
    record["default"] = default
    return record


def core_schema(dialect: str = "sqlite", tables=None) -> dict:
    """The two-table example every command test starts from (users, orders)."""
    if tables is None:
        tables = [
            make_table("users",
                       columns=[column("id", "text", nullable=False), column("email", "text", nullable=False),
                                column("name", "text", nullable=True)],
                       primary_key=["id"],
                       indexes=[{"name": "users_email_unique", "columns": ["email"], "unique": True}]),
            make_table("orders",
                       columns=[column("id", "text", nullable=False), column("userId", "text", nullable=False),
                                column("total", "numeric", nullable=False, default=0)],
                       primary_key=["id"],
                       indexes=[{"name": "orders_user_idx", "columns": ["userId"]}],
                       foreign_keys=[{"name": "orders_user_fk", "columns": ["userId"], "table": "users",
                                     "foreignColumns": ["id"], "onDelete": "cascade"}]),
        ]
    return make_schema(dialect, tables)


def users_table(**overrides) -> dict:
    table = make_table("users",
                       columns=[column("id", "text", nullable=False), column("email", "text", nullable=False),
                                column("name", "text", nullable=True)],
                       primary_key=["id"],
                       indexes=[{"name": "users_email_unique", "columns": ["email"], "unique": True}])
    table.update(overrides)
    return table


def orders_table(**overrides) -> dict:
    table = make_table("orders",
                       columns=[column("id", "text", nullable=False), column("userId", "text", nullable=False),
                                column("total", "numeric", nullable=False, default=0)],
                       primary_key=["id"],
                       indexes=[{"name": "orders_user_idx", "columns": ["userId"]}],
                       foreign_keys=[{"name": "orders_user_fk", "columns": ["userId"], "table": "users",
                                     "foreignColumns": ["id"], "onDelete": "cascade"}])
    table.update(overrides)
    return table


# --------------------------------------------------------------------- diff
def _create_table_sql(table, dialect: str) -> str:
    parts = []
    for col in table["columns"]:
        piece = "%s %s" % (quote(col["name"]), col["type"])
        if not col.get("nullable", True):
            piece += " not null"
        if col.get("default") is not None:
            piece += " default %s" % _literal(col["default"])
        parts.append(piece)
    pk = (table.get("primaryKey") or {}).get("columns") or []
    if pk:
        parts.append("primary key (%s)" % ", ".join(quote(name) for name in pk))
    return "create table %s (\n  %s\n)" % (quote(table["name"]), ",\n  ".join(parts))


def _literal(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str) and value.lower() in ("now", "current_timestamp", "datetime('now')"):
        return "current_timestamp" if "now" in value.lower() else value
    return "'%s'" % str(value).replace("'", "''")


class FakeDiff:
    """Deterministic, deliberately simple diff.plan()."""

    def __init__(self, *, report_column_changes: bool = True, error: Exception = None):
        self.calls = []
        self.report_column_changes = report_column_changes
        self.error = error

    def plan(self, before, after, renames=None):
        self.calls.append({"before": before, "after": after, "renames": renames})
        if self.error:
            raise self.error
        steps = []
        dialect = (after or {}).get("dialect") or (before or {}).get("dialect") or "sqlite"
        left = {table["name"]: table for table in (before or {}).get("tables", [])}
        right = {table["name"]: table for table in (after or {}).get("tables", [])}
        removed, added = set(left) - set(right), set(right) - set(left)
        sources = list((renames or {}).get("sources", [])) if isinstance(renames, dict) else []
        targets = list((renames or {}).get("targets", [])) if isinstance(renames, dict) else []
        for source, target in zip(sources, targets):
            if target in added:
                added.discard(target)
                removed.discard(source)
                steps.append({"sql": "alter table %s rename to %s" % (quote(source), quote(target)),
                              "destructive": True, "reason": "rename table %s to %s" % (source, target)})
        for name in sorted(added):
            steps.append({"sql": _create_table_sql(right[name], dialect), "destructive": False,
                          "reason": "add table %s" % name})
            for index in right[name].get("indexes", []):
                steps.append({"sql": _create_index_sql(name, index), "destructive": False,
                              "reason": "add index %s" % index["name"]})
        for name in sorted(removed):
            steps.append({"sql": "drop table %s" % quote(name), "destructive": True,
                          "reason": "remove table %s" % name})
        for name in sorted(set(left) & set(right)):
            steps.extend(self._table_steps(left[name], right[name]))
        return steps

    def _table_steps(self, before, after):
        steps = []
        left = {col["name"]: col for col in before.get("columns", [])}
        right = {col["name"]: col for col in after.get("columns", [])}
        for name in sorted(set(right) - set(left)):
            col = right[name]
            piece = "%s %s" % (quote(col["name"]), col["type"])
            if not col.get("nullable", True):
                piece += " not null"
            if col.get("default") is not None:
                piece += " default %s" % _literal(col["default"])
            steps.append({"sql": "alter table %s add column %s" % (quote(after["name"]), piece),
                          "destructive": False, "reason": "add column %s.%s" % (after["name"], name)})
        for name in sorted(set(left) - set(right)):
            steps.append({"sql": "alter table %s drop column %s" % (quote(after["name"]), quote(name)),
                          "destructive": True, "reason": "drop column %s.%s" % (after["name"], name)})
        if self.report_column_changes:
            for name in sorted(set(left) & set(right)):
                if _shape(left[name]) != _shape(right[name]):
                    steps.append({"sql": "", "destructive": False,
                                  "reason": "column %s.%s changed; rebuild required" % (after["name"], name)})
        left_idx = {index["name"]: index for index in before.get("indexes", [])}
        right_idx = {index["name"]: index for index in after.get("indexes", [])}
        for name in sorted(set(right_idx) - set(left_idx)):
            steps.append({"sql": _create_index_sql(after["name"], right_idx[name]), "destructive": False,
                          "reason": "add index %s" % name})
        for name in sorted(set(left_idx) - set(right_idx)):
            steps.append({"sql": "drop index %s" % quote(name), "destructive": True, "reason": "remove index %s" % name})
        return steps


def _create_index_sql(table_name, index) -> str:
    return "create %sindex %s on %s (%s)" % (
        "unique " if index.get("unique") else "", quote(index["name"]), quote(table_name),
        ", ".join(quote(col) for col in index["columns"]))


def _shape(col) -> tuple:
    # A scope-13 diff has to compare defaults canonically: the schema file says 0, the
    # SQLite catalog says "0", a quoted literal says "'0'".
    return (str(col.get("type", "")).lower(), bool(col.get("nullable", True)), schema_module.default_key(col.get("default")))


# --------------------------------------------------------------- snapshots
class FakeSnapshots:
    """Round-trips through a Drizzle-flavoured snapshot envelope."""

    def __init__(self, *, envelope: bool = True, bad_json: bool = False):
        self.loads = []
        self.dumps_calls = []
        self.envelope = envelope
        self.bad_json = bad_json

    def load(self, path):
        self.loads.append(str(path))
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        if self.bad_json:
            raise ValueError("snapshot format unsupported")
        if isinstance(document, dict) and "data" in document:
            return document
        return document

    def dumps(self, schema):
        self.dumps_calls.append(schema)
        payload = {"tables": schema.get("tables", [])}
        if self.envelope:
            return json.dumps({"version": "7", "dialect": schema.get("dialect"), "id": "0001", "prevId": "0000",
                               "data": payload}, indent=2)
        return json.dumps({"dialect": schema.get("dialect"), "tables": schema.get("tables", [])}, indent=2)


# -------------------------------------------------------------- introspect
class FakeIntrospect:
    def __init__(self, *, fixed=None, error: Exception = None):
        self.calls = 0
        self.fixed = fixed
        self.error = error

    def pull(self, conn):
        self.calls += 1
        if self.error:
            raise self.error
        if self.fixed is not None:
            return json.loads(json.dumps(self.fixed))
        return pull_sqlite(conn)


def pull_sqlite(conn) -> dict:
    """Read the real SQLite catalog into the canonical schema shape."""
    names = [row[0] for row in conn.execute(
        "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name").fetchall()]
    tables = []
    for name in names:
        columns, primary_key = [], []
        for row in conn.execute("pragma table_info(%s)" % quote(name)).fetchall():
            # cid, name, type, notnull, dflt_value, pk
            columns.append({"name": row[1], "type": (row[2] or "text").lower(), "nullable": not row[3],
                            "default": row[4]})
            if row[5]:
                primary_key.append((row[5], row[1]))
        primary_key = [entry[1] for entry in sorted(primary_key)]
        indexes = []
        for row in conn.execute("pragma index_list(%s)" % quote(name)).fetchall():
            index_name, unique = row[1], bool(row[2])
            if index_name.startswith("sqlite_autoindex"):
                continue
            columns_in = [info[2] for info in conn.execute("pragma index_info(%s)" % quote(index_name)).fetchall()]
            indexes.append({"name": index_name, "columns": columns_in, "unique": unique})
        foreign_keys = {}
        for row in conn.execute("pragma foreign_key_list(%s)" % quote(name)).fetchall():
            # id, seq, table, from, to, on_update, on_delete, match
            key = foreign_keys.setdefault(row[0], {"name": "fk_%s_%s" % (name, row[0]), "columns": [],
                                                   "table": row[2], "foreignColumns": [], "seq": row[1]})
            key["columns"].append(row[3])
            key["foreignColumns"].append(row[4])
        merged = []
        for entry in sorted(foreign_keys.values(), key=lambda item: item["seq"]):
            entry.pop("seq", None)
            merged.append(entry)
        tables.append({"name": name, "columns": columns, "primaryKey": {"name": "", "columns": primary_key},
                       "indexes": indexes, "foreignKeys": merged})
    return {"dialect": "sqlite", "tables": tables}


# ------------------------------------------------------------------ migrate
def sql_files(directory) -> list:
    return sqltext.read_sql_files(directory)


class FakeMigrate:
    """Applied history in a real table, statements executed on the given conn."""

    def __init__(self, *, fail_on: str = None, history_table: str = HISTORY_TABLE, record: bool = True):
        self.apply_calls = []
        self.status_calls = []
        self.baseline_calls = []
        self.fail_on = fail_on
        self.history_table = history_table
        self.record = record

    def _ensure(self, conn):
        conn.execute("create table if not exists %s (name text primary key, checksum text, applied_at text "
                     "default current_timestamp)" % quote(self.history_table))

    def _done(self, conn):
        self._ensure(conn)
        return {row[0] for row in conn.execute("select name from %s" % quote(self.history_table)).fetchall()}

    def apply(self, conn, directory):
        self.apply_calls.append(str(directory))
        files = sql_files(directory)
        done = self._done(conn)
        applied = []
        for migration in files:
            if migration["name"] in done:
                continue
            if self.fail_on and re.search(self.fail_on, migration["sql"], re.IGNORECASE):
                raise RuntimeError("forced failure on %s" % migration["name"])
            conn.execute("begin")
            try:
                for statement in migration["statements"]:
                    conn.execute(statement)
                if self.record:
                    conn.execute("insert into %s (name, checksum) values (?, ?)" % quote(self.history_table),
                                 (migration["name"], migration["checksum"]))
                conn.execute("commit")
            except Exception:
                conn.execute("rollback")
                raise
            applied.append({"name": migration["name"], "checksum": migration["checksum"]})
            done.add(migration["name"])
        return {"applied": applied, "count": len(applied)}

    def _recorded(self, conn):
        """History rows, without creating anything: status runs on read-only connections."""
        try:
            return {row[0]: row[1] for row in conn.execute(
                "select name, checksum from %s" % quote(self.history_table)).fetchall()}
        except Exception:  # noqa: BLE001 - no history table yet
            return {}

    def status(self, conn, directory):
        self.status_calls.append(str(directory))
        files = sql_files(directory)
        rows = self._recorded(conn)
        applied = [{"name": migration["name"], "checksum": rows[migration["name"]]}
                   for migration in files if migration["name"] in rows]
        # History rows whose file is gone: a real migrate scope still reports them.
        on_disk = {migration["name"] for migration in files}
        applied += [{"name": name, "checksum": checksum} for name, checksum in sorted(rows.items())
                    if name not in on_disk]
        return {
            "applied": applied,
            "pending": [{"name": migration["name"]} for migration in files if migration["name"] not in rows],
        }

    def baseline(self, conn, directory, to=None):
        self.baseline_calls.append({"directory": str(directory), "to": to})
        files = sql_files(directory)
        if to:
            for position, migration in enumerate(files):
                if migration["name"] == to or migration["stem"] == to:
                    files = files[: position + 1]
                    break
        self._ensure(conn)
        done = self._done(conn)
        marked = []
        for migration in files:
            if migration["name"] in done:
                continue
            conn.execute("insert or ignore into %s (name, checksum) values (?, ?)" % quote(self.history_table),
                         (migration["name"], migration["checksum"]))
            marked.append({"name": migration["name"], "checksum": migration["checksum"]})
        return {"marked": marked, "count": len(marked)}


def module(name: str, **attributes) -> types.ModuleType:
    made = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(made, key, value)
    return made


def default_modules(diff_kwargs=None, migrate_kwargs=None, snapshots_kwargs=None, introspect_kwargs=None) -> dict:
    """Fresh module objects implementing the agreed sibling interface."""
    diff = FakeDiff(**(diff_kwargs or {}))
    migrate = FakeMigrate(**(migrate_kwargs or {}))
    snapshots = FakeSnapshots(**(snapshots_kwargs or {}))
    introspect = FakeIntrospect(**(introspect_kwargs or {}))
    return {
        "snapshots": module("snapshots", load=snapshots.load, dumps=snapshots.dumps, impl=snapshots),
        "introspect": module("introspect", pull=introspect.pull, impl=introspect),
        "diff": module("diff", plan=diff.plan, impl=diff),
        "migrate": module("migrate", apply=migrate.apply, status=migrate.status, baseline=migrate.baseline,
                          impl=migrate),
    }


def impl(modules: dict, name: str):
    return modules[name].impl
