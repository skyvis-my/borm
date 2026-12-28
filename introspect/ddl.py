"""Render an introspected schema back to DDL.

This exists to prove scope 15's round-trip requirement: ``pull`` output must
carry enough structure to recreate the schema. SQLite replays the stored
``CREATE TABLE``/``CREATE INDEX`` text that ``sqlite_master`` keeps, which
preserves everything the pragma interfaces do not report (CHECK constraints,
AUTOINCREMENT, STRICT, WITHOUT ROWID). PostgreSQL keeps no table DDL text, so
its statements are rebuilt from catalog rows.
"""

from __future__ import annotations

from ._errors import RenderError
from ._util import (
    DIALECT_POSTGRES,
    DIALECT_SQLITE,
    ORIGIN_PRIMARY,
    ORIGIN_UNIQUE,
    qualify,
    quote_sqlite,
)

__all__ = ["render_statements", "render"]

_IDENTITY_KEYWORDS = {"always": "ALWAYS", "by-default": "BY DEFAULT"}
_DEFAULT_ACTION = "NO ACTION"
_DEFAULT_MATCH = "NONE"
_BARE_DEFAULTS = {
    "CURRENT_DATE",
    "CURRENT_TIME",
    "CURRENT_TIMESTAMP",
    "SYSDATE",
    "SYSTIME",
    "SYSTIMESTAMP",
    "NULL",
    "TRUE",
    "FALSE",
}


def render_statements(schema: dict) -> list[str]:
    """Return the ordered DDL statements that recreate ``schema``."""
    if not isinstance(schema, dict):
        raise RenderError("schema must be a dict")
    dialect = schema.get("dialect")
    if dialect == DIALECT_SQLITE:
        return _render_sqlite(schema.get("tables") or [])
    if dialect == DIALECT_POSTGRES:
        return _render_postgres(schema.get("tables") or [])
    raise RenderError(f"unsupported dialect {dialect!r}")


def render(schema: dict) -> str:
    """Return the DDL statements as a single script."""
    statements = render_statements(schema)
    if not statements:
        return ""
    return ";\n".join(statements) + ";\n"


def _strip_semicolon(text: object) -> str:
    return str(text).rstrip().rstrip(";")


# --------------------------------------------------------------------------
# SQLite
# --------------------------------------------------------------------------


def _render_sqlite(tables: list[dict]) -> list[str]:
    statements: list[str] = []
    for table in sorted(tables, key=lambda item: (item.get("schema") or "", item["name"])):
        definition = table.get("definition")
        if definition:
            statements.append(_strip_semicolon(definition))
        else:
            statements.append(_sqlite_create_table(table))
        for index in table.get("indexes") or []:
            origin = index.get("origin")
            inline_constraint = origin in (ORIGIN_PRIMARY, ORIGIN_UNIQUE) and not index.get(
                "partial"
            )
            if inline_constraint:
                continue
            statements.append(_sqlite_index_ddl(table, index))
    return statements


def _sqlite_create_table(table: dict) -> str:
    clauses = [
        _sqlite_column(column)
        for column in table["columns"]
        if not column.get("hidden")
    ]
    primary = table.get("primaryKey") or []
    if primary:
        clauses.append(f"PRIMARY KEY ({_names(primary, DIALECT_SQLITE)})")
    for index in table.get("indexes") or []:
        if index.get("origin") != ORIGIN_UNIQUE or index.get("partial"):
            continue
        clauses.append(f"UNIQUE ({_names(index['columns'], DIALECT_SQLITE)})")
    for key in table.get("foreignKeys") or []:
        clauses.append(_sqlite_foreign_key(key))
    name = qualify(DIALECT_SQLITE, table.get("schema"), table["name"])
    return f"CREATE TABLE {name} (\n  " + ",\n  ".join(clauses) + "\n)"


def _sqlite_default(value: str) -> str:
    """Wrap expression defaults, which SQLite only accepts in parentheses.

    ``PRAGMA table_info`` reports the expression text without the parentheses
    the user wrote, so the structural renderer has to put them back.
    """
    text = value.strip()
    if not text or text[0] in "'\"`[Xx+-" or text[0].isdigit():
        return text
    if text.upper() in _BARE_DEFAULTS:
        return text
    return text if text.startswith("(") else f"({text})"


