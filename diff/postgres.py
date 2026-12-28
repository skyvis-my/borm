"""PostgreSQL DDL emission.

Statements are returned without a trailing semicolon so a caller can execute them one
at a time; :func:`diff.to_sql` adds the separators. Each statement is valid on its own
except the identity-sequence group, which is ordered deliberately.
"""

from __future__ import annotations

from typing import Sequence

from .schema import (
    POSTGRES,
    Column,
    Default,
    ForeignKey,
    Index,
    PrimaryKey,
    Table,
    literal_sql,
    truncate_identifier,
)
from .typenorm import emit_type

DIALECT = POSTGRES


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def qualify(table: Table) -> str:
    if table.schema:
        return f"{quote(table.schema)}.{quote(table.name)}"
    return quote(table.name)


def primary_key_name(table: Table, pk: PrimaryKey | None = None) -> str:
    pk = pk or table.primary_key
    if pk and pk.name:
        return pk.name
    return truncate_identifier(f"{table.name}_pkey")


def foreign_key_name(table: Table, fk: ForeignKey) -> str:
    if fk.name:
        return fk.name
    stem = "_".join(c.lower() for c in fk.columns)
    return truncate_identifier(f"{table.name}_{stem}_fkey")


def column_def(column: Column) -> str:
    parts = [quote(column.name), emit_type(DIALECT, column)]
    if column.default is not None:
        parts.append(f"DEFAULT {column.default.sql(DIALECT)}")
    if not column.nullable:
        parts.append("NOT NULL")
    return " ".join(parts)


def table_constraints(table: Table, foreign_keys: Sequence[ForeignKey]) -> list[str]:
    out: list[str] = []
    if table.primary_key:
        columns = ", ".join(quote(c) for c in table.primary_key.columns)
        out.append(f'CONSTRAINT {quote(primary_key_name(table))} PRIMARY KEY ({columns})')
    for fk in foreign_keys:
        out.append(f"CONSTRAINT {quote(fk.name) if fk.name else quote(foreign_key_name(table, fk))} {_fk_body(table, fk)}")
    return out


def _fk_body(table: Table, fk: ForeignKey) -> str:
    columns = ", ".join(quote(c) for c in fk.columns)
    targets = ", ".join(quote(c) for c in fk.ref_columns)
    body = f"FOREIGN KEY ({columns}) REFERENCES {quote(fk.ref_table)} ({targets})"
    if fk.on_delete:
        body += f" ON DELETE {fk.on_delete}"
    if fk.on_update:
        body += f" ON UPDATE {fk.on_update}"
    return body


def create_table(table: Table, foreign_keys: Sequence[ForeignKey]) -> str:
    definitions = [column_def(c) for c in table.columns]
    definitions += table_constraints(table, foreign_keys)
    joined = ",\n\t".join(definitions)
    return f"CREATE TABLE {qualify(table)} (\n\t{joined}\n)"


def drop_table(table: Table) -> str:
    return f"DROP TABLE {qualify(table)}"


def rename_table(source: Table, target_name: str) -> str:
    return f"ALTER TABLE {qualify(source)} RENAME TO {quote(target_name)}"


def add_column(table: Table, column: Column) -> str:
    return f"ALTER TABLE {qualify(table)} ADD COLUMN {column_def(column)}"


def drop_column(table: Table, column: Column) -> str:
    return f"ALTER TABLE {qualify(table)} DROP COLUMN {quote(column.name)}"


def rename_column(table: Table, source: Column, target_name: str) -> str:
    return f"ALTER TABLE {qualify(table)} RENAME COLUMN {quote(source.name)} TO {quote(target_name)}"


def alter_type(table: Table, column: Column, new_type: str) -> str:
    return (
        f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} "
        f"SET DATA TYPE {new_type} USING {quote(column.name)}::{new_type}"
    )


def set_not_null(table: Table, column: Column) -> str:
    return f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} SET NOT NULL"


def drop_not_null(table: Table, column: Column) -> str:
    return f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} DROP NOT NULL"


def set_default(table: Table, column: Column, default: Default) -> str:
    return f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} SET DEFAULT {default.sql(DIALECT)}"


def drop_default(table: Table, column: Column) -> str:
    return f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} DROP DEFAULT"


def add_primary_key(table: Table, pk: PrimaryKey, name: str) -> str:
    columns = ", ".join(quote(c) for c in pk.columns)
    return f"ALTER TABLE {qualify(table)} ADD CONSTRAINT {quote(name)} PRIMARY KEY ({columns})"


def drop_constraint(table: Table, name: str) -> str:
    return f"ALTER TABLE {qualify(table)} DROP CONSTRAINT {quote(name)}"


def add_foreign_key(table: Table, fk: ForeignKey) -> str:
    return f"ALTER TABLE {qualify(table)} ADD CONSTRAINT {quote(foreign_key_name(table, fk))} {_fk_body(table, fk)}"


def create_index(table: Table, index: Index) -> str:
    columns = ", ".join(quote(c) for c in index.columns)
    unique = "UNIQUE " if index.unique else ""
    where = f" WHERE {index.where}" if index.where else ""
    return f'CREATE {unique}INDEX {quote(index.name)} ON {qualify(table)} ({columns}){where}'


def drop_index(table: Table, index: Index) -> str:
    return f"DROP INDEX {quote(index.name)}"


def rename_index(table: Table, old_name: str, new_name: str) -> str:
    return f"ALTER INDEX {quote(old_name)} RENAME TO {quote(new_name)}"


def create_identity(table: Table, column: Column) -> list[str]:
    """Sequence-backed identity, matching what ``serial`` produces.

    The ``setval`` call keeps the sequence ahead of rows that already exist, so the
    next insert does not collide.
    """
    sequence = truncate_identifier(f"{table.name}_{column.name.lower()}_seq")
    return [
        f"CREATE SEQUENCE {quote(sequence)}",
        f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} "
        f"SET DEFAULT nextval({literal_sql(sequence, DIALECT)}::regclass)",
        f"ALTER SEQUENCE {quote(sequence)} OWNED BY {qualify(table)}.{quote(column.name)}",
        f"SELECT setval({literal_sql(sequence, DIALECT)}::regclass, "
        f"(SELECT COALESCE(MAX({quote(column.name)}), 0) + 1 FROM {qualify(table)}), false)",
    ]


def drop_identity(table: Table, column: Column) -> list[str]:
    """Stop a column auto incrementing.

    The sequence's name is looked up instead of derived: a table rename leaves the
    sequence behind under its original name, so guessing it would produce invalid SQL.
    """
    return [
        f"ALTER TABLE {qualify(table)} ALTER COLUMN {quote(column.name)} DROP DEFAULT",
        f"DO $$ BEGIN EXECUTE format('DROP SEQUENCE IF EXISTS %s', "
        f"pg_get_serial_sequence({literal_sql(qualified_plain(table), DIALECT)}, {literal_sql(column.name, DIALECT)})); END $$",
    ]


def qualified_plain(table: Table) -> str:
    return f"{table.schema}.{table.name}" if table.schema else table.name
