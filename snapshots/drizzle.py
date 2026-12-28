"""Import of Drizzle Kit snapshots.

Two generations of the upstream format are handled:

* **0.x** — nested documents whose entities are keyed maps, snapshot ``version`` 1-7 for
  PostgreSQL, 3-6 for SQLite and 1-5 for MySQL. ``prevId`` names a single parent.
* **1.x** — flat entity rows (``ddl``) plus ``prevIds``, ``version`` 8-10 or SQLite 7. A snapshot is
  either ``type: "base"`` (complete state) or ``type: "diff"`` (``deltas`` against its
  parents, which must be materialized before conversion).

Both map onto one canonical :class:`~snapshots.model.Schema`. Recorded constraint names
are kept verbatim; ``explicit`` only classifies them (see :func:`is_derived_name`).
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from .errors import (
    DuplicateEntityError,
    MalformedSnapshotError,
    SnapshotError,
    UnsupportedDialectError,
    UnsupportedVersionError,
)
from .model import (
    NO_ACTION,
    CheckConstraint,
    Column,
    EnumType,
    ForeignKey,
    Index,
    IndexColumn,
    Policy,
    PrimaryKey,
    Rename,
    Role,
    Schema,
    Sequence,
    Table,
    UniqueConstraint,
    View,
)

DIALECT_ALIASES = {
    "pg": "postgresql",
    "postgres": "postgresql",
    "postgresql": "postgresql",
    "sqlite": "sqlite",
    "turso": "sqlite",
    "libsql": "sqlite",
    "d1": "sqlite",
    "better-sqlite": "sqlite",
    "bun-sqlite": "sqlite",
    "mysql": "mysql",
}

#: Snapshot versions this module maps, per canonical dialect (the 0.x nested format).
NESTED_VERSIONS = {"postgresql": range(1, 8), "sqlite": range(3, 7), "mysql": range(1, 6)}
#: The 1.x entity-row generation.
ENTITY_VERSIONS = (8, 9, 10)

ORIGIN_ID = "00000000-0000-0000-0000-000000000000"

#: ``entityType`` of a 1.x row -> the fields that make its identity.
ENTITY_KEYS: dict[str, tuple[str, ...]] = {
    "schemas": ("name",),
    "tables": ("schema", "name"),
    "columns": ("schema", "table", "name"),
    "pks": ("schema", "table", "name"),
    "fks": ("schema", "table", "name"),
    "indexes": ("schema", "name"),
    "uniques": ("schema", "table", "name"),
    "checks": ("schema", "table", "name"),
    "defaults": ("schema", "table", "name"),
    "views": ("schema", "name"),
    "enums": ("schema", "name"),
    "sequences": ("schema", "name"),
    "roles": ("name",),
    "policies": ("schema", "table", "name"),
    # Read from Kit 1.0.0-rc.6's identity map, but not carried into the canonical model.
    "privileges": ("schema", "table", "grantor", "grantee", "type"),
    "procedures": ("schema", "name"),
}

#: Entity rows that exist upstream but have no place in the canonical model yet. They are
#: counted into ``provenance["skipped"]`` instead of being dropped without a trace.
UNMAPPED_ENTITIES = ("privileges", "procedures", "defaults")

TABLE_SCOPED = ("tables", "columns", "pks", "fks", "indexes", "uniques", "checks", "policies")
SNAPSHOT_SCOPED = ("schemas", "views", "enums", "sequences", "roles", "policies")

_NUMERIC_TYPES = frozenset(
    (
        "smallint",
        "integer",
        "int",
        "int2",
        "int4",
        "int8",
        "bigint",
        "serial",
        "smallserial",
        "bigserial",
        "decimal",
        "numeric",
        "real",
        "float",
        "float4",
        "float8",
        "double precision",
    )
)


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #


def entity_key(entity_type: str, row: dict) -> str:
    """The 1.x ``"<entityType>\\0<json identity array>"`` key for ``row``."""
    try:
        parts = ENTITY_KEYS[entity_type]
    except KeyError:
        raise MalformedSnapshotError(f"unknown entity type {entity_type!r}", entity="ddl") from None
    return entity_type + "\0" + json.dumps(
        [row.get(part) for part in parts], separators=(",", ":"), ensure_ascii=False
    )


def split_entity_key(key: str) -> tuple[str, list]:
    """``("columns", ["public", "posts", "id"])`` for a 1.x entity key."""
    if not isinstance(key, str) or "\0" not in key:
        raise MalformedSnapshotError(f"entity key {key!r} has no type separator", entity="ddl")
    entity_type, _, encoded = key.partition("\0")
    try:
        values = json.loads(encoded)
    except ValueError as error:
        raise MalformedSnapshotError(
            f"entity key {key!r} has an unreadable identity: {error}", entity="ddl"
        ) from error
    if not isinstance(values, list):
        raise MalformedSnapshotError(f"entity key {key!r} identity must be an array", entity="ddl")
    return entity_type, values


def normalize_dialect(value: Any, *, path: str | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MalformedSnapshotError(
            "a snapshot must declare a dialect", entity="snapshot", field="dialect", path=path
        )
    canonical = DIALECT_ALIASES.get(value.strip().lower())
    if canonical is None:
        raise UnsupportedDialectError(f"unsupported dialect {value!r}", dialect=value)
    return canonical


def is_derived_name(name: str | None, table: str, columns: list[str], kind: str, *, referenced: tuple | None = None) -> bool:
    """Whether ``name`` is one a supported Drizzle version would generate itself.

    Drizzle records the generated name in the snapshot, so this can only classify it,
    never recover it: the judgment is by pattern and covers the defaults each version in
    the supported range emits for ``kind``.
    """
    if not name or not isinstance(name, str):
        return False
    joined = "_".join(columns)
    if kind == "pk":
        return name in {
            f"{table}_pkey",
            f"{table}_pk",
            f"{table}_primary_key",
            f"{table}_{joined}_pk",
            f"{table}_{joined}_pkey",
        }
    if kind == "unique":
        return name in {f"{table}_{joined}_key", f"{table}_{joined}_unique", f"{table}_{joined}_index"}
    if kind == "index":
        return name in {f"{table}_{joined}_idx", f"{table}_{joined}_index"}
    if kind == "fk" and referenced:
        table_to, columns_to = referenced
        stem = f"{table}_{joined}_{table_to}_{('_'.join(columns_to))}"
        return name in {f"{stem}_fk", f"{stem}_fkey"}
    return False


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("-"):
            text = text[1:]
        if text.isdigit():
            return int(text)
    return None


def _drop_nulls(mapping: Any) -> dict | None:
    if not isinstance(mapping, dict):
        return None
    cleaned = {k: v for k, v in sorted(mapping.items()) if v is not None}
    return cleaned or None


def _upper_action(value: Any) -> str:
    if value is None:
        return NO_ACTION
    if not isinstance(value, str):
        raise MalformedSnapshotError(
            f"referential action must be a string, got {type(value).__name__}", entity="foreignKey"
        )
    return " ".join(value.strip().upper().split())


# --------------------------------------------------------------------------- #
# format detection
# --------------------------------------------------------------------------- #


def is_bloodflow(data: Any) -> bool:
    return isinstance(data, dict) and data.get("format") == "bloodflow.snapshot"


def is_drizzle_snapshot(data: Any) -> bool:
    if not isinstance(data, dict) or "format" in data or data.get("version") is None:
        return False
    return isinstance(data.get("tables"), dict) or isinstance(data.get("ddl"), list) or isinstance(
        data.get("deltas"), list
    )


def uses_entity_format(data: dict, version: int) -> bool:
    # Kit RC emits SQLite version 7 with flat rows. PostgreSQL version 7
    # still uses nested tables, so the version alone is ambiguous.
    return version in ENTITY_VERSIONS or (
        version == 7 and data.get("dialect") == "sqlite" and
        any(key in data for key in ("ddl", "deltas", "prevIds"))
    )


def is_entity_snapshot(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if isinstance(data.get("ddl"), list) or isinstance(data.get("deltas"), list):
        return True
    # A 1.x document whose rows are missing or malformed still claims the 1.x shape.
    try:
        version = int(str(data.get("version")).strip())
    except (TypeError, ValueError):
        return False
    return uses_entity_format(data, version) and (
        data.get("type") in ("base", "diff") or "prevIds" in data
    )


def is_drizzle_journal(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("entries"), list)


# --------------------------------------------------------------------------- #
# 0.x nested snapshots
# --------------------------------------------------------------------------- #


def _nested_column(raw: Any, *, dialect: str, internal: dict, path: str | None) -> tuple[Column, bool]:
    if not isinstance(raw, dict):
        raise MalformedSnapshotError("a column must be an object", entity="column", path=path)
    name = raw.get("name")
    ctype = raw.get("type")
    if not isinstance(name, str) or not name:
        raise MalformedSnapshotError("a column needs a name", entity="column", field="name", path=path)
    if not isinstance(ctype, str) or not ctype:
        raise MalformedSnapshotError(f"column {name!r} needs a type", entity="column", field="type", path=path)
    marker = internal.get(name) if isinstance(internal, dict) else None
    marker = marker if isinstance(marker, dict) else {}
    not_null = raw.get("notNull")
    generated = raw.get("generated")
    identity = raw.get("identity")
    dimensions = ctype.count("[]") or _as_int(marker.get("dimensions")) or 0
    default = raw.get("default")
    if default is None and marker.get("default") is not None:
        default = marker.get("default")
    return (
        Column(
            name=name,
            type=ctype,
            nullable=not bool(not_null) if not_null is not None else True,
            default=default,
            type_schema=raw.get("typeSchema"),
            dimensions=dimensions or None,
            autoincrement=bool(raw.get("autoincrement")) or None,
            is_unique=raw.get("isUnique") if isinstance(raw.get("isUnique"), bool) else None,
            unique_name=raw.get("uniqueName"),
            nulls_not_distinct=raw.get("nullsNotDistinct"),
            generated=(
                {"kind": str(generated.get("type", "stored")), "as": str(generated.get("as", ""))}
                if isinstance(generated, dict)
                else None
            ),
            identity=_identity(identity),
        ),
        bool(raw.get("primaryKey")),
    )


def _nested_index(raw: Any, *, columns: set[str], internal: dict, path: str | None) -> Index:
    if not isinstance(raw, dict):
        raise MalformedSnapshotError("an index must be an object", entity="index", path=path)
    raw_columns = raw.get("columns") or []
    if not isinstance(raw_columns, list):
        raise MalformedSnapshotError("an index needs a columns array", entity="index", field="columns", path=path)
    flags = internal.get("columns") if isinstance(internal.get("columns"), dict) else {}
    parts: list[IndexColumn] = []
    for item in raw_columns:
        if isinstance(item, str):
            marker = flags.get(item)
            is_expression = bool(marker.get("isExpression")) if isinstance(marker, dict) else False
            # v4-v6 PostgreSQL snapshots store expressions as bare strings and do not
            # flag them, so anything that is not a declared column must be one.
            is_expression = is_expression or item not in columns
            parts.append(IndexColumn(expression=item, is_expression=is_expression))
        elif isinstance(item, dict):
            expression = item.get("expression")
            if not isinstance(expression, str) or not expression:
                raise MalformedSnapshotError(
                    "an index column needs an expression", entity="index column", field="expression", path=path
                )
            nulls = item.get("nulls")
            parts.append(
                IndexColumn(
                    expression=expression,
                    is_expression=bool(item.get("isExpression")),
                    ascending=bool(item.get("asc", True)),
                    nulls_first=isinstance(nulls, str) and nulls != "last",
                    opclass=item.get("opclass") or item.get("opClass"),
                )
            )
        else:
            raise MalformedSnapshotError(
                "index columns must be strings or objects", entity="index", field="columns", path=path
            )
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise MalformedSnapshotError("an index needs a name", entity="index", field="name", path=path)
    return Index(
        name=name,
        columns=parts,
        unique=bool(raw.get("isUnique")),
        where=raw.get("where") or None,
        method=raw.get("method") or raw.get("using") or None,
        concurrently=bool(raw.get("concurrently")) or None,
        with_=_drop_nulls(raw.get("with")),
    )


def _referencing_schema(raw: dict, dialect: str) -> str | None:
    """The schema a foreign key points into. Only Postgres has schemas, and Kit's own
    ``upToV8`` fills a missing ``schemaTo`` with ``public``, so this tool does the same."""
    if dialect != "postgresql":
        return None
    value = raw.get("schemaTo")
    return value if isinstance(value, str) and value else "public"


def _nested_fk(raw: Any, *, table: str, dialect: str, path: str | None) -> ForeignKey:
    if not isinstance(raw, dict):
        raise MalformedSnapshotError("a foreign key must be an object", entity="foreignKey", path=path)
    columns = raw.get("columnsFrom") or raw.get("columnFrom")
    referenced = raw.get("columnsTo") or raw.get("columnTo")
    if isinstance(columns, str):
        columns = [columns]
    if isinstance(referenced, str):
        referenced = [referenced]
    name = raw.get("name")
    if not isinstance(columns, list) or not isinstance(referenced, list):
        raise MalformedSnapshotError(
            f"foreign key {name!r} needs column arrays", entity="foreignKey", field="columnsFrom", path=path
        )
    table_to = raw.get("tableTo")
    if not isinstance(table_to, str) or not table_to:
        raise MalformedSnapshotError(
            f"foreign key {name!r} needs a referenced table", entity="foreignKey", field="tableTo", path=path
        )
    return ForeignKey(
        name=name if isinstance(name, str) and name else f"{table}_{'_'.join(columns)}_{table_to}_fk",
        columns=[str(c) for c in columns],
        referenced_table=table_to,
        referenced_columns=[str(c) for c in referenced],
        referenced_schema=(_referencing_schema(raw, dialect)),
        on_delete=_upper_action(raw.get("onDelete") or NO_ACTION),
        on_update=_upper_action(raw.get("onUpdate") or NO_ACTION),
    )


def _nested_table(key: str, raw: Any, *, dialect: str, internal: dict, path: str | None) -> Table:
    if not isinstance(raw, dict):
        raise MalformedSnapshotError(f"table {key!r} must be an object", entity="table", path=path)
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        name = key.split(".")[-1]
    schema: str | None = None
    if dialect == "postgresql":
        declared = raw.get("schema")
        if isinstance(declared, str) and declared:
            schema = declared
        elif "." in key:
            schema = key.rsplit(".", 1)[0]
        else:
            schema = None
    columns: list[Column] = []
    primary_columns: list[str] = []
    raw_columns = raw.get("columns")
    if not isinstance(raw_columns, dict):
        raise MalformedSnapshotError(
            f"table {key!r} must declare a columns map", entity="table", field="columns", path=path
        )
    column_internal = internal.get("columns") if isinstance(internal.get("columns"), dict) else {}
    for entry in raw_columns.values():
        column, is_primary = _nested_column(entry, dialect=dialect, internal=column_internal, path=path)
        columns.append(column)
        if is_primary:
            primary_columns.append(column.name)
    known = {c.name for c in columns}

    index_internal = internal.get("indexes") if isinstance(internal.get("indexes"), dict) else {}
    indexes: list[Index] = []
    for index_raw in (raw.get("indexes") or {}).values():
        index_name = index_raw.get("name") if isinstance(index_raw, dict) else None
        indexes.append(
            _nested_index(
                index_raw,
                columns=known,
                internal=index_internal.get(index_name) or {},
                path=path,
            )
        )

    foreign_keys = [
        _nested_fk(fk, table=name, dialect=dialect, path=path) for fk in (raw.get("foreignKeys") or {}).values()
    ]

    composite = [pk for pk in (raw.get("compositePrimaryKeys") or {}).values() if isinstance(pk, dict)]
    primary_key: PrimaryKey | None = None
    if composite:
        if len(composite) > 1:
            raise DuplicateEntityError(
                f"table {key!r} declares {len(composite)} composite primary keys", entity_type="pks", key=key
            )
        entry = composite[0]
        pk_columns = [str(c) for c in (entry.get("columns") or [])]
        declared = entry.get("name")
        if not isinstance(declared, str) or not declared:
            declared = f"{name}_{'_'.join(pk_columns)}_pk"
        primary_key = PrimaryKey(
            name=declared,
            columns=pk_columns,
            explicit=not is_derived_name(declared, name, pk_columns, "pk"),
        )
    elif len(primary_columns) == 1:
        primary_key = PrimaryKey(name=f"{name}_pkey", columns=primary_columns, explicit=False)
    elif len(primary_columns) > 1:
        raise DuplicateEntityError(
            f"table {key!r} marks {len(primary_columns)} columns as primary key", entity_type="pks", key=key
        )

    uniques: list[UniqueConstraint] = []
    for unique in (raw.get("uniqueConstraints") or {}).values():
        if not isinstance(unique, dict):
            continue
        unique_columns = [str(c) for c in (unique.get("columns") or [])]
        declared = unique.get("name")
        if not isinstance(declared, str) or not declared:
            declared = f"{name}_{'_'.join(unique_columns)}_unique"
        uniques.append(
            UniqueConstraint(
                name=declared,
                columns=unique_columns,
                nulls_not_distinct=unique.get("nullsNotDistinct"),
            )
        )

    checks_source = raw.get("checkConstraints")
    if checks_source is None:
        # MySQL's nested format spells this key in the singular.
        checks_source = raw.get("checkConstraint") or {}
    checks: list[CheckConstraint] = []
    for check in checks_source.values():
        if not isinstance(check, dict):
            continue
        checks.append(
            CheckConstraint(
                name=str(check.get("name") or ""),
                value=str(check.get("value") or ""),
            )
        )

    policies = [
        _nested_policy(policy, table=name)
        for policy in (raw.get("policies") or {}).values()
        if isinstance(policy, dict)
    ]
    is_rls = raw.get("isRLSEnabled")
    if isinstance(is_rls, bool):
        rls_enabled: bool | None = is_rls
    elif dialect == "postgresql":
        # Versions before 7 never wrote the flag. Kit's own upToV8 reads an absent flag as
        # disabled rather than unknown, and treats any policy on the table as enabled, so the
        # two generations agree on the same schema.
        rls_enabled = bool(policies)
    else:
        rls_enabled = None
    table = Table(
        name=name,
        schema=schema,
        columns=columns,
        primaryKey=primary_key,
        indexes=indexes,
        foreignKeys=foreign_keys,
        uniqueConstraints=uniques,
        checkConstraints=checks,
        is_rls_enabled=rls_enabled,
    )
    return table


def _nested_policy(raw: dict, *, table: str | None = None) -> Policy:
    return Policy(
        name=str(raw.get("name") or ""),
        schema=raw.get("schema") if isinstance(raw.get("schema"), str) else None,
        table=raw.get("on") or table,
        as_=str(raw.get("as")).upper() if raw.get("as") else None,
        for_=str(raw.get("for")).upper() if raw.get("for") else None,
        roles=[str(r) for r in (raw.get("to") or raw.get("roles") or [])],
        using=raw.get("using"),
        with_check=raw.get("withCheck"),
    )


def _parse_rename_key(key: Any, parts: int, *, path: str | None = None) -> tuple[str, ...]:
    """Split a Drizzle ``_meta`` rename key into exactly ``parts`` name components.

    Upstream quotes each component and joins them with ``"."`` (``"public"."users"``),
    and omits the leading schema when it is the dialect default — so a key with
    ``parts - 1`` components is read as living in ``public``.
    """
    if not isinstance(key, str) or not key.strip():
        raise MalformedSnapshotError(
            f"rename key {key!r} must be a quoted path", entity="rename", path=path
        )
    chunks = [chunk.strip().replace('"', "") for chunk in key.split('".')]
    chunks = [chunk for chunk in chunks if chunk]
    if len(chunks) == parts - 1:
        chunks = ["public", *chunks]
    if len(chunks) != parts:
        raise MalformedSnapshotError(
            f"rename key {key!r} has {len(chunks)} parts, expected {parts}", entity="rename", path=path
        )
    return tuple(chunks)


def _nested_renames(data: dict, *, path: str | None) -> list[Rename]:
    meta = data.get("_meta")
    renames: list[Rename] = []
    if not isinstance(meta, dict):
        return renames
    for group, kind, parts in (("schemas", "schema", 1), ("tables", "table", 2), ("columns", "column", 3)):
        entries = meta.get(group)
        if not isinstance(entries, dict):
            continue
        for from_key, to_key in entries.items():
            renames.append(
                Rename(kind, _parse_rename_key(from_key, parts), _parse_rename_key(to_key, parts))
            )
    return renames


def _from_nested(data: dict, *, path: str | None = None) -> Schema:
    dialect = normalize_dialect(data.get("dialect") or "pg", path=path)
    raw_version = data.get("version")
    try:
        version = int(str(raw_version).strip())
    except (TypeError, ValueError):
        raise UnsupportedVersionError(
            f"snapshot version {raw_version!r} is not a number", version=raw_version, kind="snapshot"
        ) from None
    allowed = NESTED_VERSIONS[dialect]
    if version > allowed.stop - 1:
        raise UnsupportedVersionError(
            f"{dialect} snapshot version {version} is newer than the {allowed.stop - 1} this tool reads",
            version=version,
            kind="snapshot",
        )
    if version < allowed.start:
        raise UnsupportedVersionError(
            f"{dialect} snapshot version {version} predates the {allowed.start} nested format",
            version=version,
            kind="snapshot",
        )
    tables_raw = data.get("tables")
    if not isinstance(tables_raw, dict):
        raise MalformedSnapshotError(
            "nested snapshots key tables by name", entity="snapshot", field="tables", path=path
        )
    internal = data.get("internal") if isinstance(data.get("internal"), dict) else {}
    internal_tables = internal.get("tables") if isinstance(internal.get("tables"), dict) else {}

    tables: list[Table] = []
    for key, raw in tables_raw.items():
        table_internal = internal_tables.get(key) or internal_tables.get(
            f"public.{key}"
        )
        tables.append(
            _nested_table(
                key,
                raw,
                dialect=dialect,
                internal=table_internal if isinstance(table_internal, dict) else {},
                path=path,
            )
        )

    enums: list[EnumType] = []
    for key, raw in (data.get("enums") or {}).items():
        if not isinstance(raw, dict):
            continue
        schema = raw.get("schema")
        if not isinstance(schema, str) and dialect == "postgresql" and "." in key:
            schema = key.rsplit(".", 1)[0]
        enums.append(
            EnumType(
                name=str(raw.get("name") or key.split(".")[-1]),
                schema=schema if dialect == "postgresql" else None,
                values=[str(v) for v in (raw.get("values") or [])],
            )
        )

    views: list[View] = []
    for raw in (data.get("views") or {}).values():
        if not isinstance(raw, dict):
            continue
        views.append(
            View(
                name=str(raw.get("name") or ""),
                schema=raw.get("schema") if dialect == "postgresql" else None,
                definition=raw.get("definition") or None,
                materialized=bool(raw.get("materialized")),
                is_existing=bool(raw.get("isExisting")),
                columns=[
                    _nested_column(column, dialect=dialect, internal={}, path=path)[0]
                    for column in (raw.get("columns") or {}).values()
                ],
                with_=_drop_nulls(raw.get("with")),
                using=raw.get("using") or None,
                tablespace=raw.get("tablespace") or None,
                with_no_data=bool(raw.get("withNoData")) or None,
            )
        )

    sequences = [
        Sequence(
            name=str(raw.get("name") or ""),
            schema=raw.get("schema") if dialect == "postgresql" else None,
            start_with=_as_int(raw.get("startWith")),
            increment_by=_as_int(raw.get("increment", raw.get("incrementBy"))),
            min_value=_as_int(raw.get("minValue")),
            max_value=_as_int(raw.get("maxValue")),
            cache_size=_as_int(raw.get("cache", raw.get("cacheSize"))),
            cycle=raw.get("cycle") if isinstance(raw.get("cycle"), bool) else None,
        )
        for raw in (data.get("sequences") or {}).values()
        if isinstance(raw, dict)
    ]
    roles = [
        _role(raw)
        for raw in (data.get("roles") or {}).values()
        if isinstance(raw, dict)
    ]
    schema_names: list[str] = []
    for raw in (data.get("schemas") or {}).values():
        declared = raw.get("name") if isinstance(raw, dict) else raw
        if isinstance(declared, str) and declared:
            schema_names.append(declared)

    policies = [
        _nested_policy(raw) for raw in (data.get("policies") or {}).values() if isinstance(raw, dict)
    ]
    for table in tables_raw.values():
        if isinstance(table, dict):
            for raw in (table.get("policies") or {}).values():
                if isinstance(raw, dict):
                    policies.append(_nested_policy(raw, table=table.get("name")))

    prev_id = data.get("prevId")
    return Schema(
        dialect=dialect,
        tables=tables,
        id=data.get("id") if isinstance(data.get("id"), str) else None,
        prevIds=[prev_id] if isinstance(prev_id, str) and prev_id else [],
        schemas=schema_names,
        enums=enums,
        views=views,
        sequences=sequences,
        roles=roles,
        policies=policies,
        renames=_nested_renames(data, path=path),
        provenance={
            "kind": "drizzle-nested",
            "dialect": data.get("dialect"),
            "upstreamVersion": str(raw_version),
            "path": path,
        },
    )


# --------------------------------------------------------------------------- #
# 1.x entity-row snapshots
# --------------------------------------------------------------------------- #


def _is_numeric_type(ctype: str) -> bool:
    return ctype.split("(")[0].strip().lower() in _NUMERIC_TYPES


def _entity_column(row: dict, *, path: str | None) -> Column:
    ctype = row.get("type")
    name = row.get("name")
    if not isinstance(name, str) or not name:
        raise MalformedSnapshotError("a column needs a name", entity="column", field="name", path=path)
    if not isinstance(ctype, str) or not ctype:
        raise MalformedSnapshotError(f"column {name!r} needs a type", entity="column", field="type", path=path)
    dimensions = _as_int(row.get("dimensions")) or 0
    if dimensions:
        # Canonical types keep the array suffix, so an imported row matches the nested
        # format's spelling of the same column.
        ctype = ctype + "[]" * dimensions
    default = row.get("default")
    if isinstance(default, str) and _is_numeric_type(ctype):
        as_int = _as_int(default)
        if as_int is not None and str(as_int) == default.strip():
            default = as_int
    generated = row.get("generated")
    return Column(
        name=name,
        type=ctype,
        nullable=not bool(row.get("notNull")),
        default=default,
        type_schema=row.get("typeSchema"),
        dimensions=dimensions or None,
        autoincrement=None,
        generated=(
            {"kind": str(generated.get("type", "stored")), "as": str(generated.get("as", ""))}
            if isinstance(generated, dict)
            else None
        ),
        identity=_identity(row.get("identity")),
    )


def _entity_index(row: dict, *, path: str | None) -> Index:
    parts: list[IndexColumn] = []
    for item in row.get("columns") or []:
        if isinstance(item, dict):
            opclass = item.get("opclass")
            parts.append(
                IndexColumn(
                    expression=str(item.get("value", "")),
                    is_expression=bool(item.get("isExpression")),
                    ascending=not bool(item.get("descending")) if item.get("descending") is not None else True,
                    nulls_first=bool(item.get("nullsFirst")),
                    opclass=opclass.get("name") if isinstance(opclass, dict) else opclass,
                )
            )
        elif isinstance(item, str):
            parts.append(IndexColumn(expression=item))
        else:
            raise MalformedSnapshotError(
                "index columns must be strings or objects", entity="index", field="columns", path=path
            )
    with_ = row.get("with")
    if isinstance(with_, str):
        pairs = [part.split("=", 1) for part in with_.split(",") if "=" in part]
        with_ = {k.strip(): v.strip() for k, v in pairs}
    return Index(
        name=str(row.get("name") or ""),
        columns=parts,
        unique=bool(row.get("isUnique")),
        where=row.get("where") or None,
        method=row.get("method") or None,
        concurrently=bool(row.get("concurrently")) or None,
        with_=_drop_nulls(with_),
    )


def _split_rows(rows: list) -> tuple[dict[tuple, dict[str, list[dict]]], list[tuple]]:
    """Group table-scoped 1.x rows by table, keeping first-seen table order."""
    scoped: dict[tuple, dict[str, list[dict]]] = {}
    order: list[tuple] = []

    def place(table_key: tuple, bucket: str, row: dict) -> None:
        if table_key not in scoped:
            scoped[table_key] = {}
            order.append(table_key)
        scoped[table_key].setdefault(bucket, []).append(row)

    for row in rows:
        if not isinstance(row, dict):
            raise MalformedSnapshotError("every ddl entry must be an object", entity="ddl")
        kind = row.get("entityType")
        if kind not in ENTITY_KEYS:
            raise MalformedSnapshotError(f"unknown entity type {kind!r}", entity="ddl", field="entityType")
        if kind in TABLE_SCOPED:
            if kind == "tables":
                place((row.get("schema"), row.get("name")), kind, row)
            else:
                place((row.get("schema"), row.get("table")), kind, row)
    return scoped, order


def _entity_tables(
    scoped: dict, order: list, *, dialect: str, path: str | None, pk_conflicts: list
) -> list[Table]:
    tables: list[Table] = []
    for key in order:
        schema, table_name = key
        buckets = scoped.get(key) or {}
        declared = buckets.get("tables")
        columns = [_entity_column(row, path=path) for row in buckets.get("columns", [])]

        primary_key: PrimaryKey | None = None
        pk_rows = buckets.get("pks", [])
        if len(pk_rows) > 1:
            # Kit's own upToV8 emits a row for every column flagged primaryKey *and* a row for
            # each composite key, so a 0.x table carrying both arrives with several. The canonical
            # model holds one key and the widest set of columns is the one the database enforces.
            pk_conflicts.append(
                {"table": f"{schema}.{table_name}", "keys": sorted(str(r.get("name") or "") for r in pk_rows)}
            )
            pk_rows = [
                max(pk_rows, key=lambda r: (len(r.get("columns") or []), str(r.get("name") or "")))
            ]
        if pk_rows:
            row = pk_rows[0]
            pk_columns = [str(c) for c in (row.get("columns") or [])]
            explicit = bool(row.get("nameExplicit"))
            primary_key = PrimaryKey(
                name=str(row.get("name") or "") if explicit else _default_pk_name(table_name, pk_columns),
                columns=pk_columns,
                explicit=explicit,
            )

        indexes: list[Index] = []
        for row in buckets.get("indexes", []):
            index = _entity_index(row, path=path)
            indexes.append(index)

        foreign_keys: list[ForeignKey] = []
        for row in buckets.get("fks", []):
            columns_from = [str(c) for c in (row.get("columns") or [])]
            columns_to = [str(c) for c in (row.get("columnsTo") or [])]
            table_to = str(row.get("tableTo") or "")
            if not table_to:
                raise MalformedSnapshotError(
                    f"foreign key {row.get('name')!r} needs a referenced table",
                    entity="foreignKey",
                    field="tableTo",
                    path=path,
                )
            foreign_keys.append(
                ForeignKey(
                    name=str(row.get("name") or ""),
                    columns=columns_from,
                    referenced_table=table_to,
                    referenced_columns=columns_to,
                    referenced_schema=_referencing_schema(row, dialect),
                    on_delete=_upper_action(row.get("onDelete") or NO_ACTION),
                    on_update=_upper_action(row.get("onUpdate") or NO_ACTION),
                )
            )

        uniques: list[UniqueConstraint] = []
        for row in buckets.get("uniques", []):
            uniques.append(
                UniqueConstraint(
                    name=str(row.get("name") or ""),
                    columns=[str(c) for c in (row.get("columns") or [])],
                    nulls_not_distinct=row.get("nullsNotDistinct")
                    if isinstance(row.get("nullsNotDistinct"), bool)
                    else None,
                )
            )

        checks = [
            CheckConstraint(name=str(row.get("name") or ""), value=str(row.get("value") or ""))
            for row in buckets.get("checks", [])
        ]
        policies = buckets.get("policies", [])
        table_row = declared[0] if declared else {}
        is_rls = table_row.get("isRlsEnabled", table_row.get("rlsEnabled"))
        tables.append(
            Table(
                name=table_name,
                schema=schema if dialect == "postgresql" else None,
                columns=columns,
                primaryKey=primary_key,
                indexes=indexes,
                foreignKeys=foreign_keys,
                uniqueConstraints=uniques,
                checkConstraints=checks,
                is_rls_enabled=bool(is_rls) if isinstance(is_rls, bool) else (bool(policies) or None),
            )
        )
    return tables


def _default_pk_name(table: str, columns: list[str]) -> str:
    return f"{table}_pkey"


def _entity_view(row: dict, *, dialect: str) -> View:
    return View(
        name=str(row.get("name") or ""),
        schema=row.get("schema") if dialect == "postgresql" else None,
        definition=row.get("definition") or None,
        materialized=bool(row.get("materialized")),
        is_existing=bool(row.get("isExisting")),
        columns=[],
        with_=_drop_nulls(row.get("with")),
        using=row.get("using") or None,
        tablespace=row.get("tablespace") or None,
        with_no_data=bool(row.get("withNoData")) or None,
    )


#: Drizzle Kit writes ``identity.cache`` as a string in nested snapshots and as a number in
#: entity rows; ``upToV8``/``updateUpToV7`` apply ``Number()`` to it, so this tool does too.
#: Every other identity option is kept exactly as recorded.
_IDENTITY_NUMBERS = ("cache", "cacheSize", "cache_size")


def _identity(raw: Any) -> dict | None:
    """A column's ``identity`` block with its numeric options spelled as numbers."""
    block = _drop_nulls(raw)
    if not isinstance(block, dict):
        return None
    for key in _IDENTITY_NUMBERS:
        if key in block:
            number = _as_int(block[key])
            if number is not None:
                block[key] = number
    return block


