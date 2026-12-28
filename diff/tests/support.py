"""Shared fixtures and harness helpers for the scope 13 tests."""

from __future__ import annotations

import os
import re
import tempfile

from ..schema import Column, Default
from ..sqlite import connect
import diff

SQLITE = "sqlite"
PG = "postgresql"

_NUMBER = re.compile(r"[-+]?\d+(\.\d+)?$")


def _read_default(text: str) -> dict:
    """Classify a ``PRAGMA table_info`` default, which SQLite hands back as raw SQL text."""
    value = text.strip()
    if _NUMBER.match(value):
        return {"literal": int(value) if value.lstrip("+-").isdigit() else float(value)}
    if len(value) > 1 and value[0] == value[-1] == "'":
        return {"literal": value[1:-1].replace("''", "'")}
    return {"expr": value}


def empty(dialect: str = SQLITE) -> dict:
    return {"dialect": dialect, "tables": []}


def col(name: str, type_: str = "text", **kwargs) -> dict:
    out: dict = {"name": name, "type": type_}
    aliases = {"nullable": "nullable", "default": "default", "auto": "autoIncrement",
              "pk": "primaryKey", "unique": "unique"}
    for key, value in kwargs.items():
        out[aliases[key]] = value
    return out


def table(name: str, columns: list, **kwargs) -> dict:
    out: dict = {"name": name, "columns": columns}
    aliases = {"pk": "primaryKey", "fk": "foreignKeys", "ix": "indexes", "schema": "schema",
               "primaryKey": "primaryKey", "indexes": "indexes", "foreignKeys": "foreignKeys"}
    for key, value in kwargs.items():
        out[aliases[key]] = value
    return out


def column(name: str, type_: str = "text", nullable: bool = True, default: Default | None = None,
           auto: bool = False) -> Column:
    """A parsed Column object, for the modules that work on the model directly."""
    return Column(name=name, type=type_, nullable=nullable, default=default, auto_increment=auto)


def expr(text: str) -> Default:
    return Default("expr", text)


def literal(value: object) -> Default:
    return Default("literal", value)


def schema(dialect: str, *tables: dict) -> dict:
    return {"dialect": dialect, "tables": list(tables)}


def statements(changes) -> list[str]:
    return [" ".join(str(c["sql"]).split()) for c in changes]


def kinds(changes) -> list[str]:
    return [str(c["kind"]) for c in changes]


def sql_of(changes, kind: str, index: int = 0) -> str:
    """Whitespace-collapsed SQL of the nth statement with the given kind."""
    matches = [c for c in changes if c["kind"] == kind]
    if len(matches) <= index:
        raise AssertionError(f"expected kind {kind!r} (index {index}) in {kinds(changes)}")
    return " ".join(str(matches[index]["sql"]).split())


def reasons(changes, kind: str) -> str:
    return " ".join(" ".join(str(c["reason"]).split()) for c in changes if c["kind"] == kind)


def plan_dialect(dialect: str, before_tables: list, after_tables: list, **kwargs):
    return diff.plan(schema(dialect, *before_tables), schema(dialect, *after_tables), **kwargs)


class ScratchDb:
    """A real, disposable SQLite file that is deleted when the test ends."""

    def __init__(self, case):
        self.dir = tempfile.mkdtemp(prefix="bloodflow-diff-")
        self.path = os.path.join(self.dir, "scratch.sqlite")
        self.conn = connect(self.path)
        case.addCleanup(self.close)

    def close(self):
        self.conn.close()
        for name in sorted(os.listdir(self.dir)):
            os.remove(os.path.join(self.dir, name))
        os.rmdir(self.dir)

    def bootstrap(self, document: dict) -> None:
        """Create ``document`` in the empty file by diffing it against nothing."""
        diff.apply_plan(self.conn, diff.plan(empty(document["dialect"]), document))

    def migrate(self, document: dict, **kwargs) -> list[dict]:
        """Diff the live database against ``document`` and apply the result."""
        changes = diff.plan(self.read_back(), document, **kwargs)
        diff.apply_plan(self.conn, changes)
        return changes

    def execute(self, sql: str, params=()):
        return self.conn.execute(sql, params)

    def rows(self, query: str, params=()) -> list:
        return list(self.conn.execute(query, params))

    def ddl(self, name: str) -> str:
        row = self.conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()
        return " ".join(row[0].split()) if row else ""

    def index_names(self, table_name: str | None = None) -> list[str]:
        query = "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        params: tuple = ()
        if table_name:
            query += " AND tbl_name = ?"
            params = (table_name,)
        return [row[0] for row in self.conn.execute(query + " ORDER BY name", params)]

    def read_back(self) -> dict:
        """Read the file's catalog back into a schema document.

        Deliberately minimal: full introspection belongs to scope 15. This only returns
        what a diff needs, so the rebuild tests compare like with like.
        """
        catalog = dict(self.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ))
        names = sorted(catalog)
        tables = []
        for name in names:
            info = list(self.conn.execute(f'PRAGMA table_info("{name}")'))
            # table_info cannot see AUTOINCREMENT, but it is the only thing that tells a
            # rowid PK apart from a plain one, so it is read out of the stored DDL.
            autoincrement = "autoincrement" in (catalog[name] or "").lower()
            columns = []
            for _, column_name, declared, notnull, dflt, pk_position in info:
                # A primary key column is written without an explicit NOT NULL (SQLite
                # implies it), so the flag has to come from the key position as well.
                entry: dict = {"name": column_name, "type": declared or "text",
                               "nullable": not notnull and not pk_position}
                if dflt is not None:
                    entry["default"] = _read_default(str(dflt))
                columns.append(entry)
            primary_key = [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]
            if autoincrement and len(primary_key) == 1:
                for entry in columns:
                    if entry["name"] == primary_key[0]:
                        entry["autoIncrement"] = True
            indexes = []
            named = dict(self.conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL",
                (name,),
            ))
            for _, index_name, unique, *_ in self.conn.execute(f'PRAGMA index_list("{name}")'):
                if index_name not in named:
                    continue  # an automatic index behind a constraint, not one we declared
                cols = [row[2] for row in self.conn.execute(f'PRAGMA index_info("{index_name}")')]
                indexes.append({"name": index_name, "columns": cols, "unique": bool(unique)})
            indexes.sort(key=lambda entry: entry["name"])
            foreign_keys = []
            for _, _, ref_table, from_col, to_col, on_update, on_delete, _ in self.conn.execute(
                f'PRAGMA foreign_key_list("{name}")'
            ):
                foreign_keys.append({
                    "columns": [from_col],
                    "references": {"table": ref_table, "columns": [to_col]},
                    "onDelete": on_delete.lower() if on_delete != "NO ACTION" else None,
                    "onUpdate": on_update.lower() if on_update != "NO ACTION" else None,
                })
            entry = {"name": name, "columns": columns}
            if primary_key:
                entry["primaryKey"] = primary_key
            if indexes:
                entry["indexes"] = indexes
            if foreign_keys:
                entry["foreignKeys"] = foreign_keys
            tables.append(entry)
        return {"dialect": SQLITE, "tables": tables}
