"""SQLite DDL emission, table rebuilds and a real execution helper.

SQLite has no ``ALTER COLUMN`` and cannot add or remove a table level foreign key or
primary key, so most non-trivial changes become a copy-first rebuild:

1. ``PRAGMA foreign_keys = OFF`` (and ``legacy_alter_table = OFF``) so the swap does not
   trip referential checks or rewrite unrelated references.
2. ``CREATE TABLE new_<t>`` with the *after* definition.
3. ``INSERT INTO new_<t> (...) SELECT ... FROM <t>`` carrying over every column that
   still exists, mapping renamed columns.
4. ``DROP TABLE <t>`` then ``ALTER TABLE new_<t> RENAME TO <t>``.
5. Re-create the table's indexes (they were dropped with the old table).
6. ``PRAGMA foreign_key_check`` as verification, then ``PRAGMA foreign_keys = ON``.

The whole group is marked destructive only when step 3 cannot carry data forward, i.e.
when a column is dropped without a rename. Statements are emitted so they can run
inside one transaction; the pragmas must be set *before* ``BEGIN`` to have any effect,
which is what :func:`apply_plan` does.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Sequence

from .changes import CONTRACT, POST, PRE, Change
from .schema import SQLITE, Column, ForeignKey, Index, Table

DIALECT = SQLITE
STAGING_PREFIX = "new_"
#: 3.35 added ALTER TABLE DROP COLUMN, 3.25 added ALTER TABLE RENAME COLUMN.
NATIVE_DROP_COLUMN = (3, 35)
NATIVE_RENAME_COLUMN = (3, 25)


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def staging_name(name: str) -> str:
    return f"{STAGING_PREFIX}{name}"


def column_def(table: Table, column: Column) -> str:
    from .typenorm import emit_type, is_auto_increment

    parts = [quote(column.name), emit_type(DIALECT, column)]
    single_pk = (
        table.primary_key is not None
        and len(table.primary_key.columns) == 1
        and table.primary_key.columns[0].lower() == column.name.lower()
    )
    if single_pk:
        parts.append("PRIMARY KEY")
        if is_auto_increment(DIALECT, column):
            parts.append("AUTOINCREMENT")
    if column.default is not None:
        parts.append(f"DEFAULT {column.default.sql(DIALECT)}")
    if not column.nullable and (not single_pk or parts[1].upper() != "INTEGER"):
        parts.append("NOT NULL")
    return " ".join(parts)


def foreign_key_def(fk: ForeignKey) -> str:
    columns = ", ".join(quote(c) for c in fk.columns)
    targets = ", ".join(quote(c) for c in fk.ref_columns)
    body = f"FOREIGN KEY ({columns}) REFERENCES {quote(fk.ref_table)} ({targets})"
    if fk.on_delete:
        body += f" ON DELETE {fk.on_delete}"
    if fk.on_update:
        body += f" ON UPDATE {fk.on_update}"
    return body


def create_table(table: Table, name: str | None = None, foreign_keys: Sequence[ForeignKey] | None = None) -> str:
    """Render ``CREATE TABLE``; ``name`` lets the caller target the staging table."""
    from .typenorm import is_auto_increment

    target = name or table.name
    definitions = [column_def(table, c) for c in table.columns]
    pk = table.primary_key
    if pk and len(pk.columns) > 1:
        columns = ", ".join(quote(c) for c in pk.columns)
        definitions.append(f"PRIMARY KEY ({columns})")
    for fk in (foreign_keys if foreign_keys is not None else table.foreign_keys):
        definitions.append(foreign_key_def(fk))
    joined = ",\n\t".join(definitions)
    return f"CREATE TABLE {quote(target)} (\n\t{joined}\n)"


def add_column(table: Table, column: Column) -> str:
    from .typenorm import emit_type

    definition = f"{quote(column.name)} {emit_type(DIALECT, column)}"
    if column.default is not None:
        definition += f" DEFAULT {column.default.sql(DIALECT)}"
    if not column.nullable:
        definition += " NOT NULL"
    return f"ALTER TABLE {quote(table.name)} ADD COLUMN {definition}"


def drop_column(table: Table, column: Column) -> str:
    return f"ALTER TABLE {quote(table.name)} DROP COLUMN {quote(column.name)}"


def rename_column(table: Table, source: str, target: str) -> str:
    return f"ALTER TABLE {quote(table.name)} RENAME COLUMN {quote(source)} TO {quote(target)}"


def rename_table(source: str, target: str) -> str:
    return f"ALTER TABLE {quote(source)} RENAME TO {quote(target)}"


def drop_table(table: Table) -> str:
    return f"DROP TABLE {quote(table.name)}"


def create_index(table: Table, index: Index) -> str:
    columns = ", ".join(quote(c) for c in index.columns)
    unique = "UNIQUE " if index.unique else ""
    where = f" WHERE {index.where}" if index.where else ""
    return f"CREATE {unique}INDEX {quote(index.name)} ON {quote(table.name)} ({columns}){where}"


def drop_index(index: Index, table: Table | None = None) -> str:
    return f"DROP INDEX {quote(index.name)}"


def can_drop_column_natively(table: Table, column: Column, version: tuple[int, ...]) -> bool:
    """SQLite refuses to drop a column that a key, index or constraint depends on."""
    if version < NATIVE_DROP_COLUMN:
        return False
    name = column.name.lower()
    if table.primary_key and any(c.lower() == name for c in table.primary_key.columns):
        return False
    for index in table.indexes:
        if any(c.lower() == name for c in index.columns):
            return False
    for fk in table.foreign_keys:
        if any(c.lower() == name for c in fk.columns):
            return False
    return True


def can_rename_columns_natively(version: tuple[int, ...]) -> bool:
    return version >= NATIVE_RENAME_COLUMN


def copy_pairs(source_table: Table, after_columns: Sequence[Column],
               column_map: dict[str, str]) -> list[tuple[Column, str]]:
    """After columns that can be fed from the existing table, with their source name."""
    lowered = {c.name.lower(): c for c in source_table.columns}
    pairs: list[tuple[Column, str]] = []
    for column in after_columns:
        source_name = column_map.get(column.name.lower(), column.name)
        if lowered.get(source_name.lower()) is None:
            continue
        pairs.append((column, source_name))
    return pairs


def copy_statement(target_name: str, source_table: Table, after_columns: Sequence[Column],
                   column_map: dict[str, str]) -> str:
    """``INSERT INTO new_t (...) SELECT ... FROM t`` keeping renamed columns aligned."""
    pairs = copy_pairs(source_table, after_columns, column_map)
    targets = ", ".join(quote(c.name) for c, _ in pairs)
    sources = ", ".join(quote(s) for _, s in pairs)
    return f"INSERT INTO {quote(target_name)} ({targets})\nSELECT {sources} FROM {quote(source_table.name)}"


def rebuild(
    source_table: Table,
    target_table: Table,
    column_map: dict[str, str],
    *,
    lost_columns: Sequence[str] = (),
    dropped_keys: Sequence[str] = (),
    note: str = "",
) -> list[Change]:
    """Statements that rebuild ``source_table`` into ``target_table`` keeping data.

    ``column_map`` maps a lower-cased *after* column name to the before column that
    feeds it. ``lost_columns`` lists before columns with no successor and ``dropped_keys``
    names the constraints the new definition no longer enforces; either one makes the
    whole group destructive.
    """
    destructive = bool(lost_columns) or bool(dropped_keys)
    staging = staging_name(target_table.name)
    loss = []
    if lost_columns:
        loss.append(f"Values in {', '.join(quote(c) for c in lost_columns)} cannot be carried over and are lost.")
    if dropped_keys:
        loss.append(f"{'; '.join(dropped_keys)} stop being enforced by the rebuilt table.")
    loss_warning = (" " + " ".join(loss)) if loss else ""
    base_reason = f"rebuild table {target_table.name!r} to change its structure"
    if note:
        base_reason = f"{base_reason}: {note}"
    pairs = copy_pairs(source_table, target_table.columns, column_map)
    changes = [
        Change(
            sql=create_table(target_table, name=staging),
            destructive=destructive,
            reason=(
                f"{base_reason}: staging table {staging!r} holds the new definition."
                f"{loss_warning}"
            ),
            phase=CONTRACT,
            kind="rebuild_create",
            table=target_table.name,
        ),
    ]
    if pairs:
        changes.append(
            Change(
                sql=copy_statement(staging, source_table, target_table.columns, column_map),
                destructive=destructive,
                reason=(
                    f"{base_reason}: copy the surviving rows"
                    + (" and renamed columns" if any(c.name.lower() in column_map for c in target_table.columns) else "")
                    + f".{loss_warning}"
                ),
                phase=CONTRACT,
                kind="rebuild_copy",
                table=target_table.name,
            )
        )
    changes.extend([
        Change(
            sql=drop_table(source_table),
            destructive=destructive,
            reason=f"{base_reason}: replace the old definition.{loss_warning}",
            phase=CONTRACT,
            kind="rebuild_swap",
            table=target_table.name,
        ),
        Change(
            sql=f"ALTER TABLE {quote(staging)} RENAME TO {quote(target_table.name)}",
            destructive=destructive,
            reason=f"{base_reason}: publish the rebuilt table under its original name.",
            phase=CONTRACT,
            kind="rebuild_rename",
            table=target_table.name,
        ),
    ])
    for index in target_table.indexes:
        changes.append(
            Change(
                sql=create_index(target_table, index),
                destructive=destructive,
                reason=f"{base_reason}: indexes are dropped with the old table and must be recreated.",
                phase=POST,
                kind="create_index",
                table=target_table.name,
            )
        )
    return changes


def pragmas_for_rebuild() -> list[Change]:
    return [
        Change(
            sql="PRAGMA foreign_keys = OFF",
            destructive=False,
            reason="defer referential checks while tables are swapped; must run outside a transaction",
            phase=PRE,
            kind="pragma",
        ),
        Change(
            sql="PRAGMA legacy_alter_table = OFF",
            destructive=False,
            reason="make ALTER TABLE ... RENAME update foreign key references in other tables",
            phase=PRE,
            kind="pragma",
        ),
    ]


def pragmas_after_rebuild() -> list[Change]:
    out = [
        Change(
            sql="PRAGMA foreign_key_check",
            destructive=False,
            reason="verify no orphaned foreign keys were produced by the rebuild",
            phase=POST,
            kind="pragma",
        ),
        Change(
            sql="PRAGMA foreign_keys = ON",
            destructive=False,
            reason="restore referential enforcement",
            phase=POST,
            kind="pragma",
        ),
    ]
    return out


# --------------------------------------------------------------------------
# execution helpers (used by the tests and by any offline dry run)
# --------------------------------------------------------------------------


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a database in autocommit mode so pragmas and transactions behave."""
    conn = sqlite3.connect(str(path))
    conn.isolation_level = None
    return conn