def _sqlite_column(column: dict) -> str:
    parts = [quote_sqlite(column["name"]), column["type"] or ""]
    generated = column.get("generated")
    expression = generated.get("expression") if generated else None
    if generated and not expression:
        raise RenderError(
            f"generated column {column['name']!r} has no expression: SQLite reports it "
            "only in the table definition, which this schema does not carry"
        )
    if not column["nullable"]:
        parts.append("NOT NULL")
    if column.get("default") is not None:
        parts.append(f"DEFAULT {_sqlite_default(str(column['default']))}")
    if generated:
        keyword = "STORED" if generated["mode"] == "stored" else "VIRTUAL"
        parts.append(f"GENERATED ALWAYS AS ({expression}) {keyword}")
    return " ".join(part for part in parts if part)


def _sqlite_foreign_key(key: dict) -> str:
    clause = (
        f"FOREIGN KEY ({_names(key['columns'], DIALECT_SQLITE)}) "
        f"REFERENCES {quote_sqlite(key['referencedTable'])}"
    )
    referenced = key.get("referencedColumns") or []
    if referenced:
        clause += f" ({_names(referenced, DIALECT_SQLITE)})"
    match = key.get("match")
    if match and match.upper() != _DEFAULT_MATCH:
        clause += f" MATCH {match}"
    on_delete = key.get("onDelete") or _DEFAULT_ACTION
    on_update = key.get("onUpdate") or _DEFAULT_ACTION
    if on_delete != _DEFAULT_ACTION:
        clause += f" ON DELETE {on_delete}"
    if on_update != _DEFAULT_ACTION:
        clause += f" ON UPDATE {on_update}"
    return clause


def _sqlite_index_ddl(table: dict, index: dict) -> str:
    if index.get("definition"):
        return _strip_semicolon(index["definition"])
    if index.get("expressions"):
        raise RenderError(
            f"index {index['name']!r} has key expressions: SQLite reports them only in the "
            "index definition, which this schema does not carry"
        )
    if index.get("partial") and not index.get("predicate"):
        raise RenderError(
            f"partial index {index['name']!r} has no predicate text: SQLite reports it only "
            "in the index definition, which this schema does not carry"
        )
    unique = "UNIQUE " if index.get("unique") else ""
    # SQLite rejects a schema-qualified target in CREATE INDEX.
    statement = (
        f"CREATE {unique}INDEX {quote_sqlite(index['name'])} ON "
        f"{quote_sqlite(table['name'])} ({_names(index['columns'], DIALECT_SQLITE)})"
    )
    if index.get("predicate"):
        statement += f" WHERE {index['predicate']}"
    return statement


# --------------------------------------------------------------------------
# PostgreSQL
# --------------------------------------------------------------------------


def _render_postgres(tables: list[dict]) -> list[str]:
    ordered = sorted(tables, key=lambda item: (item["schema"], item["name"]))
    statements: list[str] = []
    owned: list[str] = []
    created: set[tuple[str | None, str]] = set()
    for table in ordered:
        for column in table["columns"]:
            sequence = column.get("sequence")
            if not sequence or column.get("identity") or sequence.get("start") is None:
                continue
            key = (str(sequence["schema"]), str(sequence["name"]))
            if key in created:
                continue
            created.add(key)
            statements.append(_pg_create_sequence(sequence))
            if sequence.get("owned"):
                owned.append(
                    f"ALTER SEQUENCE {qualify(DIALECT_POSTGRES, *key)} OWNED BY "
                    f"{qualify(DIALECT_POSTGRES, table['schema'], table['name'])}."
                    f"{qualify(DIALECT_POSTGRES, None, column['name'])}"
                )
    for table in ordered:
        statements.append(_pg_create_table(table))
    statements.extend(owned)
    for table in ordered:
        target = qualify(DIALECT_POSTGRES, table["schema"], table["name"])
        for key in table.get("foreignKeys") or []:
            if not key.get("definition"):
                raise RenderError(
                    f"foreign key {key.get('name')!r} has no catalog definition to replay"
                )
            statements.append(
                f"ALTER TABLE {target} ADD CONSTRAINT "
                f"{qualify(DIALECT_POSTGRES, None, key['name'])} {key['definition']}"
            )
        for index in table.get("indexes") or []:
            statements.extend(_pg_index_ddl(table, index))
    return statements