def _role(raw: dict) -> Role:
    """A role row from either generation. Kit 0.x writes only three options; the 1.x row
    shape adds seven more, all optional, so an unset one stays ``None`` and is omitted."""
    return Role(
        name=str(raw.get("name") or ""),
        create_db=raw.get("createDb") if isinstance(raw.get("createDb"), bool) else None,
        create_role=raw.get("createRole") if isinstance(raw.get("createRole"), bool) else None,
        inherit=raw.get("inherit") if isinstance(raw.get("inherit"), bool) else None,
        superuser=raw.get("superuser") if isinstance(raw.get("superuser"), bool) else None,
        can_login=raw.get("canLogin") if isinstance(raw.get("canLogin"), bool) else None,
        replication=raw.get("replication") if isinstance(raw.get("replication"), bool) else None,
        bypass_rls=raw.get("bypassRls") if isinstance(raw.get("bypassRls"), bool) else None,
        conn_limit=_as_int(raw.get("connLimit")),
        password=raw.get("password") if isinstance(raw.get("password"), str) else None,
        valid_until=raw.get("validUntil") if isinstance(raw.get("validUntil"), str) else None,
    )


def _entity_sequence(row: dict, *, dialect: str) -> Sequence:
    return Sequence(
        name=str(row.get("name") or ""),
        schema=row.get("schema") if dialect == "postgresql" else None,
        start_with=_as_int(row.get("startWith")),
        increment_by=_as_int(row.get("incrementBy", row.get("increment"))),
        min_value=_as_int(row.get("minValue")),
        max_value=_as_int(row.get("maxValue")),
        cache_size=_as_int(row.get("cacheSize", row.get("cache"))),
        cycle=row.get("cycle") if isinstance(row.get("cycle"), bool) else None,
    )


