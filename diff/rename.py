"""Rename disambiguation.

A drop next to an add is ambiguous on purpose: the differ cannot know whether the
operator renamed something or replaced it, and guessing wrong silently deletes data.
This module therefore keeps the two concerns apart.

* :func:`normalize_renames` turns an explicit rename specification into a validated
  :class:`RenameMap`. Explicit renames are applied as ``RENAME`` statements.
* :func:`suggest` scores every drop/add pairing and returns :class:`Suggestion`
  records with a confidence and an ``ambiguous`` flag. Nothing is applied from here.
* ``renames="auto"`` on :func:`diff.plan` feeds only *confident and unambiguous*
  suggestions back into the map, which is the safest automated behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Mapping, Sequence

from .schema import Schema, SchemaError, Table, check_identifier
from .typenorm import canonical_type

TABLE_WEIGHTS = {"name": 0.2, "columns": 0.45, "types": 0.2, "primary_key": 0.15}
COLUMN_WEIGHTS = {"name": 0.35, "type": 0.45, "nullable": 0.1, "position": 0.1}
RECOMMEND_THRESHOLD = 0.75
AMBIGUITY_MARGIN = 0.1


class RenameError(ValueError):
    """Raised when a rename specification contradicts the two schemas."""


@dataclass(frozen=True)
class Suggestion:
    kind: str  # "table" | "column"
    source: str
    target: str
    table: str = ""
    confidence: float = 0.0
    ambiguous: bool = False
    detail: str = ""
    alternatives: tuple[tuple[str, float], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "table": self.table or self.source,
            "from": self.source,
            "to": self.target,
            "confidence": round(self.confidence, 4),
            "ambiguous": self.ambiguous,
            "recommended": self.recommended,
            "detail": self.detail,
            "alternatives": [{"to": name, "confidence": round(score, 4)} for name, score in self.alternatives],
        }

    @property
    def recommended(self) -> bool:
        return not self.ambiguous and self.confidence >= RECOMMEND_THRESHOLD


@dataclass
class RenameMap:
    """Validated renames, keyed by the *before* names."""

    tables: dict[str, str] = field(default_factory=dict)
    columns: dict[tuple[str, str], str] = field(default_factory=dict)

    def table_target(self, before_name: str) -> str | None:
        return self.tables.get(before_name.lower())

    def table_source(self, after_name: str) -> str | None:
        for source, target in self.tables.items():
            if target.lower() == after_name.lower():
                return source
        return None

    def column_target(self, table: str, before_column: str) -> str | None:
        for (owner, name), target in self.columns.items():
            if owner.lower() == table.lower() and name.lower() == before_column.lower():
                return target
        return None

    def column_source(self, table: str, after_column: str) -> str | None:
        for (owner, name), target in self.columns.items():
            if owner.lower() == table.lower() and target.lower() == after_column.lower():
                return name
        return None

    def for_table(self, *names: str) -> dict[str, str]:
        """Column renames declared for a table, keyed by the before column name.

        Accepts every spelling the table goes by, so a rename can be declared under
        either its before or its after name.
        """
        keys = {n.lower() for n in names if n}
        return {name.lower(): target for (owner, name), target in self.columns.items() if owner.lower() in keys}

    def __bool__(self) -> bool:
        return bool(self.tables or self.columns)


_EMPTY = RenameMap()


def normalize_renames(spec: Any, before: Schema, after: Schema) -> RenameMap:
    """Validate a rename specification against the two parsed schemas."""
    if spec is None:
        return RenameMap()
    if isinstance(spec, str):
        if spec.lower() != "auto":
            raise RenameError(f'renames must be a mapping, a list or "auto", got {spec!r}')
        return auto_rename_map(before, after)
    if isinstance(spec, RenameMap):
        result = spec
    else:
        result = _parse_spec(spec)
    return _validate(result, before, after)


def _pick(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _entry_names(item: Mapping[str, Any], where: str) -> tuple[str, str]:
    source = _pick(item, "from", "old", "source", "fromName", "before", "currentName")
    target = _pick(item, "to", "new", "target", "toName", "after", "name")
    if not source or not target:
        raise RenameError(f'{where} needs both a source and a target name, got {dict(item)!r}')
    try:
        return (
            check_identifier(source, f"{where}.from"),
            check_identifier(target, f"{where}.to"),
        )
    except SchemaError as error:
        raise RenameError(f"{where}: {error}") from error


def _parse_spec(spec: Any) -> RenameMap:
    result = RenameMap()
    if isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        for i, item in enumerate(spec):
            if not isinstance(item, Mapping):
                raise RenameError(f"renames[{i}] must be an object")
            kind = str(_pick(item, "kind", "type") or "").lower()
            table = _pick(item, "table", "tableName")
            source, target = _entry_names(item, f"renames[{i}]")
            if kind == "table" or (kind == "" and not table):
                result.tables[source.lower()] = target
            elif kind == "column":
                if not table:
                    raise RenameError(f'renames[{i}] of kind "column" needs a table name')
                result.columns[(str(table).lower(), source.lower())] = target
            else:
                raise RenameError(f'renames[{i}].kind must be "table" or "column", got {kind!r}')
        return result

    if not isinstance(spec, Mapping):
        raise RenameError(f"renames must be an object or a list, got {type(spec).__name__}")
    if "tables" not in spec and "columns" not in spec:
        raise RenameError('renames object must use the "tables" and/or "columns" keys')

    for item in _named_items(spec.get("tables"), "renames.tables"):
        source, target = _entry_names(item, "renames.tables")
        result.tables[source.lower()] = target

    columns = spec.get("columns")
    if columns is None:
        return result
    if isinstance(columns, Mapping):
        for table_name, pairs in columns.items():
            table_key = str(table_name).lower()
            for item in _named_items(pairs, f"renames.columns.{table_name}"):
                source, target = _entry_names(item, f"renames.columns.{table_name}")
                result.columns[(table_key, source.lower())] = target
    elif isinstance(columns, Sequence):
        for i, item in enumerate(columns):
            if not isinstance(item, Mapping):
                raise RenameError(f"renames.columns[{i}] must be an object")
            table_name = _pick(item, "table", "tableName")
            if not table_name:
                raise RenameError(f'renames.columns[{i}] needs a "table" name')
            source, target = _entry_names(item, f"renames.columns[{i}]")
            result.columns[(str(table_name).lower(), source.lower())] = target
    else:
        raise RenameError('renames."columns" must be an object keyed by table or a list')
    return result


def _named_items(value: Any, where: str) -> list[Mapping[str, Any]]:
    """Accept ``{"old": "new"}``, ``{"old": {"to": "new"}}`` or ``[{"from","to"}]``."""
    if value is None:
        return []
    if isinstance(value, Mapping):
        out: list[Mapping[str, Any]] = []
        for key, item in value.items():
            if isinstance(item, str):
                out.append({"from": key, "to": item})
            elif isinstance(item, Mapping):
                entry = dict(item)
                entry.setdefault("from", key)
                out.append(entry)
            else:
                raise RenameError(f"{where}.{key} must be a string or an object")
        return out
    if isinstance(value, Sequence):
        for item in value:
            if not isinstance(item, Mapping):
                raise RenameError(f"{where} entries must be objects")
        return list(value)
    raise RenameError(f"{where} must be an object or a list")


def _validate(renames: RenameMap, before: Schema, after: Schema) -> RenameMap:
    for source, target in renames.tables.items():
        before_table = before.table(source)
        if before_table is None:
            raise RenameError(f"cannot rename table {source!r}: it is not in the before schema")
        if after.table(target) is None:
            raise RenameError(f"cannot rename table {source!r} to {target!r}: it is not in the after schema")
        if after.table(source) is not None and source.lower() != target.lower():
            raise RenameError(
                f"table rename {source!r} -> {target!r} is ambiguous: {source!r} is still in the after schema, "
                "so it is being replaced rather than renamed (a name swap needs a temporary table)"
            )
    if len({t.lower() for t in renames.tables.values()}) != len(renames.tables):
        raise RenameError("two tables cannot be renamed to the same name")
    staying = {t.name.lower() for t in before.tables if t.name.lower() not in renames.tables}
    for target in renames.tables.values():
        if target.lower() in staying:
            raise RenameError(
                f"cannot rename onto {target!r}: that table keeps its name, so the rename would overwrite it"
            )

    for (table_name, column), target in renames.columns.items():
        table = _resolve_table(before, renames, table_name)
        if table is None:
            raise RenameError(f"cannot rename column {table_name!r}.{column!r}: table {table_name!r} is not in the before schema")
        if table.column(column) is None:
            raise RenameError(f"cannot rename column {table_name!r}.{column!r}: no such column in the before schema")
        after_table = _after_table(after, renames, table_name)
        if after_table is None or after_table.column(target) is None:
            raise RenameError(
                f"cannot rename column {table_name!r}.{column!r} to {target!r}: no such column in the after schema"
            )
    return renames


def _resolve_table(schema: Schema, renames: RenameMap, name: str) -> Table | None:
    """Find ``name`` in ``schema``, following table renames in both directions."""
    table = schema.table(name)
    if table is not None:
        return table
    source = renames.table_source(name)
    return schema.table(source) if source else None


def _after_table(schema: Schema, renames: RenameMap, before_name: str) -> Table | None:
    target = renames.table_target(before_name) or before_name
    return schema.table(target)


def suggest(before: Schema, after: Schema, renames: RenameMap | None = None) -> list[Suggestion]:
    """Rank every drop/add pairing that could plausibly be a rename."""
    renames = renames or _EMPTY
    suggestions: list[Suggestion] = []
    suggestions.extend(_suggest_tables(before, after, renames))
    suggestions.extend(_suggest_columns(before, after, renames))
    return suggestions


def _suggest_tables(before: Schema, after: Schema, renames: RenameMap) -> list[Suggestion]:
    dropped = [t for t in before.tables if t.name.lower() not in {k.lower() for k in renames.tables}
               and after.table(t.name) is None]
    added = [t for t in after.tables if t.name.lower() not in {v.lower() for v in renames.tables.values()}
             and before.table(t.name) is None]
    if not dropped or not added:
        return []
    scores = {
        (d.name, a.name): _table_score(d, a, before.dialect)
        for d in dropped
        for a in added
    }
    claimed: dict[str, list[str]] = {}
    for d in dropped:
        ranked = sorted(((a.name, scores[(d.name, a.name)]) for a in added), key=lambda kv: (-kv[1], kv[0].lower()))
        for name, _ in ranked:
            claimed.setdefault(name, []).append(d.name)
    out: list[Suggestion] = []
    for d in dropped:
        ranked = sorted(((a.name, scores[(d.name, a.name)]) for a in added), key=lambda kv: (-kv[1], kv[0].lower()))
        best_name, best = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        rival = [s for s in claimed[best_name] if s != d.name]
        ambiguous = (len(ranked) > 1 and best - runner_up < AMBIGUITY_MARGIN) or bool(
            rival and best - scores[(rival[0], best_name)] < AMBIGUITY_MARGIN
        )
        out.append(Suggestion(
            kind="table",
            source=d.name,
            target=best_name,
            table=d.name,
            confidence=best,
            ambiguous=ambiguous,
            detail=_table_detail(d, after.table(best_name), before.dialect, best),
            alternatives=tuple(ranked[1:4]),
        ))
    return out


def _table_score(dropped: Table, added: Table, dialect: str) -> float:
    before_names = {c.lower() for c in dropped.column_names}
    after_names = {c.lower() for c in added.column_names}
    union = before_names | after_names
    jaccard = len(before_names & after_names) / len(union) if union else 0.0
    before_types = sorted(canonical_type(dialect, c.type) for c in dropped.columns)
    after_types = sorted(canonical_type(dialect, c.type) for c in added.columns)
    shared = sum(1 for t in after_types if before_types.count(t)) if before_types else 0
    overlap = shared / max(len(before_types), len(after_types), 1)
    pk_same = bool(dropped.primary_key) and bool(added.primary_key) and dropped.primary_key.signature == added.primary_key.signature
    name_sim = SequenceMatcher(None, dropped.name.lower(), added.name.lower()).ratio()
    return round(
        TABLE_WEIGHTS["name"] * name_sim
        + TABLE_WEIGHTS["columns"] * jaccard
        + TABLE_WEIGHTS["types"] * overlap
        + TABLE_WEIGHTS["primary_key"] * (1.0 if pk_same else 0.0),
        4,
    )


def _table_detail(dropped: Table, added: Table | None, dialect: str, score: float) -> str:
    if added is None:
        return ""
    shared = {c.lower() for c in dropped.column_names} & {c.lower() for c in added.column_names}
    return (
        f"{len(shared)}/{len(added.column_names)} columns in common, "
        f"type signature match {int(score * 100)}%"
    )


def _suggest_columns(before: Schema, after: Schema, renames: RenameMap) -> list[Suggestion]:
    out: list[Suggestion] = []
    for before_table in before.tables:
        after_name = renames.table_target(before_table.name) or before_table.name
        after_table = after.table(after_name)
        if after_table is None:
            continue
        column_renames = renames.for_table(before_table.name, after_name)
        renamed = {k.lower() for k in column_renames}
        dropped = [c for c in before_table.columns if c.name.lower() not in {n.lower() for n in after_table.column_names}
                   and c.name.lower() not in renamed]
        added = [c for c in after_table.columns if c.name.lower() not in {n.lower() for n in before_table.column_names}
                 and c.name.lower() not in {v.lower() for v in column_renames.values()}]
        if not dropped or not added:
            continue
        scores = {(d.name, a.name): _column_score(d, a, before.dialect, before_table, after_table)
                  for d in dropped for a in added}
        claimed: dict[str, list[str]] = {}
        for d in dropped:
            for a in added:
                claimed.setdefault(a.name, []).append(d.name)
        for d in dropped:
            ranked = sorted(((a.name, scores[(d.name, a.name)]) for a in added), key=lambda kv: (-kv[1], kv[0].lower()))
            best_name, best = ranked[0]
            runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
            rival = [s for s in claimed[best_name] if s != d.name]
            ambiguous = (len(ranked) > 1 and best - runner_up < AMBIGUITY_MARGIN) or bool(
                rival and best - scores[(rival[0], best_name)] < AMBIGUITY_MARGIN
            )
            out.append(Suggestion(
                kind="column",
                source=d.name,
                target=best_name,
                table=before_table.name,
                confidence=best,
                ambiguous=ambiguous,
                detail=(
                    f"declared type {d.type!r} -> {after_table.column(best_name).type!r} in table "
                    f"{before_table.name!r}"
                ),
                alternatives=tuple(ranked[1:4]),
            ))
    return out


def _column_score(source, target, dialect: str, before_table: Table, after_table: Table) -> float:
    src_type = canonical_type(dialect, source.type)
    dst_type = canonical_type(dialect, target.type)
    if src_type == dst_type:
        type_score = 1.0
    elif src_type.split("(")[0] == dst_type.split("(")[0]:
        type_score = 0.5
    else:
        type_score = 0.0
    name_sim = SequenceMatcher(None, source.name.lower(), target.name.lower()).ratio()
    nullable = 1.0 if source.nullable == target.nullable else 0.0
    positions = {n.lower(): i for i, n in enumerate(before_table.column_names)}
    target_positions = {n.lower(): i for i, n in enumerate(after_table.column_names)}
    position = 1.0 if abs(positions.get(source.name.lower(), -99) - target_positions.get(target.name.lower(), -99)) <= 1 else 0.0
    return round(
        COLUMN_WEIGHTS["name"] * name_sim
        + COLUMN_WEIGHTS["type"] * type_score
        + COLUMN_WEIGHTS["nullable"] * nullable
        + COLUMN_WEIGHTS["position"] * position,
        4,
    )


def auto_rename_map(before: Schema, after: Schema, threshold: float = RECOMMEND_THRESHOLD) -> RenameMap:
    """Build a rename map from suggestions that are both confident and unambiguous."""
    result = RenameMap()
    for suggestion in suggest(before, after):
        if suggestion.ambiguous or suggestion.confidence < threshold:
            continue
        if suggestion.kind == "table":
            if suggestion.source.lower() in result.tables:
                continue
            result.tables[suggestion.source.lower()] = suggestion.target
        else:
            result.columns[(suggestion.table.lower(), suggestion.source.lower())] = suggestion.target
    return result


def describe_unmatched(before: Schema, after: Schema, renames: RenameMap) -> dict[str, list[str]]:
    """Names that stay drop+add pairs, used to annotate destructive statements."""
    suggestions = suggest(before, after, renames)
    return {
        "tables": [f"{s.source} -> {s.target}" for s in suggestions if s.kind == "table" and s.recommended],
        "columns": [f"{s.table}.{s.source} -> {s.target}" for s in suggestions if s.kind == "column" and s.recommended],
    }
