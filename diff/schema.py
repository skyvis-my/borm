"""Canonical schema model and tolerant parser for Bloodflow schema diffs.

Accepted document shape (PLAN.md scope 13)::

    {
      "dialect": "sqlite" | "postgresql",
      "tables": [
        {
          "name": "user",
          "schema": "public",              # optional, PostgreSQL only
          "columns": [
            {"name": "id", "type": "integer", "nullable": false, "default": null},
            {"name": "email", "type": "varchar(255)", "nullable": true,
             "default": {"literal": ""}, "primaryKey": true, "unique": true}
          ],
          "primaryKey": ["id"] | {"name": "pk", "columns": ["id"]},
          "indexes": [{"name": "ix", "columns": ["email"], "unique": true, "where": "..."}],
          "foreignKeys": [{"name": "fk", "columns": ["author_id"],
                           "references": {"table": "user", "columns": ["id"]},
                           "onDelete": "cascade"}]
        }
      ]
    }

Optional aliases are accepted so the same parser can read Drizzle journal
snapshots and hand written files: ``notNull`` (inverts ``nullable``),
``primaryKey`` as a column flag, ``unique`` as a column flag or as a table level
``uniqueConstraints`` list, ``autoIncrement``/``identity``, ``references`` as a
bare table name, and ``onDelete``/``on_delete``.

Unknown keys are ignored. Anything structurally wrong raises :class:`SchemaError`
(a :class:`ValueError`) carrying a JSON-path style location.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

SQLITE = "sqlite"
POSTGRES = "postgresql"

_DIALECT_ALIASES = {
    "sqlite": SQLITE,
    "d1": SQLITE,
    "libsql": SQLITE,
    "bun-sqlite": SQLITE,
    "better-sqlite3": SQLITE,
    "turso": SQLITE,
    "postgres": POSTGRES,
    "pg": POSTGRES,
    "postgresql": POSTGRES,
    "neon": POSTGRES,
    "supabase": POSTGRES,
}

_ON_ACTIONS = {
    "no action": "NO ACTION",
    "noaction": "NO ACTION",
    "restrict": "RESTRICT",
    "cascade": "CASCADE",
    "set null": "SET NULL",
    "setnull": "SET NULL",
    "set default": "SET DEFAULT",
    "setdefault": "SET DEFAULT",
}

# Identifiers are interpolated into generated SQL, so they must never carry a
# quote character, whitespace-embedded statements or a namespace separator.
_UNSAFE_IDENT = re.compile(r"""["'`\[\];\\\s.]""")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SchemaError(ValueError):
    """Raised when a schema document cannot be understood."""


def normalize_dialect(value: Any) -> str:
    if value is None:
        raise SchemaError('schema is missing required key "dialect"')
    if not isinstance(value, str):
        raise SchemaError(f'schema "dialect" must be a string, got {type(value).__name__}')
    key = value.strip().lower()
    if key not in _DIALECT_ALIASES:
        supported = ", ".join(sorted(_DIALECT_ALIASES))
        raise SchemaError(f'unsupported dialect {value!r}; expected one of: {supported}')
    return _DIALECT_ALIASES[key]


def check_identifier(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f'{where} must be a non-empty string, got {value!r}')
    name = value.strip()
    if _CONTROL.search(name) or _UNSAFE_IDENT.search(name):
        raise SchemaError(
            f"{where} {value!r} is not a safe identifier "
            "(quotes, whitespace, dots and control characters are not allowed)"
        )
    return name


def _as_bool(value: Any, where: str, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "t", "yes", "y", "1"):
            return True
        if lowered in ("false", "f", "no", "n", "0"):
            return False
    raise SchemaError(f'{where} must be a boolean, got {value!r}')


# --------------------------------------------------------------------------
# defaults
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Default:
    """A column default, kept structured so it can be rendered per dialect.

    ``kind == "expr"`` stores raw SQL text (``now()``, ``nextval(...)``).
    ``kind == "literal"`` stores a Python value that is quoted/typed per dialect.
    """

    kind: str
    value: Any

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.value!r}"

    def sql(self, dialect: str) -> str:
        if self.kind == "expr":
            return str(self.value)
        return literal_sql(self.value, dialect)

    def __str__(self) -> str:  # pragma: no cover - debugging helper
        return self.key