def apply_plan(conn: sqlite3.Connection, changes: Sequence[Change | dict]) -> list[str]:
    """Execute a plan, keeping all DDL in one transaction.

    Returns the statements that ran, so a caller can log or assert the order.
    ``PRAGMA foreign_keys`` is a no-op inside a transaction, so the pragmas run first
    and the remaining statements are wrapped in an explicit ``BEGIN IMMEDIATE``.
    """
    executed: list[str] = []
    state = {"open": False}

    def close() -> None:
        if state["open"]:
            conn.execute("COMMIT")
            state["open"] = False

    for change in changes:
        sql = change.sql if isinstance(change, Change) else str(change.get("sql", ""))
        if not sql.strip():
            continue
        kind = change.kind if isinstance(change, Change) else str(change.get("kind", ""))
        if kind == "pragma" or sql.strip().upper().startswith("PRAGMA"):
            # Pragmas are transaction scoped no-ops, so they must run on the outside.
            close()
            conn.execute(sql)
            executed.append(sql)
            continue
        if not state["open"]:
            conn.execute("BEGIN IMMEDIATE")
            state["open"] = True
        try:
            conn.execute(sql)
        except Exception:
            conn.execute("ROLLBACK")
            state["open"] = False
            raise
        executed.append(sql)
    close()
    return executed