def _parse_rename_strings(values: Any, *, path: str | None = None) -> list[Rename]:
    renames: list[Rename] = []
    if not isinstance(values, list):
        return renames
    for item in values:
        if not isinstance(item, str):
            raise MalformedSnapshotError(
                f"a 1.x rename must be a string, got {type(item).__name__}",
                entity="rename",
                path=path,
            )
        if item.count("->") != 1:
            raise MalformedSnapshotError(
                f"a 1.x rename is written 'from->to' with one arrow: {item!r}",
                entity="rename",
                path=path,
            )
        from_part, _, to_part = item.partition("->")
        parts = tuple(chunk.strip() for chunk in from_part.split("."))
        target = tuple(chunk.strip() for chunk in to_part.split("."))
        if len(parts) != len(target):
            raise MalformedSnapshotError(
                f"rename {item!r} changes the number of qualified parts",
                entity="rename",
                path=path,
            )
        if len(parts) > 3:
            raise MalformedSnapshotError(
                f"rename {item!r} has {len(parts)} parts, expected a schema, table or column",
                entity="rename",
                path=path,
            )
        kind = "schema" if len(parts) == 1 else "table" if len(parts) == 2 else "column"
        renames.append(Rename(kind, parts, target))
    return renames


def _from_entities(data: dict, *, version: int, path: str | None, state: list[dict] | None) -> Schema:
    dialect = normalize_dialect(data.get("dialect") or "postgres", path=path)
    kind = data.get("type")
    if kind not in (None, "base", "diff"):
        raise MalformedSnapshotError(
            f"unknown snapshot type {kind!r}", entity="snapshot", field="type", path=path
        )
    if kind == "diff":
        if state is None:
            from .errors import DeltaRequiresParentError

            raise DeltaRequiresParentError(
                "this is a diff snapshot; load its folder, or pass state= to "
                "from_drizzle with the materialized parent rows"
            )
        rows = apply_deltas(state, data.get("deltas") or [], path=path)
    else:
        rows = data.get("ddl")
        if not isinstance(rows, list):
            if isinstance(data.get("tables"), dict):
                raise UnsupportedVersionError(
                    f"version {version} is only read in the 1.x entity layout, but this document "
                    "uses the 0.x nested tables map",
                    version=version,
                    kind="snapshot",
                )
            raise MalformedSnapshotError(
                "a base snapshot must carry a ddl array", entity="snapshot", field="ddl", path=path
            )

    scoped, order = _split_rows(rows)
    loose: dict[str, list[dict]] = {}
    for row in rows:
        entity_type = row.get("entityType")
        if entity_type not in TABLE_SCOPED:
            loose.setdefault(entity_type, []).append(row)
    skipped = {
        name: len(loose[name]) for name in sorted(UNMAPPED_ENTITIES) if loose.get(name)
    }
    pk_conflicts: list[dict] = []

    prev_ids = data.get("prevIds")
    if isinstance(prev_ids, str):
        prev_ids = [prev_ids]
    if not isinstance(prev_ids, list):
        prev_ids = []

    return Schema(
        dialect=dialect,
        tables=_entity_tables(
            scoped, order, dialect=dialect, path=path, pk_conflicts=pk_conflicts
        ),
        id=data.get("id") if isinstance(data.get("id"), str) else None,
        prevIds=[pid for pid in prev_ids if isinstance(pid, str)],
        schemas=sorted({str(r.get("name")) for r in loose.get("schemas", []) if r.get("name")}),
        enums=[
            EnumType(
                name=str(r.get("name") or ""),
                schema=r.get("schema"),
                values=[str(v) for v in (r.get("values") or [])],
            )
            for r in loose.get("enums", [])
        ],
        views=[_entity_view(r, dialect=dialect) for r in loose.get("views", [])],
        sequences=[_entity_sequence(r, dialect=dialect) for r in loose.get("sequences", [])],
        roles=[_role(r) for r in loose.get("roles", []) if isinstance(r, dict)],
        policies=[
            Policy(
                name=str(r.get("name") or ""),
                schema=r.get("schema") if dialect == "postgresql" else None,
                table=r.get("table"),
                as_=str(r.get("as")).upper() if r.get("as") else None,
                for_=str(r.get("for")).upper() if r.get("for") else None,
                roles=[str(x) for x in (r.get("roles") or r.get("to") or [])],
                using=r.get("using"),
                with_check=r.get("withCheck"),
            )
            for r in loose.get("policies", [])
        ],
        renames=_parse_rename_strings(data.get("renames"), path=path),
        provenance={
            "kind": "drizzle-entities",
            "dialect": data.get("dialect"),
            "upstreamVersion": str(version),
            "snapshotType": kind or "base",
            "path": path,
            **({"skipped": skipped} if skipped else {}),
            **({"primaryKeyConflicts": pk_conflicts} if pk_conflicts else {}),
        },
    )