def _pg_create_table(table: dict) -> str:
    if table.get("kind") == "partitioned":
        raise RenderError(
            f"partitioned table {table['name']!r} is reported by pull(), but partition "
            "boundaries are outside the introspection contract"
        )
    target = qualify(DIALECT_POSTGRES, table["schema"], table["name"])
    clauses = [_pg_column(column) for column in table["columns"]]
    for index in table.get("indexes") or []:
        origin = index.get("origin")
        if origin not in (ORIGIN_PRIMARY, ORIGIN_UNIQUE):
            continue
        if not index.get("constraint"):  # pragma: no cover - catalog always names it
            raise RenderError(f"index {index['name']!r} has no backing constraint name")
        kind = "PRIMARY KEY" if origin == ORIGIN_PRIMARY else "UNIQUE"
        clauses.append(
            f"CONSTRAINT {qualify(DIALECT_POSTGRES, None, index['constraint'])} "
            f"{kind} ({_names(index['columns'], DIALECT_POSTGRES)})"
        )
    for check in table.get("checkConstraints") or []:
        clauses.append(
            f"CONSTRAINT {qualify(DIALECT_POSTGRES, None, check['name'])} {check['definition']}"
        )
    return f"CREATE TABLE {target} (\n  " + ",\n  ".join(clauses) + "\n)"


def _pg_index_ddl(table: dict, index: dict) -> list[str]:
    """Explicit indexes replay verbatim; constraint indexes are table clauses."""
    origin = index.get("origin")
    if origin in (ORIGIN_PRIMARY, ORIGIN_UNIQUE):
        return []
    if index.get("constraint"):
        raise RenderError(
            f"index {index['name']!r} backs a {index['constraint']!r} constraint that "
            "introspection does not model (for example EXCLUDE); refusing to drop it"
        )
    if not index.get("definition"):
        raise RenderError(f"index {index['name']!r} has no catalog definition to replay")
    return [_strip_semicolon(index["definition"])]


def _pg_column(column: dict) -> str:
    parts = [qualify(DIALECT_POSTGRES, None, column["name"]), column["type"]]
    generated = column.get("generated")
    if generated:
        expression = generated.get("expression")
        if not expression:
            raise RenderError(
                f"generated column {column['name']!r} has no expression in the catalog"
            )
        if not column["nullable"]:
            parts.append("NOT NULL")
        mode = {"stored": "STORED", "virtual": "VIRTUAL"}.get(generated.get("mode"))
        if not mode:
            raise RenderError(f"unknown generated column mode for {column['name']!r}")
        parts.append(f"GENERATED ALWAYS AS ({expression}) {mode}")
        return " ".join(parts)

    identity = column.get("identity")
    if identity:
        if not column["nullable"]:
            parts.append("NOT NULL")
        keyword = _IDENTITY_KEYWORDS.get(identity, "BY DEFAULT")
        sequence = column.get("sequence")
        suffix = ""
        if sequence and sequence.get("start") is not None:
            suffix = f" ({_sequence_options(sequence)})"
        parts.append(f"GENERATED {keyword} AS IDENTITY{suffix}")
        return " ".join(parts)

    if not column["nullable"]:
        parts.append("NOT NULL")
    if column.get("default") is not None:
        parts.append(f"DEFAULT {column['default']}")
    return " ".join(parts)


def _pg_create_sequence(sequence: dict) -> str:
    name = qualify(DIALECT_POSTGRES, sequence["schema"], sequence["name"])
    return f"CREATE SEQUENCE {name}\n  {_sequence_options(sequence)}"


def _sequence_options(sequence: dict) -> str:
    return " ".join(
        (
            f"INCREMENT BY {int(sequence['increment'])}",
            f"MINVALUE {int(sequence['minimum'])}",
            f"MAXVALUE {int(sequence['maximum'])}",
            f"START WITH {int(sequence['start'])}",
            f"CACHE {int(sequence['cache'])}",
            "CYCLE" if sequence.get("cycle") else "NO CYCLE",
        )
    )


def _names(columns, dialect: str) -> str:
    return ", ".join(qualify(dialect, None, name) for name in columns)
