"""Canonical snapshot model.

The model is the single source of truth for serialization: every value that
``snapshots.dumps`` writes comes from ``to_dict`` here, so determinism only has to
be proved in one place. Identity of a table is its ``(schema, name)`` pair; a
column's identity is its position inside the table's ``columns`` list, which is
declaration order and therefore preserved rather than sorted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .errors import (
    DuplicateEntityError,
    InvalidReferenceError,
    MalformedSnapshotError,
    UnsupportedDialectError,
)

SUPPORTED_DIALECTS = ("postgresql", "sqlite", "mysql")

FORMAT_NAME = "bloodflow.snapshot"
FORMAT_VERSION = 1

#: Components a rename path must carry, by kind. A rename names an entity in full, so
#: the arity says which kind it is as well.
RENAME_ARITY = {"schema": 1, "table": 2, "column": 3}

NO_ACTION = "NO ACTION"
REFERENTIAL_ACTIONS = (
    "NO ACTION",
    "RESTRICT",
    "CASCADE",
    "SET NULL",
    "SET DEFAULT",
)


def _expect_dict(value: Any, entity: str, path: str | None) -> dict:
    if not isinstance(value, dict):
        raise MalformedSnapshotError(
            f"expected an object, got {_kind(value)}", entity=entity, path=path
        )
    return value


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (int, float)):
        return "number"
    return "string"


def _str(value: Any, name: str, entity: str, path: str | None, *, required: bool = True) -> str | None:
    if value is None:
        if required:
            raise MalformedSnapshotError(
                f"'{name}' is required and must be a string", entity=entity, field=name, path=path
            )
        return None
    if not isinstance(value, str):
        raise MalformedSnapshotError(
            f"'{name}' must be a string, got {_kind(value)}", entity=entity, field=name, path=path
        )
    if required and value == "":
        raise MalformedSnapshotError(f"'{name}' must not be empty", entity=entity, field=name, path=path)
    return value


def _bool(value: Any, name: str, entity: str, path: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise MalformedSnapshotError(
            f"'{name}' must be a boolean, got {_kind(value)}", entity=entity, field=name, path=path
        )
    return value


def _strlist(value: Any, name: str, entity: str, path: str | None) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise MalformedSnapshotError(
            f"'{name}' must be an array of strings", entity=entity, field=name, path=path
        )
    return list(value)


def _opt_int(value: Any, name: str, entity: str, path: str | None) -> int | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    raise MalformedSnapshotError(
        f"'{name}' must be an integer, got {_kind(value)}", entity=entity, field=name, path=path
    )


@dataclass
class Column:
    name: str
    type: str
    nullable: bool = True
    default: Any = None
    type_schema: str | None = None
    dimensions: int | None = None
    autoincrement: bool | None = None
    is_unique: bool | None = None
    unique_name: str | None = None
    nulls_not_distinct: bool | None = None
    generated: dict | None = None
    identity: dict | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "default": self.default,
        }
        if self.type_schema is not None:
            out["typeSchema"] = self.type_schema
        if self.dimensions:
            out["dimensions"] = self.dimensions
        if self.autoincrement:
            out["autoincrement"] = True
        if self.is_unique is not None:
            out["isUnique"] = self.is_unique
        if self.unique_name is not None:
            out["uniqueName"] = self.unique_name
        if self.nulls_not_distinct is not None:
            out["nullsNotDistinct"] = self.nulls_not_distinct
        if self.generated is not None:
            out["generated"] = {
                "kind": self.generated["kind"],
                "as": self.generated["as"],
            }
        if self.identity is not None:
            out["identity"] = {k: self.identity[k] for k in sorted(self.identity)}
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Column":
        data = _expect_dict(raw, "column", path)
        name = _str(data.get("name"), "name", "column", path)
        ctype = _str(data.get("type"), "type", "column", path)
        generated = data.get("generated")
        identity = data.get("identity")
        return cls(
            name=name,
            type=ctype,
            nullable=_bool(data.get("nullable"), "nullable", "column", path, default=True),
            default=data.get("default"),
            type_schema=_str(data.get("typeSchema"), "typeSchema", "column", path, required=False),
            dimensions=_opt_int(data.get("dimensions"), "dimensions", "column", path),
            autoincrement=data.get("autoincrement") or None,
            is_unique=data.get("isUnique"),
            unique_name=_str(data.get("uniqueName"), "uniqueName", "column", path, required=False),
            nulls_not_distinct=data.get("nullsNotDistinct"),
            generated=(
                {
                    "kind": _str(_expect_dict(generated, "generated", path).get("kind"), "kind", "generated", path),
                    "as": _str(_expect_dict(generated, "generated", path).get("as"), "as", "generated", path),
                }
                if generated is not None
                else None
            ),
            identity=dict(_expect_dict(identity, "identity", path)) if identity is not None else None,
        )


@dataclass
class IndexColumn:
    expression: str
    is_expression: bool = False
    ascending: bool = True
    nulls_first: bool = False
    opclass: str | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "expression": self.expression,
            "isExpression": self.is_expression,
            "ascending": self.ascending,
            "nullsFirst": self.nulls_first,
        }
        if self.opclass is not None:
            out["opclass"] = self.opclass
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "IndexColumn":
        if isinstance(raw, str):
            return cls(expression=raw)
        data = _expect_dict(raw, "index column", path)
        return cls(
            expression=_str(data.get("expression"), "expression", "index column", path),
            is_expression=_bool(data.get("isExpression"), "isExpression", "index column", path),
            ascending=_bool(data.get("ascending"), "ascending", "index column", path, default=True),
            nulls_first=_bool(data.get("nullsFirst"), "nullsFirst", "index column", path),
            opclass=_str(data.get("opclass"), "opclass", "index column", path, required=False),
        )


@dataclass
class Index:
    name: str
    columns: list[IndexColumn] = field(default_factory=list)
    unique: bool = False
    where: str | None = None
    method: str | None = None
    concurrently: bool | None = None
    with_: dict | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "columns": [c.to_dict() for c in self.columns],
            "unique": self.unique,
        }
        if self.where is not None:
            out["where"] = self.where
        if self.method is not None:
            out["method"] = self.method
        if self.concurrently:
            out["concurrently"] = True
        if self.with_:
            out["with"] = dict(sorted(self.with_.items()))
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Index":
        data = _expect_dict(raw, "index", path)
        with_ = data.get("with")
        return cls(
            name=_str(data.get("name"), "name", "index", path),
            columns=[IndexColumn.from_dict(c, path) for c in (data.get("columns") or [])],
            unique=_bool(data.get("unique"), "unique", "index", path),
            where=data.get("where"),
            method=data.get("method"),
            concurrently=data.get("concurrently") or None,
            with_=dict(_expect_dict(with_, "with", path)) if with_ else None,
        )


@dataclass
class PrimaryKey:
    name: str | None
    columns: list[str]
    explicit: bool = False

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"columns": list(self.columns)}
        if self.name is not None:
            out["name"] = self.name
        if self.explicit:
            out["explicit"] = True
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "PrimaryKey":
        data = _expect_dict(raw, "primaryKey", path)
        columns = _strlist(data.get("columns"), "columns", "primaryKey", path)
        if not columns:
            raise MalformedSnapshotError(
                "'columns' must list at least one column", entity="primaryKey", field="columns", path=path
            )
        return cls(
            name=_str(data.get("name"), "name", "primaryKey", path, required=False),
            columns=columns,
            explicit=_bool(data.get("explicit"), "explicit", "primaryKey", path),
        )


@dataclass
class ForeignKey:
    name: str
    columns: list[str]
    referenced_table: str
    referenced_columns: list[str]
    referenced_schema: str | None = None
    on_delete: str = NO_ACTION
    on_update: str = NO_ACTION

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "columns": list(self.columns),
            "referencedTable": self.referenced_table,
            "referencedColumns": list(self.referenced_columns),
            "onDelete": self.on_delete,
            "onUpdate": self.on_update,
        }
        if self.referenced_schema is not None:
            out["referencedSchema"] = self.referenced_schema
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "ForeignKey":
        data = _expect_dict(raw, "foreignKey", path)
        return cls(
            name=_str(data.get("name"), "name", "foreignKey", path),
            columns=_strlist(data.get("columns"), "columns", "foreignKey", path),
            referenced_table=_str(data.get("referencedTable"), "referencedTable", "foreignKey", path),
            referenced_columns=_strlist(
                data.get("referencedColumns"), "referencedColumns", "foreignKey", path
            ),
            referenced_schema=_str(
                data.get("referencedSchema"), "referencedSchema", "foreignKey", path, required=False
            ),
            on_delete=_normalize_action(data.get("onDelete"), "onDelete", path),
            on_update=_normalize_action(data.get("onUpdate"), "onUpdate", path),
        )


def _normalize_action(value: Any, name: str, path: str | None) -> str:
    if value is None:
        return NO_ACTION
    if not isinstance(value, str):
        raise MalformedSnapshotError(
            f"'{name}' must be a string, got {_kind(value)}", entity="foreignKey", field=name, path=path
        )
    normalized = " ".join(value.strip().upper().split())
    if normalized not in REFERENTIAL_ACTIONS:
        raise MalformedSnapshotError(
            f"'{name}' must be one of {', '.join(REFERENTIAL_ACTIONS)}, got {value!r}",
            entity="foreignKey",
            field=name,
            path=path,
        )
    return normalized


@dataclass
class UniqueConstraint:
    name: str
    columns: list[str]
    nulls_not_distinct: bool | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name, "columns": list(self.columns)}
        if self.nulls_not_distinct is not None:
            out["nullsNotDistinct"] = self.nulls_not_distinct
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "UniqueConstraint":
        data = _expect_dict(raw, "uniqueConstraint", path)
        return cls(
            name=_str(data.get("name"), "name", "uniqueConstraint", path),
            columns=_strlist(data.get("columns"), "columns", "uniqueConstraint", path),
            nulls_not_distinct=data.get("nullsNotDistinct"),
        )


@dataclass
class CheckConstraint:
    name: str
    value: str

    def to_dict(self) -> dict:
        return {"name": self.name, "value": self.value}

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "CheckConstraint":
        data = _expect_dict(raw, "checkConstraint", path)
        return cls(
            name=_str(data.get("name"), "name", "checkConstraint", path),
            value=_str(data.get("value"), "value", "checkConstraint", path),
        )


@dataclass
class Table:
    name: str
    schema: str | None = None
    columns: list[Column] = field(default_factory=list)
    primaryKey: PrimaryKey | None = None
    indexes: list[Index] = field(default_factory=list)
    foreignKeys: list[ForeignKey] = field(default_factory=list)
    uniqueConstraints: list[UniqueConstraint] = field(default_factory=list)
    checkConstraints: list[CheckConstraint] = field(default_factory=list)
    is_rls_enabled: bool | None = None

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    @property
    def column_names(self) -> set[str]:
        return {c.name for c in self.columns}

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    def index(self, name: str) -> Index | None:
        return next((i for i in self.indexes if i.name == name), None)

    def __post_init__(self) -> None:
        """Put every collection that is not identity-ordered into canonical order.

        Columns keep declaration order; the rest are keyed by name, so a table built from a
        document that listed them differently compares and serializes identically.
        """
        self.indexes = sorted(self.indexes, key=lambda i: i.name)
        self.foreignKeys = sorted(self.foreignKeys, key=lambda f: f.name)
        self.uniqueConstraints = sorted(self.uniqueConstraints, key=lambda u: u.name)
        self.checkConstraints = sorted(self.checkConstraints, key=lambda c: c.name)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "schema": self.schema,
            "columns": [c.to_dict() for c in self.columns],
            "primaryKey": self.primaryKey.to_dict() if self.primaryKey else None,
            "indexes": [i.to_dict() for i in self.indexes],
            "foreignKeys": [f.to_dict() for f in self.foreignKeys],
            "uniqueConstraints": [u.to_dict() for u in self.uniqueConstraints],
            "checkConstraints": [c.to_dict() for c in self.checkConstraints],
            "isRLSEnabled": bool(self.is_rls_enabled),
        }

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Table":
        data = _expect_dict(raw, "table", path)
        table = cls(
            name=_str(data.get("name"), "name", "table", path),
            schema=_str(data.get("schema"), "schema", "table", path, required=False),
            columns=[Column.from_dict(c, path) for c in (data.get("columns") or [])],
            primaryKey=(
                PrimaryKey.from_dict(data["primaryKey"], path) if data.get("primaryKey") else None
            ),
            indexes=[Index.from_dict(i, path) for i in (data.get("indexes") or [])],
            foreignKeys=[ForeignKey.from_dict(f, path) for f in (data.get("foreignKeys") or [])],
            uniqueConstraints=[
                UniqueConstraint.from_dict(u, path) for u in (data.get("uniqueConstraints") or [])
            ],
            checkConstraints=[
                CheckConstraint.from_dict(c, path) for c in (data.get("checkConstraints") or [])
            ],
            is_rls_enabled=data.get("isRLSEnabled"),
        )
        table.validate(path=path)
        return table

    def validate(self, *, path: str | None = None) -> None:
        where = f"table {self.qualified_name!r}"
        names = [c.name for c in self.columns]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise DuplicateEntityError(
                f"{where} declares columns more than once: {', '.join(duplicates)}",
                entity_type="columns",
                key=",".join(duplicates),
            )
        known = set(names)

        def require(columns: list[str], label: str, entity_type: str) -> None:
            missing = [c for c in columns if c not in known]
            if missing:
                raise InvalidReferenceError(
                    f"{where}: {label} references undeclared column(s) {', '.join(missing)}"
                )
            if not columns:
                raise MalformedSnapshotError(
                    f"{label} must list at least one column", entity=entity_type, path=path
                )

        if self.primaryKey:
            require(self.primaryKey.columns, "primary key", "pks")
        for index in self.indexes:
            for part in index.columns:
                if not part.is_expression and part.expression not in known:
                    raise InvalidReferenceError(
                        f"{where}: index {index.name!r} references undeclared column "
                        f"{part.expression!r}"
                    )
        for unique in self.uniqueConstraints:
            require(unique.columns, f"unique constraint {unique.name!r}", "uniques")
        for fk in self.foreignKeys:
            require(fk.columns, f"foreign key {fk.name!r}", "fks")
            if len(fk.columns) != len(fk.referenced_columns):
                raise MalformedSnapshotError(
                    f"{where}: foreign key {fk.name!r} maps "
                    f"{len(fk.columns)} column(s) onto {len(fk.referenced_columns)}",
                    entity="foreignKey",
                    field="referencedColumns",
                    path=path,
                )


@dataclass
class View:
    name: str
    schema: str | None = None
    definition: str | None = None
    materialized: bool = False
    is_existing: bool = False
    columns: list[Column] = field(default_factory=list)
    with_: dict | None = None
    using: str | None = None
    tablespace: str | None = None
    with_no_data: bool | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name,
            "schema": self.schema,
            "definition": self.definition,
            "materialized": self.materialized,
            "isExisting": self.is_existing,
        }
        if self.columns:
            out["columns"] = [c.to_dict() for c in self.columns]
        if self.with_:
            out["with"] = dict(sorted(self.with_.items()))
        if self.using is not None:
            out["using"] = self.using
        if self.tablespace is not None:
            out["tablespace"] = self.tablespace
        if self.with_no_data:
            out["withNoData"] = True
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "View":
        data = _expect_dict(raw, "view", path)
        with_ = data.get("with")
        return cls(
            name=_str(data.get("name"), "name", "view", path),
            schema=_str(data.get("schema"), "schema", "view", path, required=False),
            definition=data.get("definition"),
            materialized=_bool(data.get("materialized"), "materialized", "view", path),
            is_existing=_bool(data.get("isExisting"), "isExisting", "view", path),
            columns=[Column.from_dict(c, path) for c in (data.get("columns") or [])],
            with_=dict(_expect_dict(with_, "with", path)) if with_ else None,
            using=data.get("using"),
            tablespace=data.get("tablespace"),
            with_no_data=data.get("withNoData") or None,
        )


@dataclass
class EnumType:
    name: str
    schema: str | None = None
    values: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "schema": self.schema, "values": list(self.values)}

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "EnumType":
        data = _expect_dict(raw, "enum", path)
        return cls(
            name=_str(data.get("name"), "name", "enum", path),
            schema=_str(data.get("schema"), "schema", "enum", path, required=False),
            values=_strlist(data.get("values"), "values", "enum", path),
        )


@dataclass
class Sequence:
    name: str
    schema: str | None = None
    start_with: int | None = None
    increment_by: int | None = None
    min_value: int | None = None
    max_value: int | None = None
    cache_size: int | None = None
    cycle: bool | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name, "schema": self.schema}
        for key, value in (
            ("startWith", self.start_with),
            ("incrementBy", self.increment_by),
            ("minValue", self.min_value),
            ("maxValue", self.max_value),
            ("cacheSize", self.cache_size),
        ):
            if value is not None:
                out[key] = value
        if self.cycle is not None:
            out["cycle"] = self.cycle
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Sequence":
        data = _expect_dict(raw, "sequence", path)
        return cls(
            name=_str(data.get("name"), "name", "sequence", path),
            schema=_str(data.get("schema"), "schema", "sequence", path, required=False),
            start_with=_opt_int(data.get("startWith"), "startWith", "sequence", path),
            increment_by=_opt_int(data.get("incrementBy"), "incrementBy", "sequence", path),
            min_value=_opt_int(data.get("minValue"), "minValue", "sequence", path),
            max_value=_opt_int(data.get("maxValue"), "maxValue", "sequence", path),
            cache_size=_opt_int(data.get("cacheSize"), "cacheSize", "sequence", path),
            cycle=data.get("cycle"),
        )


@dataclass
class Role:
    name: str
    create_db: bool | None = None
    create_role: bool | None = None
    inherit: bool | None = None
    superuser: bool | None = None
    can_login: bool | None = None
    replication: bool | None = None
    bypass_rls: bool | None = None
    conn_limit: int | None = None
    password: str | None = None
    valid_until: str | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name}
        for key, value in (
            ("superuser", self.superuser),
            ("createDb", self.create_db),
            ("createRole", self.create_role),
            ("inherit", self.inherit),
            ("canLogin", self.can_login),
            ("replication", self.replication),
            ("bypassRls", self.bypass_rls),
            ("connLimit", self.conn_limit),
            ("password", self.password),
            ("validUntil", self.valid_until),
        ):
            if value is not None:
                out[key] = value
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Role":
        data = _expect_dict(raw, "role", path)
        return cls(
            name=_str(data.get("name"), "name", "role", path),
            create_db=data.get("createDb"),
            create_role=data.get("createRole"),
            inherit=data.get("inherit"),
            superuser=data.get("superuser"),
            can_login=data.get("canLogin"),
            replication=data.get("replication"),
            bypass_rls=data.get("bypassRls"),
            conn_limit=data.get("connLimit"),
            password=data.get("password"),
            valid_until=data.get("validUntil"),
        )


@dataclass
class Policy:
    name: str
    schema: str | None = None
    table: str | None = None
    as_: str | None = None
    for_: str | None = None
    roles: list[str] = field(default_factory=list)
    using: str | None = None
    with_check: str | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name}
        for key, value in (
            ("schema", self.schema),
            ("table", self.table),
            ("as", self.as_),
            ("for", self.for_),
        ):
            if value is not None:
                out[key] = value
        if self.roles:
            out["roles"] = list(self.roles)
        if self.using is not None:
            out["using"] = self.using
        if self.with_check is not None:
            out["withCheck"] = self.with_check
        return out

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Policy":
        data = _expect_dict(raw, "policy", path)
        return cls(
            name=_str(data.get("name"), "name", "policy", path),
            schema=_str(data.get("schema"), "schema", "policy", path, required=False),
            table=_str(data.get("table"), "table", "policy", path, required=False),
            as_=_str(data.get("as"), "as", "policy", path, required=False),
            for_=_str(data.get("for"), "for", "policy", path, required=False),
            roles=_strlist(data.get("roles"), "roles", "policy", path),
            using=data.get("using"),
            with_check=data.get("withCheck"),
        )


@dataclass
class Rename:
    kind: str
    from_parts: tuple[str, ...]
    to_parts: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "from": list(self.from_parts),
            "to": list(self.to_parts),
        }

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Rename":
        data = _expect_dict(raw, "rename", path)
        kind = _str(data.get("kind"), "kind", "rename", path)
        arity = RENAME_ARITY.get(kind)
        if arity is None:
            raise MalformedSnapshotError(
                "'kind' must be schema, table or column", entity="rename", field="kind", path=path
            )
        from_parts = tuple(_strlist(data.get("from"), "from", "rename", path))
        to_parts = tuple(_strlist(data.get("to"), "to", "rename", path))
        for side, parts in (("from", from_parts), ("to", to_parts)):
            if len(parts) != arity:
                raise MalformedSnapshotError(
                    f"a {kind} rename {side} path has {len(parts)} components, expected {arity}",
                    entity="rename",
                    field=side,
                    path=path,
                )
        return cls(kind=kind, from_parts=from_parts, to_parts=to_parts)


@dataclass
class Schema:
    """A normalized schema snapshot."""

    dialect: str
    tables: list[Table] = field(default_factory=list)
    id: str | None = None
    prevIds: list[str] = field(default_factory=list)
    schemas: list[str] = field(default_factory=list)
    enums: list[EnumType] = field(default_factory=list)
    views: list[View] = field(default_factory=list)
    sequences: list[Sequence] = field(default_factory=list)
    roles: list[Role] = field(default_factory=list)
    policies: list[Policy] = field(default_factory=list)
    renames: list[Rename] = field(default_factory=list)
    format: str = FORMAT_NAME
    formatVersion: int = FORMAT_VERSION
    provenance: dict | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        """Order every entity collection by identity, the same order ``to_dict`` writes."""
        self.schemas = sorted(self.schemas)
        self.enums = sorted(self.enums, key=lambda e: (e.schema or "", e.name))
        self.tables = sorted(self.tables, key=lambda t: (t.schema or "", t.name))
        self.views = sorted(self.views, key=lambda v: (v.schema or "", v.name))
        self.sequences = sorted(self.sequences, key=lambda s: (s.schema or "", s.name))
        self.roles = sorted(self.roles, key=lambda r: r.name)
        self.policies = sorted(self.policies, key=lambda p: (p.schema or "", p.name))
        self.renames = sorted(self.renames, key=lambda r: (r.kind, r.from_parts, r.to_parts))

    def table(self, qualified_name: str) -> Table | None:
        for candidate in self.tables:
            if candidate.qualified_name == qualified_name or candidate.name == qualified_name:
                return candidate
        return None

    def to_dict(self) -> dict:
        return {
            "format": self.format,
            "formatVersion": self.formatVersion,
            "dialect": self.dialect,
            "id": self.id,
            "prevIds": list(self.prevIds),
            "schemas": list(self.schemas),
            "enums": [e.to_dict() for e in self.enums],
            "tables": [t.to_dict() for t in self.tables],
            "views": [v.to_dict() for v in self.views],
            "sequences": [s.to_dict() for s in self.sequences],
            "roles": [r.to_dict() for r in self.roles],
            "policies": [p.to_dict() for p in self.policies],
            "renames": [r.to_dict() for r in self.renames],
        }

    @classmethod
    def from_dict(cls, raw: Any, path: str | None = None) -> "Schema":
        data = _expect_dict(raw, "snapshot", path)
        dialect = _str(data.get("dialect"), "dialect", "snapshot", path)
        if dialect not in SUPPORTED_DIALECTS:
            raise UnsupportedDialectError(
                f"'dialect' must be one of {', '.join(SUPPORTED_DIALECTS)}, got {dialect!r}",
                dialect=dialect,
            )
        tables = [Table.from_dict(t, path) for t in (data.get("tables") or [])]
        seen: set[tuple[str | None, str]] = set()
        for table in tables:
            key = (table.schema, table.name)
            if key in seen:
                raise DuplicateEntityError(
                    f"table {table.qualified_name!r} is declared more than once",
                    entity_type="tables",
                    key=table.qualified_name,
                )
            seen.add(key)
        schema = cls(
            dialect=dialect,
            tables=tables,
            id=data.get("id"),
            prevIds=list(data.get("prevIds") or []),
            schemas=_strlist(data.get("schemas"), "schemas", "snapshot", path),
            enums=[EnumType.from_dict(e, path) for e in (data.get("enums") or [])],
            views=[View.from_dict(v, path) for v in (data.get("views") or [])],
            sequences=[Sequence.from_dict(s, path) for s in (data.get("sequences") or [])],
            roles=[Role.from_dict(r, path) for r in (data.get("roles") or [])],
            policies=[Policy.from_dict(p, path) for p in (data.get("policies") or [])],
            renames=[Rename.from_dict(r, path) for r in (data.get("renames") or [])],
            format=data.get("format", FORMAT_NAME),
            formatVersion=data.get("formatVersion", FORMAT_VERSION),
        )
        schema.validate(path=path)
        return schema

    def validate(self, *, path: str | None = None) -> None:
        collections = (
            ("schemas", self.schemas, lambda name: (name,)),
            ("enums", self.enums, lambda e: (e.schema or "", e.name)),
            ("views", self.views, lambda v: (v.schema or "", v.name)),
            ("sequences", self.sequences, lambda s: (s.schema or "", s.name)),
            ("roles", self.roles, lambda r: (r.name,)),
            ("policies", self.policies, lambda p: (p.schema or "", p.name)),
        )
        for entity_type, items, identify in collections:
            seen: set = set()
            for item in items:
                key = identify(item)
                if key in seen:
                    raise DuplicateEntityError(
                        f"{entity_type} declares {key} more than once",
                        entity_type=entity_type,
                        key=".".join(key),
                    )
                seen.add(key)

        declared = {t.qualified_name for t in self.tables} | {t.name for t in self.tables}
        for table in self.tables:
            for fk in table.foreignKeys:
                target = (
                    f"{fk.referenced_schema}.{fk.referenced_table}"
                    if fk.referenced_schema
                    else fk.referenced_table
                )
                if target not in declared and fk.referenced_table not in declared:
                    raise InvalidReferenceError(
                        f"table {table.qualified_name!r}: foreign key {fk.name!r} references "
                        f"undeclared table {target!r}"
                    )
        for policy in self.policies:
            if policy.table is None:
                continue
            target = f"{policy.schema}.{policy.table}" if policy.schema else policy.table
            if target not in declared and policy.table not in declared:
                raise InvalidReferenceError(
                    f"policy {policy.name!r} is attached to undeclared table {target!r}"
                )