def literal_sql(value: Any, dialect: str) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE") if dialect == POSTGRES else ("1" if value else "0")
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    if isinstance(value, (list, tuple)):
        array = ",".join(literal_sql(item, dialect) for item in value)
        return f"ARRAY[{array}]" if dialect == POSTGRES else _quote_string("{" + ",".join(str(i) for i in value) + "}")
    if isinstance(value, Mapping):
        return _quote_string(json.dumps(value, separators=(",", ":"), sort_keys=True))
    # Expressions enter through Default("expr", ...). Explicit string literals
    # must stay quoted even if their contents happen to be a SQL keyword.
    return _quote_string(str(value))


def _quote_string(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _parse_default(value: Any, where: str) -> Default | None:
    if value is None:
        return None
    if isinstance(value, Default):
        return value
    if isinstance(value, Mapping):
        if "expr" in value:
            expr = value["expr"]
            if not isinstance(expr, str) or not expr.strip():
                raise SchemaError(f'{where}."expr" must be non-empty SQL text')
            return Default("expr", expr.strip())
        if "literal" in value:
            return Default("literal", value["literal"])
        if "value" in value:
            return Default("literal", value["value"])
        raise SchemaError(f'{where} must be an object with "expr" or "literal"')
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise SchemaError(f"{where} is an empty expression; use {{'literal': ''}} for an empty string")
        return Default("expr", text)
    return Default("literal", value)


# --------------------------------------------------------------------------
# model
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool = True
    default: Default | None = None
    auto_increment: bool = False

    def document(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": self.type, "nullable": self.nullable}
        if self.default is not None:
            out["default"] = {self.default.kind: self.default.value}
        if self.auto_increment:
            out["autoIncrement"] = True
        return out


@dataclass(frozen=True)
class Index:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    where: str | None = None

    @property
    def signature(self) -> tuple:
        return (tuple(c.lower() for c in self.columns), self.unique, (self.where or "").strip().lower())

    def document(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "columns": list(self.columns), "unique": self.unique}
        if self.where:
            out["where"] = self.where
        return out


@dataclass(frozen=True)
class PrimaryKey:
    columns: tuple[str, ...]
    name: str | None = None

    @property
    def signature(self) -> tuple:
        return tuple(c.lower() for c in self.columns)


@dataclass(frozen=True)
class ForeignKey:
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]
    name: str | None = None
    on_delete: str | None = None
    on_update: str | None = None

    @property
    def signature(self) -> tuple:
        return (
            tuple(c.lower() for c in self.columns),
            self.ref_table.lower(),
            tuple(c.lower() for c in self.ref_columns),
            (self.on_delete or "NO ACTION").upper(),
            (self.on_update or "NO ACTION").upper(),
        )

    def document(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "columns": list(self.columns),
            "references": {"table": self.ref_table, "columns": list(self.ref_columns)},
        }
        if self.name:
            out["name"] = self.name
        if self.on_delete:
            out["onDelete"] = self.on_delete.lower()
        if self.on_update:
            out["onUpdate"] = self.on_update.lower()
        return out


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    schema: str | None = None
    primary_key: PrimaryKey | None = None
    indexes: tuple[Index, ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()

    def column(self, name: str) -> Column | None:
        lowered = name.lower()
        return next((c for c in self.columns if c.name.lower() == lowered), None)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def document(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "columns": [c.document() for c in self.columns]}
        if self.schema:
            out["schema"] = self.schema
        if self.primary_key:
            out["primaryKey"] = {"columns": list(self.primary_key.columns)}
            if self.primary_key.name:
                out["primaryKey"]["name"] = self.primary_key.name
        else:
            for column, doc in zip(self.columns, out["columns"]):
                if self.is_primary_column(column.name):
                    doc["primaryKey"] = True
        if self.indexes:
            out["indexes"] = [i.document() for i in self.indexes]
        if self.foreign_keys:
            out["foreignKeys"] = [f.document() for f in self.foreign_keys]
        return out

    def is_primary_column(self, name: str) -> bool:
        return bool(self.primary_key) and any(c.lower() == name.lower() for c in self.primary_key.columns)


@dataclass(frozen=True)
class Schema:
    dialect: str
    tables: tuple[Table, ...]

    def table(self, name: str) -> Table | None:
        lowered = name.lower()
        return next((t for t in self.tables if t.name.lower() == lowered), None)

    @property
    def table_names(self) -> tuple[str, ...]:
        return tuple(t.name for t in self.tables)

    def document(self) -> dict[str, Any]:
        return {"dialect": self.dialect, "tables": [t.document() for t in self.tables]}

    def replace_tables(self, tables: Sequence[Table]) -> "Schema":
        return replace(self, tables=tuple(tables))


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


def _column_refs(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (check_identifier(value, f"{where} column"),)
    if not isinstance(value, Sequence):
        raise SchemaError(f"{where} must be a list of column names")
    out = []
    for i, item in enumerate(value):
        if isinstance(item, str):
            out.append(check_identifier(item, f"{where}[{i}]"))
        elif isinstance(item, Mapping):
            for key in ("name", "path", "column", "expression"):
                if item.get(key):
                    out.append(check_identifier(item[key], f"{where}[{i}].{key}"))
                    break
            else:
                raise SchemaError(f"{where}[{i}] has no column name")
        else:
            raise SchemaError(f"{where}[{i}] must be a column name")
    return tuple(out)


def parse_column(raw: Any, where: str) -> Column:
    if isinstance(raw, str):
        # "id integer" / "name text" shorthand.
        parts = raw.strip().split(None, 1)
        if not parts:
            raise SchemaError(f"{where} is empty")
        raw = {"name": parts[0], "type": parts[1] if len(parts) > 1 else "text"}
    if not isinstance(raw, Mapping):
        raise SchemaError(f"{where} must be an object")
    name = check_identifier(raw.get("name"), f'{where}."name"')
    type_value = raw.get("type", raw.get("dataType", raw.get("data_type")))
    if type_value is None:
        raise SchemaError(f'{where}."type" is required')
    if not isinstance(type_value, str) or not type_value.strip():
        raise SchemaError(f'{where}."type" must be a non-empty string, got {type_value!r}')
    type_text = re.sub(r"\s+", " ", type_value.strip())

    if "nullable" in raw:
        nullable = _as_bool(raw["nullable"], f'{where}."nullable"', default=True)
    elif "notNull" in raw or "not_null" in raw:
        nullable = not _as_bool(raw.get("notNull", raw.get("not_null")), f'{where}."notNull"', default=False)
    else:
        nullable = True

    auto_increment = _as_bool(
        raw.get("autoIncrement", raw.get("auto_increment", raw.get("identity"))),
        f'{where}."autoIncrement"',
    )
    return Column(
        name=name,
        type=type_text,
        nullable=nullable,
        default=_parse_default(raw.get("default", raw.get("defaultValue")), f'{where}."default"'),
        auto_increment=auto_increment,
    )


def _named_collection(raw: Any, where: str) -> list[Mapping[str, Any]]:
    """Accept ``[{...}]``, ``{"name": {...}}`` or ``null``."""
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        items = []
        for key, value in raw.items():
            value = dict(value) if isinstance(value, Mapping) else {"definition": value}
            value.setdefault("name", key)
            items.append(value)
        return items
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        out = []
        for item in raw:
            if isinstance(item, Mapping):
                out.append(item)
            elif isinstance(item, (list, tuple)):
                out.append({"columns": list(item)})
            else:
                raise SchemaError(f"{where} entries must be objects")
        return out
    raise SchemaError(f"{where} must be a list or object")


def parse_primary_key(raw: Any, where: str) -> PrimaryKey | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        columns = _column_refs(raw.get("columns", raw.get("column")), f'{where}."columns"')
        name = raw.get("name")
    else:
        columns = _column_refs(raw, where)
        name = None
    if not columns:
        return None
    return PrimaryKey(columns=columns, name=check_identifier(name, f'{where}."name"') if name else None)


def derive_index_name(table: str, columns: Sequence[str], unique: bool) -> str:
    stem = "_".join(columns).lower()
    kind = "unique" if unique else "index"
    candidate = f"{table}_{stem}_{kind}"
    return truncate_identifier(candidate)


def truncate_identifier(name: str, limit: int = 63) -> str:
    if len(name) <= limit:
        return name
    import hashlib

    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return f"{name[: limit - 9]}_{digest}"


def parse_indexes(raw: Any, table_name: str, where: str) -> tuple[Index, ...]:
    indexes: list[Index] = []
    seen: dict[tuple, str] = {}
    for i, item in enumerate(_named_collection(raw, f'{where}."indexes"')):
        # The catalog also lists the index owned by the primary key.
        if item.get("origin") == "primary" and item.get("primary") is True:
            continue
        entry_where = f'{where}."indexes"[{i}]'
        columns = _column_refs(item.get("columns", item.get("cols")), entry_where)
        if not columns:
            raise SchemaError(f'{entry_where}."columns" must list at least one column')
        unique = _as_bool(item.get("unique", item.get("isUnique")), f'{entry_where}."unique"')
        name = item.get("name")
        name = check_identifier(name, f'{entry_where}."name"') if name else derive_index_name(table_name, columns, unique)
        clause = item.get("where", item.get("predicate"))
        if clause is not None and not isinstance(clause, str):
            raise SchemaError(f'{entry_where}."where" must be a string')
        signature = (tuple(c.lower() for c in columns), unique, (clause or "").strip().lower())
        if signature in seen:
            continue
        if name.lower() in {n.lower() for n in seen.values()}:
            raise SchemaError(f'{entry_where}."name" {name!r} is duplicated on table {table_name!r}')
        seen[signature] = name
        indexes.append(Index(name=name, columns=columns, unique=unique, where=(clause or None)))
    return tuple(indexes)


def parse_foreign_keys(raw: Any, table_name: str, where: str) -> tuple[ForeignKey, ...]:
    fks: list[ForeignKey] = []
    seen: dict[tuple, str] = {}
    for i, item in enumerate(_named_collection(raw, f'{where}."foreignKeys"')):
        entry_where = f'{where}."foreignKeys"[{i}]'
        columns = _column_refs(item.get("columns", item.get("column")), entry_where)
        if not columns:
            raise SchemaError(f'{entry_where}."columns" must list at least one column')
        ref = (
            item.get("references")
            or item.get("reference")
            or item.get("foreignKey")
            or item.get("refTable")
        )
        if isinstance(ref, Mapping):
            ref_table = ref.get("table", ref.get("foreignTable", ref.get("name")))
            ref_columns = _column_refs(
                ref.get("columns", ref.get("foreignColumns")), f'{entry_where}."references"'
            )
        elif isinstance(ref, str):
            ref_table, ref_columns = ref, ()
        else:
            ref_table = item.get("referenceTable", item.get("referencedTable", item.get("table")))
            ref_columns = _column_refs(
                item.get("referenceColumns", item.get("referencedColumns", item.get("foreignColumns"))), f'{entry_where}."columns"'
            )
        if not ref_table:
            raise SchemaError(f"{entry_where} does not say which table it references")
        ref_table = check_identifier(ref_table, f'{entry_where}."references.table"')
        name = item.get("name")
        name = check_identifier(name, f'{entry_where}."name"') if name else None
        on_delete = _on_action(item.get("onDelete", item.get("on_delete", item.get("delete"))), f'{entry_where}."onDelete"')
        on_update = _on_action(item.get("onUpdate", item.get("on_update", item.get("update"))), f'{entry_where}."onUpdate"')
        fk = ForeignKey(
            columns=columns, ref_table=ref_table, ref_columns=ref_columns,
            name=name, on_delete=on_delete, on_update=on_update,
        )
        if fk.signature in seen:
            continue
        seen[fk.signature] = name or ""
        fks.append(fk)
    return tuple(fks)


def _on_action(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SchemaError(f"{where} must be a string")
    key = re.sub(r"\s+", " ", value.strip().lower().replace("_", " "))
    if key not in _ON_ACTIONS:
        raise SchemaError(f"{where} {value!r} is not a valid referential action")
    return _ON_ACTIONS[key]


def parse_table(raw: Any, where: str, dialect: str) -> Table:
    if isinstance(raw, Mapping) and set(raw) == {"columns"}:
        raise SchemaError(f"{where} is missing \"name\"")
    if not isinstance(raw, Mapping):
        raise SchemaError(f"{where} must be an object")
    name = check_identifier(raw.get("name", raw.get("tableName")), f'{where}."name"')
    schema_name = raw.get("schema", raw.get("namespace"))
    if schema_name is not None:
        schema_name = check_identifier(schema_name, f'{where}."schema"')
        if dialect != POSTGRES:
            schema_name = None

    columns = tuple(parse_column(c, f'{where}."columns"[{i}]') for i, c in enumerate(raw.get("columns") or ()))
    if not columns:
        raise SchemaError(f"table {name!r} must declare at least one column")
    lowered = [c.name.lower() for c in columns]
    for dup in {n for n in lowered if lowered.count(n) > 1}:
        raise SchemaError(f"table {name!r} has duplicate column {dup!r}")
    by_name = {c.name.lower(): c for c in columns}
    raw_columns = {
        check_identifier(item.get("name"), "column name").lower(): item
        for item in (raw.get("columns") or ())
        if isinstance(item, Mapping) and item.get("name")
    }
    column_flag = {
        key: (_as_bool(item.get("primaryKey"), f'column {key!r}."primaryKey"'), _as_bool(item.get("unique"), f'column {key!r}."unique"'))
        for key, item in raw_columns.items()
    }

    pk_raw = raw.get("primaryKey", raw.get("primary_key"))
    if isinstance(pk_raw, Mapping) and "columns" not in pk_raw and "column" not in pk_raw and pk_raw.get("name"):
        pk_raw = pk_raw.get("columns")
    primary_key = parse_primary_key(pk_raw, f'{where}."primaryKey"')
    if primary_key is None:
        flagged = tuple(c.name for c in columns if column_flag.get(c.name.lower(), (False, False))[0])
        if flagged:
            primary_key = PrimaryKey(columns=flagged)
    if primary_key:
        for column in primary_key.columns:
            if column.lower() not in by_name:
                raise SchemaError(f"table {name!r} primary key references unknown column {column!r}")

    if dialect == POSTGRES and primary_key and not primary_key.name:
        for index in _named_collection(raw.get("indexes"), f'{where}."indexes"'):
            if index.get("primary") and index.get("origin") == "primary" and index.get("constraint"):
                constraint = check_identifier(index["constraint"], "primary key constraint")
                primary_key = PrimaryKey(columns=primary_key.columns, name=constraint)
                break

    unique_extra: list[dict[str, Any]] = []
    for column in columns:
        if column_flag.get(column.name.lower(), (False, False))[1]:
            unique_extra.append({
                "columns": [column.name],
                "unique": True,
                "name": f"{name}_{column.name.lower()}_unique",
            })
    for item in _named_collection(raw.get("uniqueConstraints", raw.get("unique")), f'{where}."uniqueConstraints"'):
        columns_u = _column_refs(item.get("columns", item.get("column")), "uniqueConstraint")
        if columns_u:
            unique_extra.append({
                "columns": list(columns_u),
                "unique": True,
                "name": item.get("name") or f"{name}_{'_'.join(c.lower() for c in columns_u)}_unique",
            })

    indexes = list(parse_indexes(raw.get("indexes"), name, where))
    index_names = {i.name.lower() for i in indexes}
    for extra in unique_extra:
        if extra["name"].lower() in index_names:
            continue
        parsed = parse_indexes([extra], name, where)
        indexes.extend(parsed)
        index_names.add(extra["name"].lower())

    for index in indexes:
        for column in index.columns:
            if column.lower() not in by_name:
                raise SchemaError(f"index {index.name!r} on table {name!r} references unknown column {column!r}")

    foreign_keys = list(parse_foreign_keys(raw.get("foreignKeys", raw.get("foreign_key")), name, where))
    for fk in foreign_keys:
        for column in fk.columns:
            if column.lower() not in by_name:
                raise SchemaError(f"foreign key on table {name!r} references unknown column {column!r}")

    _validate_auto_increment(name, columns, primary_key, dialect)

    return Table(
        name=name,
        columns=columns,
        schema=schema_name,
        primary_key=primary_key,
        indexes=tuple(indexes),
        foreign_keys=tuple(foreign_keys),
    )


def _validate_auto_increment(table: str, columns: tuple[Column, ...], pk: PrimaryKey | None, dialect: str) -> None:
    from .typenorm import integer_family

    for column in columns:
        if not column.auto_increment:
            continue
        if not integer_family(dialect, column.type):
            raise SchemaError(
                f"table {table!r}: autoIncrement on {column.name!r} needs an integer type, "
                f"got {column.type!r}"
            )
        if dialect != SQLITE:
            continue
        single_pk = bool(pk) and len(pk.columns) == 1 and pk.columns[0].lower() == column.name.lower()
        if not single_pk:
            raise SchemaError(
                f"table {table!r}: SQLite AUTOINCREMENT requires an INTEGER PRIMARY KEY column"
            )
        if column.nullable:
            raise SchemaError(f"table {table!r}: AUTOINCREMENT column {column.name!r} must be NOT NULL")


def parse_schema(document: Any) -> Schema:
    """Parse and validate a schema document, ``Schema`` or JSON string."""
    if isinstance(document, Schema):
        return document
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except json.JSONDecodeError as exc:  # pragma: no cover - surfaced message
            raise SchemaError(f"schema is not valid JSON: {exc}") from exc
    if not isinstance(document, Mapping):
        raise SchemaError(f"schema must be an object, got {type(document).__name__}")
    dialect = normalize_dialect(document.get("dialect"))
    tables_raw = document.get("tables")
    if tables_raw is None:
        tables_raw = ()
    if isinstance(tables_raw, Mapping):
        tables_raw = [dict(v, name=k) if isinstance(v, Mapping) else v for k, v in tables_raw.items()]
    if not isinstance(tables_raw, Sequence):
        raise SchemaError('"tables" must be a list')

    tables = tuple(parse_table(t, f"tables[{i}]", dialect) for i, t in enumerate(tables_raw))
    lowered = [t.name.lower() for t in tables]
    for dup in {n for n in lowered if lowered.count(n) > 1}:
        raise SchemaError(f"duplicate table {dup!r} in schema")

    by_name = {t.name.lower(): t for t in tables}
    resolved = []
    for table in tables:
        foreign_keys = []
        for fk in table.foreign_keys:
            target = by_name.get(fk.ref_table.lower())
            if target is None:
                foreign_keys.append(fk)  # managed outside this document; must already exist
                continue
            columns = fk.ref_columns
            if not columns:
                if target.primary_key is None:
                    raise SchemaError(
                        f"foreign key on {table.name!r}.{fk.columns[0]!r} targets {fk.ref_table!r} "
                        "with no columns and that table has no primary key"
                    )
                columns = target.primary_key.columns
            for column in columns:
                if column.lower() not in {c.lower() for c in target.column_names}:
                    raise SchemaError(
                        f"foreign key from {table.name!r}.{fk.columns[0]!r} targets unknown column "
                        f"{fk.ref_table!r}.{column!r}"
                    )
            foreign_keys.append(replace(fk, ref_columns=columns))
        resolved.append(replace(table, foreign_keys=tuple(foreign_keys)))
    return Schema(dialect=dialect, tables=tuple(resolved))