def apply_deltas(rows: list[dict], deltas: list[dict], *, path: str | None = None) -> list[dict]:
    """Replay 1.x ``deltas`` onto ``rows`` and return the resulting entity list."""
    out: dict[str, dict] = {entity_key(row["entityType"], row): dict(row) for row in rows}
    for delta in deltas:
        if not isinstance(delta, dict):
            raise MalformedSnapshotError("a delta must be an object", entity="delta", path=path)
        op = delta.get("op")
        if op == "create":
            row = delta.get("row")
            if not isinstance(row, dict) or row.get("entityType") not in ENTITY_KEYS:
                raise MalformedSnapshotError(
                    "a create delta needs a row with a known entityType",
                    entity="delta",
                    field="row",
                    path=path,
                )
            key = entity_key(row["entityType"], row)
            if key in out:
                raise DuplicateEntityError(
                    f"delta creates {key!r}, which already exists", entity_type=row["entityType"], key=key
                )
            out[key] = dict(row)
        elif op in ("alter", "rename"):
            key = delta.get("key")
            if key not in out:
                raise MalformedSnapshotError(
                    f"delta {op}s {key!r}, which the parent state does not declare",
                    entity="delta",
                    field="key",
                    path=path,
                )
            updates = delta.get("set")
            if not isinstance(updates, dict):
                raise MalformedSnapshotError(
                    f"a {op} delta needs a set object", entity="delta", field="set", path=path
                )
            updated = dict(out[key])
            updated.update({k: v for k, v in updates.items() if k != "entityType"})
            del out[key]
            out[entity_key(updated["entityType"], updated)] = updated
        elif op == "delete":
            key = delta.get("key")
            if key not in out:
                raise MalformedSnapshotError(
                    f"delta deletes {key!r}, which the parent state does not declare",
                    entity="delta",
                    field="key",
                    path=path,
                )
            del out[key]
        else:
            raise MalformedSnapshotError(
                f"unknown delta operation {op!r}", entity="delta", field="op", path=path
            )
    return list(out.values())


