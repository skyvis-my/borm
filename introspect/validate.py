"""Offline validation of an introspected schema (PLAN.md scope 15).

These checks need no database connection, so they can run over stored JSON
snapshots, in CI, or before a generated artifact is written.
"""

from __future__ import annotations

from ._errors import InvalidSchemaError
from ._util import (
    DIALECT_POSTGRES,
    DIALECT_SQLITE,
    MIGRATIONS_TABLE,
    ORIGIN_EXPLICIT,
    ORIGIN_PRIMARY,
    ORIGIN_UNIQUE,
)

__all__ = ["validate", "assert_valid", "ERROR", "WARNING"]

ERROR = "error"
WARNING = "warning"

_DIALECTS = (DIALECT_SQLITE, DIALECT_POSTGRES)
_ORIGINS = (ORIGIN_PRIMARY, ORIGIN_UNIQUE, ORIGIN_EXPLICIT)
_ACTIONS = {"NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT"}
_MATCHES = {None, "NONE", "SIMPLE", "PARTIAL", "FULL"}
_GENERATED_MODES = {"virtual", "stored"}
_IDENTITIES = {None, "always", "by-default"}
_TABLE_KEYS = ("name", "schema", "columns", "primaryKey", "indexes", "foreignKeys")
_COLUMN_KEYS = ("name", "type", "nullable", "default")


def validate(schema: object) -> list[dict]:
    """Return a list of issues; an empty list means the schema is valid.

    Each issue is ``{"level": "error" | "warning", "path": str, "message": str}``.
    """
    issues: list[dict] = []
    if not isinstance(schema, dict):
        return [_issue(ERROR, "$", f"schema must be a dict, got {type(schema).__name__}")]

    dialect = schema.get("dialect")
    if dialect not in _DIALECTS:
        issues.append(
            _issue(ERROR, "$.dialect", f"expected one of {list(_DIALECTS)}, got {dialect!r}")
        )

    tables = schema.get("tables")
    if not isinstance(tables, list):
        issues.append(
            _issue(ERROR, "$.tables", f"expected a list, got {type(tables).__name__}")
        )
        return issues

    seen_tables: set[tuple[str, str]] = set()
    for index, table in enumerate(tables):
        path = f"$.tables[{index}]"
        if not isinstance(table, dict):
            issues.append(_issue(ERROR, path, f"expected a dict, got {type(table).__name__}"))
            continue
        _validate_table(table, path, seen_tables, issues)

    _validate_cross_references(tables, issues)
    return issues


def assert_valid(schema: object) -> dict:
    """Raise :class:`InvalidSchemaError` when validation finds any error."""
    issues = validate(schema)
    errors = [issue for issue in issues if issue["level"] == ERROR]
    if errors:
        details = "\n".join(f"  {issue['path']}: {issue['message']}" for issue in errors)
        raise InvalidSchemaError(f"schema is not valid:\n{details}")
    return schema


def _issue(level: str, path: str, message: str) -> dict:
    return {"level": level, "path": path, "message": message}


def _validate_table(table: dict, path: str, seen_tables: set, issues: list) -> None:
    for key in _TABLE_KEYS:
        if key not in table:
            issues.append(_issue(ERROR, f"{path}.{key}", "missing required key"))

    name = table.get("name")
    if not isinstance(name, str) or not name:
        issues.append(_issue(ERROR, f"{path}.name", "table name must be a non-empty string"))
        return
    schema_name = table.get("schema")
    if schema_name is not None and not isinstance(schema_name, str):
        issues.append(_issue(ERROR, f"{path}.schema", "schema must be a string or null"))

    identity = (schema_name or "", name)
    if identity in seen_tables:
        issues.append(_issue(ERROR, f"{path}.name", f"duplicate table {identity!r}"))
    seen_tables.add(identity)
    if name == MIGRATIONS_TABLE:
        issues.append(
            _issue(
                WARNING,
                f"{path}.name",
                f"{MIGRATIONS_TABLE} is migration state and is excluded by pull()",
            )
        )

    columns = table.get("columns")
    if not isinstance(columns, list) or not columns:
        issues.append(_issue(ERROR, f"{path}.columns", "expected a non-empty list"))
        return
    names: list[str] = []
    for index, column in enumerate(columns):
        cpath = f"{path}.columns[{index}]"
        if not isinstance(column, dict):
            issues.append(_issue(ERROR, cpath, "expected a dict"))
            continue
        names.extend(_validate_column(column, cpath, issues))

    known = set(names)
    primary = table.get("primaryKey")
    if not isinstance(primary, list) or any(not isinstance(item, str) for item in primary):
        issues.append(
            _issue(ERROR, f"{path}.primaryKey", "expected a list of column names")
        )
        primary = []
    for column in primary:
        if column not in known:
            issues.append(
                _issue(ERROR, f"{path}.primaryKey", f"unknown column {column!r}")
            )
    if len(set(primary)) != len(primary):
        issues.append(_issue(ERROR, f"{path}.primaryKey", "duplicate column names"))

    _validate_indexes(table, path, known, primary, issues)
    _validate_foreign_keys(table, path, known, issues)

    checks = table.get("checkConstraints")
    if checks is not None and not isinstance(checks, list):
        issues.append(_issue(ERROR, f"{path}.checkConstraints", "expected a list or null"))