def merge_states(states: Iterable[list[dict]], *, label: str = "") -> list[dict]:
    """Combine parent states for a merge, rejecting rows that disagree."""
    merged: dict[str, dict] = {}
    for rows in states:
        for row in rows:
            key = entity_key(row["entityType"], row)
            existing = merged.get(key)
            if existing is not None and existing != row:
                raise DuplicateEntityError(
                    f"merged parents disagree on {key!r}" + (f" ({label})" if label else ""),
                    entity_type=row["entityType"],
                    key=key,
                )
            merged.setdefault(key, row)
    return list(merged.values())


def snapshot_rows(data: dict, *, path: str | None = None) -> list[dict]:
    """The entity rows a 1.x base snapshot declares, for materializing children."""
    rows = data.get("ddl")
    if not isinstance(rows, list):
        raise MalformedSnapshotError(
            "expected a base snapshot with a ddl array", entity="snapshot", field="ddl", path=path
        )
    for row in rows:
        if not isinstance(row, dict) or row.get("entityType") not in ENTITY_KEYS:
            raise MalformedSnapshotError("every ddl entry needs a known entityType", entity="ddl", path=path)
    return [dict(row) for row in rows]


def from_drizzle(data: dict, *, path: str | None = None, state: list[dict] | None = None) -> Schema:
    """Convert one Drizzle snapshot document, from either format generation."""
    try:
        return _convert(data, path=path, state=state)
    except SnapshotError as error:
        raise error.locate(path) from None


def _convert(data: dict, *, path: str | None, state: list[dict] | None) -> Schema:
    if not isinstance(data, dict):
        raise MalformedSnapshotError("a snapshot must be a JSON object", entity="snapshot", path=path)
    raw_version = data.get("version")
    try:
        version = int(str(raw_version).strip())
    except (TypeError, ValueError):
        raise UnsupportedVersionError(
            f"snapshot version {raw_version!r} is not a number", version=raw_version, kind="snapshot"
        ) from None
    if uses_entity_format(data, version):
        return _from_entities(data, version=version, path=path, state=state)
    return _from_nested(data, path=path)