def _validate_column(column: dict, path: str, issues: list) -> list[str]:
    for key in _COLUMN_KEYS:
        if key not in column:
            issues.append(_issue(ERROR, f"{path}.{key}", "missing required key"))
    name = column.get("name")
    if not isinstance(name, str) or not name:
        issues.append(_issue(ERROR, f"{path}.name", "column name must be a non-empty string"))
        return []
    if not isinstance(column.get("type"), str):
        issues.append(_issue(ERROR, f"{path}.type", "type must be a string"))
    if not isinstance(column.get("nullable"), bool):
        issues.append(_issue(ERROR, f"{path}.nullable", "nullable must be a boolean"))
    default = column.get("default")
    if default is not None and not isinstance(default, str):
        issues.append(_issue(ERROR, f"{path}.default", "default must be a string or null"))

    generated = column.get("generated")
    if generated is not None:
        if not isinstance(generated, dict):
            issues.append(
                _issue(ERROR, f"{path}.generated", "must be an object or null")
            )
        else:
            if generated.get("mode") not in _GENERATED_MODES:
                issues.append(
                    _issue(
                        ERROR,
                        f"{path}.generated.mode",
                        f"expected one of {sorted(_GENERATED_MODES)}",
                    )
                )
            if default is not None:
                issues.append(
                    _issue(ERROR, f"{path}.default", "generated columns must not set a default")
                )

    if column.get("identity") not in _IDENTITIES:
        issues.append(
            _issue(ERROR, f"{path}.identity", f"expected one of {sorted(str(i) for i in _IDENTITIES)}")
        )
    if column.get("identity") is not None and default is not None:
        issues.append(
            _issue(ERROR, f"{path}.default", "identity columns must not set a default")
        )

    sequence = column.get("sequence")
    if sequence is not None:
        if not isinstance(sequence, dict) or not isinstance(sequence.get("name"), str):
            issues.append(
                _issue(ERROR, f"{path}.sequence", "must be an object with a name, or null")
            )
        elif column.get("identity") is None and default is None:
            issues.append(
                _issue(WARNING, f"{path}.sequence", "sequence without a column default")
            )

    hidden = column.get("hidden")
    if hidden is not None and not isinstance(hidden, bool):
        issues.append(_issue(ERROR, f"{path}.hidden", "hidden must be a boolean or null"))
    return [name]


def _validate_indexes(table, path, known, primary, issues) -> None:
    indexes = table.get("indexes")
    if not isinstance(indexes, list):
        issues.append(_issue(ERROR, f"{path}.indexes", "expected a list"))
        return
    seen: set[str] = set()
    for index, entry in enumerate(indexes):
        xpath = f"{path}.indexes[{index}]"
        if not isinstance(entry, dict):
            issues.append(_issue(ERROR, xpath, "expected a dict"))
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            issues.append(_issue(ERROR, f"{xpath}.name", "index name must be non-empty"))
        elif name in seen:
            issues.append(_issue(ERROR, f"{xpath}.name", f"duplicate index {name!r}"))
        else:
            seen.add(name)
        if entry.get("origin") not in _ORIGINS:
            issues.append(
                _issue(ERROR, f"{xpath}.origin", f"expected one of {list(_ORIGINS)}")
            )
        columns = entry.get("columns")
        if not isinstance(columns, list) or any(not isinstance(c, str) for c in columns):
            issues.append(_issue(ERROR, f"{xpath}.columns", "expected a list of names"))
            continue
        if not entry.get("expressions"):
            for column in columns:
                if column not in known:
                    issues.append(
                        _issue(ERROR, f"{xpath}.columns", f"unknown column {column!r}")
                    )
        elif not columns:
            issues.append(
                _issue(WARNING, f"{xpath}.columns", "expression-only index has no columns")
            )
        for key in ("unique", "primary", "partial"):
            if not isinstance(entry.get(key), bool):
                issues.append(_issue(ERROR, f"{xpath}.{key}", "expected a boolean"))
        if entry.get("primary") and list(columns) != list(primary):
            issues.append(
                _issue(ERROR, f"{xpath}.columns", "primary index must match primaryKey")
            )
        if entry.get("partial") and not entry.get("predicate") and not entry.get("definition"):
            issues.append(
                _issue(WARNING, f"{xpath}.predicate", "partial index without a predicate")
            )


def _validate_foreign_keys(table, path, known, issues) -> None:
    keys = table.get("foreignKeys")
    if not isinstance(keys, list):
        issues.append(_issue(ERROR, f"{path}.foreignKeys", "expected a list"))
        return
    for index, entry in enumerate(keys):
        fpath = f"{path}.foreignKeys[{index}]"
        if not isinstance(entry, dict):
            issues.append(_issue(ERROR, fpath, "expected a dict"))
            continue
        columns = entry.get("columns")
        if not isinstance(columns, list) or not columns:
            issues.append(_issue(ERROR, f"{fpath}.columns", "expected a non-empty list"))
            continue
        for column in columns:
            if column not in known:
                issues.append(_issue(ERROR, f"{fpath}.columns", f"unknown column {column!r}"))
        referenced = entry.get("referencedTable")
        if not isinstance(referenced, str) or not referenced:
            issues.append(
                _issue(ERROR, f"{fpath}.referencedTable", "must be a non-empty string")
            )
        referenced_columns = entry.get("referencedColumns")
        if not isinstance(referenced_columns, list):
            issues.append(_issue(ERROR, f"{fpath}.referencedColumns", "expected a list"))
        elif referenced_columns and len(referenced_columns) != len(columns):
            issues.append(
                _issue(
                    ERROR,
                    f"{fpath}.referencedColumns",
                    "must have the same length as columns when it is set",
                )
            )
        if entry.get("onUpdate") not in _ACTIONS or entry.get("onDelete") not in _ACTIONS:
            issues.append(
                _issue(ERROR, fpath, f"referential actions must be one of {sorted(_ACTIONS)}")
            )
        if entry.get("match") not in _MATCHES:
            issues.append(_issue(ERROR, f"{fpath}.match", "unsupported MATCH value"))


def _validate_cross_references(tables, issues) -> None:
    known: dict[tuple[str, str], set[str]] = {}
    for table in tables:
        if not isinstance(table, dict) or not isinstance(table.get("name"), str):
            continue
        columns = table.get("columns")
        names = {
            column["name"]
            for column in (columns if isinstance(columns, list) else [])
            if isinstance(column, dict) and isinstance(column.get("name"), str)
        }
        known[(table.get("schema") or "", table["name"])] = names

    for index, table in enumerate(tables):
        if not isinstance(table, dict):
            continue
        for fk_index, entry in enumerate(table.get("foreignKeys") or []):
            if not isinstance(entry, dict):
                continue
            target = (entry.get("referencedSchema") or table.get("schema") or "", str(entry.get("referencedTable")))
            path = f"$.tables[{index}].foreignKeys[{fk_index}]"
            if target not in known:
                issues.append(
                    _issue(
                        WARNING,
                        path,
                        f"references {target[1]!r}, which is not in this schema "
                        "(a different schema, or excluded from the read)",
                    )
                )
                continue
            for column in entry.get("referencedColumns") or []:
                if column not in known[target]:
                    issues.append(
                        _issue(ERROR, f"{path}.referencedColumns", f"unknown column {column!r}")
                    )
