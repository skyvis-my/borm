"""The comparison engine behind :func:`diff.plan`.

Pipeline: match tables and columns through the rename map, classify every difference,
order the result as expand -> backfill -> contract, then let the dialect module decide
whether a change is a direct DDL statement or a copy-first SQLite rebuild.

Nothing here invents data. Where a change cannot be applied without a value the operator
must supply (adding a ``NOT NULL`` column to a table that may hold rows), the plan is
split into an additive statement followed by an enforcing statement, and the enforcing
statement's ``reason`` says it fails until rows are backfilled.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Sequence

from . import postgres, sqlite
from .changes import BACKFILL, CONTRACT, EXPAND, PHASES, POST, Change
from .dependency import order_creations, order_drops
from .rename import RenameMap, normalize_renames, suggest
from .schema import Column, ForeignKey, Index, Schema, Table, parse_schema, truncate_identifier
from .typenorm import canonical_type, cast_type, is_auto_increment, type_change

SHADOW_SUFFIX = "__expansion_tmp"
MIN_NATIVE_DROP_COLUMN = (3, 35)


def plan(
    before: Any,
    after: Any,
    renames: Any = None,
    *,
    expand_contract: bool = False,
    min_sqlite_version: Sequence[int] = MIN_NATIVE_DROP_COLUMN,
) -> list[dict[str, Any]]:
    """Return the migration from ``before`` to ``after`` as a list of statements.

    Each entry has ``sql``, ``destructive`` and ``reason``, plus ``phase``, ``kind`` and
    ``table`` for tooling. ``renames`` is ``None``, an explicit specification (see
    :mod:`diff.rename`) or ``"auto"`` to accept only confident, unambiguous inference.
    """
    return [
        change.as_dict()
        for change in diff(
            before, after, renames, expand_contract=expand_contract, min_sqlite_version=min_sqlite_version
        )
    ]


def diff(
    before: Any,
    after: Any,
    renames: Any = None,
    *,
    expand_contract: bool = False,
    min_sqlite_version: Sequence[int] = MIN_NATIVE_DROP_COLUMN,
) -> list[Change]:
    b = parse_schema(before)
    a = parse_schema(after)
    if b.dialect != a.dialect:
        raise ValueError(f"cannot diff a {b.dialect} schema against a {a.dialect} schema")
    renames_map = normalize_renames(renames, b, a)
    changes = _diff_schemas(b, a, renames_map, expand_contract, tuple(min_sqlite_version))
    # Stable sort: each table's statements stay grouped exactly as emitted, while the
    # phase labels still force pre/post into place.
    return sorted(changes, key=lambda change: PHASES.index(change.phase) if change.phase in PHASES else len(PHASES))


# --------------------------------------------------------------------------
# schema level
# --------------------------------------------------------------------------


def _diff_schemas(
    b: Schema, a: Schema, ren: RenameMap, expand_contract: bool, version: tuple[int, ...]
) -> list[Change]:
    pre: list[Change] = []
    expand: list[Change] = []
    backfill: list[Change] = []
    contract: list[Change] = []
    post: list[Change] = []
    hints = _build_hints(b, a, ren)
    dialect = a.dialect

    pairs = _table_pairs(b, a, ren)
    paired_before = {source.name.lower() for source, _ in pairs}
    paired_after = {target.name.lower() for _, target in pairs}
    dropped_tables = [t for t in b.tables if t.name.lower() not in paired_before]
    added_tables = [t for t in a.tables if t.name.lower() not in paired_after]

    # Keys that stand on a column about to be rewritten have to leave first, anywhere in the
    # schema, so this pass runs over every pair before a single column statement is emitted.
    detached = _Detached()
    detach_contract: list[Change] = []
    detach_post: list[Change] = []
    if dialect == postgres.DIALECT:
        detach_contract, detach_post, detached = _detach_keys_for_rewrites(pairs, ren)

    # 1. Table renames first: every later statement addresses the new names.
    for source, target in pairs:
        if source.name.lower() == target.name.lower():
            continue
        expand.append(Change(
            sql=(postgres.rename_table(source, target.name) if dialect == postgres.DIALECT
                 else sqlite.rename_table(source.name, target.name)),
            destructive=False,
            reason=(
                f"table {source.name!r} is renamed to {target.name!r}; renaming keeps rows, keys and indexes "
                "instead of dropping and recreating the table"
            ),
            phase=EXPAND,
            kind="rename_table",
            table=target.name,
        ))

    # 2. New tables, parents before children.
    if added_tables:
        _emit_created_tables(dialect, b, a, added_tables, pairs, expand, post)

    # 3. Surviving tables, in after-schema order for stable output.
    for source, target in pairs:
        # A rebuilt or altered table already carries its new name in the database, but a
        # declared column rename is still keyed by the name the operator wrote it under.
        original = source.name
        if source.name.lower() != target.name.lower():
            source = replace(source, name=target.name)
        _diff_table(dialect, source, target, ren, original, expand_contract, version, hints, detached,
                    expand, backfill, contract, post)

    # 4. Dropped tables, children before parents.
    _emit_dropped_tables(dialect, b, a, dropped_tables, hints, contract)

    if dialect == sqlite.DIALECT and _needs_pragmas(pairs, contract):
        pre.extend(sqlite.pragmas_for_rebuild())
        post.extend(sqlite.pragmas_after_rebuild())

    out = pre + expand + backfill + detach_contract + contract + detach_post + post
    return out


# --------------------------------------------------------------------------
# keys held back from a column rewrite
# --------------------------------------------------------------------------


class _Detached:
    """Foreign keys the plan moved aside so PostgreSQL can rewrite the columns they use.

    Entries are keyed by (owner table as later statements name it, key signature).
    """

    def __init__(self) -> None:
        self.dropped: set[tuple[str, tuple[str, ...]]] = set()

    def will_drop(self, owner: str, fk: ForeignKey) -> bool:
        return (owner.lower(), fk.signature) in self.dropped


def _followed_renames(
    keys: Sequence[ForeignKey], ren: RenameMap, owner: str
) -> tuple[list[ForeignKey], dict[tuple, ForeignKey]]:
    """Before-side keys restated with the names the schema uses now, plus how each was called.

    Both dialects follow a declared table or column rename inside an existing key definition,
    so a key that only moved with the thing it points at is not a change: leaving its signature
    spelled the old way would drop and rebuild it for nothing, destructively. The second value
    maps a restated signature back to the declared key, whose name the server still holds it at.
    """
    shifted = ren.for_table(owner)
    restated: list[ForeignKey] = []
    declared: dict[tuple, ForeignKey] = {}
    for fk in keys:
        moved = ren.tables.get(fk.ref_table.lower()) or fk.ref_table
        columns = tuple(shifted.get(c.lower(), c) for c in fk.columns)
        parent_shifted = ren.for_table(fk.ref_table, moved)
        ref_columns = tuple(parent_shifted.get(c.lower(), c) for c in fk.ref_columns)
        current = fk
        if (columns, moved, ref_columns) != (fk.columns, fk.ref_table, fk.ref_columns):
            current = replace(fk, columns=columns, ref_table=moved, ref_columns=ref_columns)
        restated.append(current)
        declared.setdefault(current.signature, fk)
    return restated, declared


def _rewritten_columns(source: Table, target: Table, ren: RenameMap, original_name: str) -> set[str]:
    """Before-column names whose stored type PostgreSQL is about to rewrite.

    A rename is dependency-safe here: PostgreSQL rewrites the definitions that name the
    column, so a key follows it. Only a type change or a drop strands the key.
    """
    _, _, dropped, kept = _column_matching(source, target, ren, original_name)
    blocked = {column.name.lower() for column in dropped}
    for before_col, after_col in kept:
        if type_change(postgres.DIALECT, before_col.type, after_col.type) != "equal":
            blocked.add(before_col.name.lower())
    return blocked


def _key_is_blocked(fk: ForeignKey, owner: str, blocked: dict[str, set[str]]) -> bool:
    """True when either end of ``fk`` names a column that is about to be rewritten."""
    if {c.lower() for c in fk.columns} & blocked.get(owner.lower(), set()):
        return True
    return bool({c.lower() for c in fk.ref_columns} & blocked.get(fk.ref_table.lower(), set()))


def _detach_keys_for_rewrites(
    pairs: Sequence[tuple[Table, Table]], ren: RenameMap
) -> tuple[list[Change], list[Change], _Detached]:
    """Drop every key that stands on a rewrite, ahead of the column work, and re-add the survivors.

    PostgreSQL refuses ``ALTER COLUMN ... SET DATA TYPE`` and ``DROP COLUMN`` while a foreign
    key names the column, from either side, so those keys have to leave the table first.
    Keys whose rule also changed keep their new definition through the per-table diff.
    """
    contract: list[Change] = []
    post: list[Change] = []
    detached = _Detached()
    blocked: dict[str, set[str]] = {}
    survivors: dict[str, tuple[Table, Table]] = {}
    for physical, target in pairs:
        columns = _rewritten_columns(physical, target, ren, physical.name)
        if physical.name.lower() != target.name.lower():
            # Statements run after the rename, so they address the table by its new name,
            # while a key still has to be dropped under the name the server holds it at.
            source = replace(physical, name=target.name)
            blocked[physical.name.lower()] = columns
        else:
            source = physical
        blocked[target.name.lower()] = columns
        survivors[target.name.lower()] = (source, target, physical)
    if not any(blocked.values()):
        return contract, post, detached

    for owner, (source, target, physical) in survivors.items():
        restated, declared = _followed_renames(source.foreign_keys, ren, source.name)
        for fk in restated:
            if not _key_is_blocked(fk, owner, blocked):
                continue
            detached.dropped.add((owner, fk.signature))
            original = declared.get(fk.signature, fk)
            name = postgres.foreign_key_name(physical, original)
            contract.append(_drop_foreign_key_change(
                physical, target, original,
                f"foreign key {name!r} is detached from {target.name} before the columns it uses are rewritten; "
                "it is not enforced between the two statements",
            ))
            survivor = next((other for other in target.foreign_keys if other.signature == fk.signature), None)
            if survivor is None:
                continue  # the rule changed too, so the per-table diff adds the new definition back
            post.append(_add_foreign_key_change(
                target, survivor, "the columns it uses were rewritten and the key is unchanged",
            ))
    return contract, post, detached


def _needs_pragmas(pairs: Sequence[tuple[Table, Table]], contract: Sequence[Change]) -> bool:
    renamed = any(source.name.lower() != target.name.lower() for source, target in pairs)
    rebuilt = any(change.kind.startswith("rebuild_") for change in contract)
    return renamed or rebuilt


def _table_pairs(b: Schema, a: Schema, ren: RenameMap) -> list[tuple[Table, Table]]:
    """(before, after) table pairs, explicit renames first, then same-name matches."""
    pairs: list[tuple[Table, Table]] = []
    taken: set[str] = set()
    for source_name, target_name in ren.tables.items():
        before_table, after_table = b.table(source_name), a.table(target_name)
        if before_table and after_table:
            pairs.append((before_table, after_table))
            taken.add(target_name.lower())
    for after_table in a.tables:
        if after_table.name.lower() in taken:
            continue
        before_table = b.table(after_table.name)
        if before_table is not None and before_table.name.lower() not in {p[0].name.lower() for p in pairs}:
            pairs.append((before_table, after_table))
            taken.add(after_table.name.lower())
    return pairs


def _combined(b: Schema, a: Schema) -> Schema:
    """After schema plus tables that only exist in ``before``, for dependency ordering."""
    names = {t.name.lower() for t in a.tables}
    return a.replace_tables(list(a.tables) + [t for t in b.tables if t.name.lower() not in names])


def _emit_created_tables(
    dialect: str,
    b: Schema,
    a: Schema,
    added: Sequence[Table],
    pairs: Sequence[tuple[Table, Table]],
    expand: list[Change],
    post: list[Change],
) -> None:
    ordered, deferred = order_creations(_combined(b, a), added)
    deferred_keys = {(table.name.lower(), fk.signature) for table, fk in deferred}
    created_before: set[str] = set()
    # Tables that exist in the database under an after-schema name already: untouched
    # ones plus renamed ones, whose rename ran in the expand phase above.
    already_there = {target.name.lower() for target in a.tables if target.name.lower() not in {t.name.lower() for t in added}}
    already_there |= {source.name.lower() for source, _ in pairs}
    for table in ordered:
        inline, late = _split_foreign_keys(table, created_before, already_there, dialect, deferred_keys)
        expand.append(Change(
            sql=_create_table(dialect, table, inline),
            destructive=False,
            reason=f"table {table.name!r} is new, so creating it cannot affect existing data",
            phase=EXPAND,
            kind="create_table",
            table=table.name,
        ))
        created_before.add(table.name.lower())
        for fk in late:
            post.append(_add_foreign_key_change(table, fk, "the table it references is created later or lives in a dependency loop"))
        for index in table.indexes:
            post.append(_create_index_change(dialect, table, index, f"index {index.name!r} on the new table {table.name!r}"))


def _split_foreign_keys(
    table: Table,
    created_before: set[str],
    already_there: set[str],
    dialect: str,
    deferred: set[tuple[str, tuple]],
) -> tuple[list[ForeignKey], list[ForeignKey]]:
    """Constraints that can be inlined versus those needing a later ``ALTER TABLE``.

    SQLite does not validate a foreign key target at creation time, so everything can be
    inlined there. PostgreSQL needs the target to exist.
    """
    if dialect == sqlite.DIALECT:
        return list(table.foreign_keys), []
    inline: list[ForeignKey] = []
    late: list[ForeignKey] = []
    for fk in table.foreign_keys:
        target = fk.ref_table.lower()
        if (table.name.lower(), fk.signature) in deferred:
            late.append(fk)
        elif target == table.name.lower() or target in created_before or target in already_there:
            inline.append(fk)
        else:
            late.append(fk)
    return inline, late


def _create_table(dialect: str, table: Table, foreign_keys: Sequence[ForeignKey]) -> str:
    if dialect == postgres.DIALECT:
        return postgres.create_table(table, foreign_keys)
    return sqlite.create_table(replace(table, foreign_keys=tuple(foreign_keys)))


def _emit_dropped_tables(
    dialect: str, b: Schema, a: Schema, dropped: Sequence[Table], hints: dict[str, str], contract: list[Change]
) -> None:
    if not dropped:
        return
    by_name = {t.name.lower(): t for t in dropped}
    dropped_names = set(by_name)
    for name in order_drops(b, [t.name for t in dropped]):
        table = by_name.get(name.lower())
        if table is None:
            continue
        children = [
            (child, fk)
            for child in b.tables
            if child.name.lower() not in dropped_names and a.table(child.name) is not None
            for fk in child.foreign_keys
            if fk.ref_table.lower() == table.name.lower()
        ]
        hint = hints.get(f"table|{table.name.lower()}", "")
        if dialect == postgres.DIALECT:
            # The per-table pass already dropped every key the after schema gives up.
            emitted = {change.sql for change in contract if change.kind == "drop_foreign_key"}
            for child, fk in children:
                sql = postgres.drop_constraint(child, postgres.foreign_key_name(child, fk))
                if sql in emitted:
                    continue
                emitted.add(sql)
                contract.append(Change(
                    sql=sql,
                    destructive=True,
                    reason=(
                        f"foreign key {postgres.foreign_key_name(child, fk)!r} on {child.name} is dropped because "
                        f"{table.name}, which it points at, is being dropped; PostgreSQL refuses to drop a referenced table"
                    ),
                    phase=CONTRACT,
                    kind="drop_foreign_key",
                    table=child.name,
                ))
        note = (
            f" {', '.join(sorted({c.name for c, _ in children}))} keep a key pointing at nothing once it is gone."
            if children and dialect == sqlite.DIALECT else ""
        )
        contract.append(Change(
            sql=postgres.drop_table(table) if dialect == postgres.DIALECT else sqlite.drop_table(table),
            destructive=True,
            reason=f"table {table.name!r} is gone from the schema and every row in it is deleted.{note}"
            + (f" {hint}" if hint else ""),
            phase=CONTRACT,
            kind="drop_table",
            table=table.name,
        ))


def _build_hints(b: Schema, a: Schema, ren: RenameMap) -> dict[str, str]:
    """Surface unapplied rename inference on the statements that lose the data."""
    hints: dict[str, str] = {}
    for suggestion in suggest(b, a, ren):
        if suggestion.kind == "table":
            key = f"table|{suggestion.source.lower()}"
            detail = (
                f" If {suggestion.source!r} was renamed to {suggestion.target!r}, declare it in renames to keep the rows."
                if not suggestion.ambiguous and suggestion.confidence >= 0.5
                else " A same-name table was added; if this is a rename, declare it in renames to keep the rows."
            )
        else:
            key = f"column|{suggestion.table.lower()}|{suggestion.source.lower()}"
            detail = (
                f" If {suggestion.table}.{suggestion.source} was renamed to {suggestion.target}, declare it in renames "
                "to keep the values."
                if not suggestion.ambiguous and suggestion.confidence >= 0.5
                else " If this column was renamed, declare it in renames to keep the values."
            )
        hints[key] = (hints.get(key, "") + detail).strip()
    return hints


# --------------------------------------------------------------------------
# table level
# --------------------------------------------------------------------------


def _diff_table(
    dialect: str,
    source: Table,
    target: Table,
    ren: RenameMap,
    original_name: str,
    expand_contract: bool,
    version: tuple[int, ...],
    hints: dict[str, str],
    detached: _Detached,
    expand: list[Change],
    backfill: list[Change],
    contract: list[Change],
    post: list[Change],
) -> None:
    column_map, added, dropped, kept = _column_matching(source, target, ren, original_name)
    physical = _before_identity(source, original_name)
    pk_changed = (source.primary_key.signature if source.primary_key else ()) != (
        target.primary_key.signature if target.primary_key else ()
    )
    before_keys, declared_keys = _followed_renames(source.foreign_keys, ren, source.name)
    fk_added, fk_dropped = _match_by_signature(before_keys, target.foreign_keys)
    idx_added, idx_dropped, idx_changed, idx_relabelled = _match_indexes(source, target)
    needs_value = [c for c in added if not c.nullable and c.default is None]

    if dialect == sqlite.DIALECT:
        reasons = _sqlite_rebuild_reasons(source, target, kept, added, dropped, pk_changed, fk_added, fk_dropped,
                                          needs_value, version)
        if reasons:
            lost = [c.name for c in dropped if c.name.lower() not in {v.lower() for v in column_map.values()}]
            keys = _lost_sqlite_keys(source, pk_changed, fk_dropped)
            contract.extend(sqlite.rebuild(source, target, column_map, lost_columns=lost,
                                           dropped_keys=keys, note="; ".join(reasons)))
            return

    for column in added:
        _emit_add_column(dialect, target, column, needs_value, expand, contract, post)
    for before_col, after_col in kept:
        _emit_column_changes(dialect, target, before_col, after_col, expand_contract, expand, backfill, contract)
    for column in dropped:
        _emit_drop_column(dialect, target, column, hints, contract)

    if dialect == postgres.DIALECT:
        _emit_primary_key_change(physical, target, pk_changed, contract, post)
    _emit_fk_changes(dialect, target, physical, declared_keys, before_keys, fk_added, fk_dropped,
                     detached, post, contract)
    _emit_index_changes(dialect, target, idx_added, idx_dropped, idx_changed, idx_relabelled, post, contract)


def _before_identity(source: Table, original_name: str) -> Table:
    """``source`` under the name the server still knows the table by.

    PostgreSQL keeps constraint names through a table or column rename, and these names are
    derived here, so a statement that drops or renames a key has to address the old spelling.
    """
    if not original_name or original_name == source.name:
        return source
    return replace(source, name=original_name)


def _lost_sqlite_keys(source: Table, pk_changed: bool, fk_dropped: Sequence[ForeignKey]) -> list[str]:
    """Constraints a copy-first rebuild stops enforcing, worded for the destructive flag."""
    keys: list[str] = []
    if pk_changed and source.primary_key is not None:
        keys.append(f"the primary key on ({', '.join(source.primary_key.columns)})")
    for fk in fk_dropped:
        keys.append(
            f"the foreign key ({', '.join(fk.columns)}) to {fk.ref_table}({', '.join(fk.ref_columns)})"
        )
    return keys


def _sqlite_rebuild_reasons(
    source: Table,
    target: Table,
    kept: Sequence[tuple[Column, Column]],
    added: Sequence[Column],
    dropped: Sequence[Column],
    pk_changed: bool,
    fk_added: Sequence[ForeignKey],
    fk_dropped: Sequence[ForeignKey],
    needs_value: Sequence[Column],
    version: tuple[int, ...],
) -> list[str]:
    """What SQLite cannot express with ALTER TABLE, i.e. why a rebuild is required."""
    reasons: list[str] = []
    for before_col, after_col in kept:
        label = f"{target.name}.{after_col.name}"
        if before_col.name.lower() != after_col.name.lower() and not sqlite.can_rename_columns_natively(version):
            reasons.append(
                f"{label} is renamed from {before_col.name!r} but RENAME COLUMN needs SQLite "
                f"{'.'.join(map(str, sqlite.NATIVE_RENAME_COLUMN))}, so the rename has to go through a rebuild"
            )
        if type_change(sqlite.DIALECT, before_col.type, after_col.type) != "equal":
            reasons.append(
                f"{label} changes declared type {before_col.type!r} -> {after_col.type!r} "
                f"(affinity {canonical_type(sqlite.DIALECT, before_col.type)} -> {canonical_type(sqlite.DIALECT, after_col.type)}), "
                "which SQLite cannot alter in place"
            )
        # A single SQLite INTEGER PRIMARY KEY aliases the non-null rowid.
        # Kit 0.x and RC differ on whether they spell out NOT NULL.
        rowid_alias = all(
            table.primary_key is not None
            and table.primary_key.columns == (column.name,)
            and column.type.strip().upper() == "INTEGER"
            for table, column in ((source, before_col), (target, after_col))
        )
        if before_col.nullable != after_col.nullable and not rowid_alias:
            reasons.append(
                f"{label} changes NOT NULL, which SQLite cannot alter in place"
                + ("" if after_col.nullable else "; any row still holding NULL makes the rebuild fail, so backfill first")
            )
        if _default_key(before_col) != _default_key(after_col):
            reasons.append(f"{label} changes its DEFAULT, which SQLite cannot alter in place")
        if is_auto_increment(sqlite.DIALECT, before_col) != is_auto_increment(sqlite.DIALECT, after_col):
            reasons.append(f"{label} changes AUTOINCREMENT, which SQLite only accepts in CREATE TABLE")
    for column in added:
        if is_auto_increment(sqlite.DIALECT, column):
            reasons.append(
                f"{target.name}.{column.name} is a new AUTOINCREMENT column, which SQLite only accepts in CREATE TABLE"
            )
    if pk_changed:
        reasons.append(
            f"primary key on {target.name} changes from ({', '.join(source.primary_key.columns) if source.primary_key else ''}) "
            f"to ({', '.join(target.primary_key.columns) if target.primary_key else ''}), which SQLite cannot alter in place"
        )
    if fk_added or fk_dropped:
        parts = []
        if fk_added:
            parts.append("added " + ", ".join(fk.columns[0] for fk in fk_added))
        if fk_dropped:
            parts.append("removed " + ", ".join(fk.columns[0] for fk in fk_dropped))
        reasons.append(f"foreign keys on {target.name} are {parts} and SQLite stores them in the table definition")
    for column in dropped:
        if not sqlite.can_drop_column_natively(target, column, version):
            reasons.append(
                f"{target.name}.{column.name} cannot be dropped with ALTER TABLE because a key, index or constraint "
                "still depends on it"
            )
    if needs_value:
        reasons.append(
            f"{', '.join(c.name for c in needs_value)} is NOT NULL with no default, so it needs a rebuild that enforces "
            "the constraint after a backfill"
        )
    return reasons


def _column_matching(
    source: Table, target: Table, ren: RenameMap, original_name: str = ""
) -> tuple[dict[str, str], list[Column], list[Column], list[tuple[Column, Column]]]:
    """Return (after-column -> before-column map, added, dropped, kept pairs)."""
    explicit = ren.for_table(source.name, target.name, original_name)
    before_by_name = {c.name.lower(): c for c in source.columns}
    after_by_name = {c.name.lower(): c for c in target.columns}
    column_map: dict[str, str] = {}
    for name, col in after_by_name.items():
        if name in explicit:
            continue
        if name in before_by_name:
            column_map[name] = before_by_name[name].name
    for before_name, after_name in explicit.items():
        if before_name in before_by_name and after_name.lower() in after_by_name:
            column_map[after_name.lower()] = before_by_name[before_name].name
    used_sources = {v.lower() for v in column_map.values()}
    added = [col for name, col in after_by_name.items() if name not in column_map]
    dropped = [col for name, col in before_by_name.items() if name not in used_sources]
    kept = [(before_by_name[src.lower()], after_by_name[tgt]) for tgt, src in sorted(column_map.items())]
    return column_map, added, dropped, kept


def _default_key(column: Column, dialect: str = sqlite.DIALECT) -> str:
    if column.default is None:
        return ""
    value = column.default.sql(dialect)
    # Fold only entire SQL keywords. Quoted defaults keep their original case.
    if value.upper() in {"CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME", "TRUE", "FALSE", "NULL"}:
        return value.upper()
    return value


# --------------------------------------------------------------------------
# column level
# --------------------------------------------------------------------------


def _emit_add_column(dialect: str, table: Table, column: Column, needs_value: Sequence[Column],
                     expand: list[Change], contract: list[Change], post: list[Change]) -> None:
    auto = is_auto_increment(dialect, column)
    unenforced = any(column is other for other in needs_value)
    definition = column
    if dialect == postgres.DIALECT and auto:
        # The sequence is created separately, so the column is added as a plain integer.
        definition = replace(column, type=canonical_type(dialect, column.type), auto_increment=False)
    if unenforced:
        definition = replace(definition, nullable=True)

    sql = postgres.add_column(table, definition) if dialect == postgres.DIALECT else sqlite.add_column(table, definition)
    reason = f"column {table.name}.{column.name} is new, so no existing row is rewritten"
    if unenforced:
        reason += (
            "; it is added as NULL because it has no default, so backfill the existing rows before the "
            "NOT NULL statement that follows or that statement fails"
        )
    expand.append(Change(sql=sql, destructive=False, reason=reason, phase=EXPAND, kind="add_column", table=table.name))

    if dialect == postgres.DIALECT:
        if unenforced:
            contract.append(Change(
                sql=postgres.set_not_null(table, column),
                destructive=False,
                reason=(
                    f"{table.name}.{column.name} must be NOT NULL; this fails while any row still holds NULL, "
                    "so backfill first"
                ),
                phase=CONTRACT,
                kind="set_not_null",
                table=table.name,
            ))
        if auto:
            for statement in postgres.create_identity(table, column):
                post.append(Change(
                    sql=statement,
                    destructive=False,
                    reason=f"give {table.name}.{column.name} a sequence so future inserts receive an id",
                    phase=POST,
                    kind="create_identity",
                    table=table.name,
                ))


def _emit_drop_column(dialect: str, table: Table, column: Column, hints: dict[str, str], contract: list[Change]) -> None:
    hint = hints.get(f"column|{table.name.lower()}|{column.name.lower()}", "")
    sql = postgres.drop_column(table, column) if dialect == postgres.DIALECT else sqlite.drop_column(table, column)
    contract.append(Change(
        sql=sql,
        destructive=True,
        reason=(
            f"column {table.name}.{column.name} is gone from the schema and every value stored in it is deleted"
            + (f" {hint}" if hint else "")
        ),
        phase=CONTRACT,
        kind="drop_column",
        table=table.name,
    ))


def _emit_column_changes(dialect: str, table: Table, before_col: Column, after_col: Column, expand_contract: bool,
                         expand: list[Change], backfill: list[Change], contract: list[Change]) -> None:
    label = f"{table.name}.{after_col.name}"
    renamed = before_col.name.lower() != after_col.name.lower()
    kind = type_change(dialect, before_col.type, after_col.type)
    default_changed = _default_key(before_col, dialect) != _default_key(after_col, dialect)
    nullable_changed = before_col.nullable != after_col.nullable
    auto_changed = is_auto_increment(dialect, before_col) != is_auto_increment(dialect, after_col)

    if dialect == sqlite.DIALECT:
        # Rebuilds are handled by the caller; only a pure rename reaches SQLite here.
        if renamed:
            expand.append(Change(
                sql=sqlite.rename_column(table, before_col.name, after_col.name),
                destructive=False,
                reason=(
                    f"{label} was renamed from {before_col.name!r}; renaming keeps the stored values instead of "
                    "dropping and re-adding the column"
                ),
                phase=EXPAND,
                kind="rename_column",
                table=table.name,
            ))
        return

    if renamed:
        expand.append(Change(
            sql=postgres.rename_column(table, before_col, after_col.name),
            destructive=False,
            reason=(
                f"{label} was renamed from {before_col.name!r}; renaming is metadata only and keeps every value "
                "that ALTER COLUMN TYPE would have to recast"
            ),
            phase=EXPAND,
            kind="rename_column",
            table=table.name,
        ))

    staged = False
    if kind != "equal":
        source_name = after_col.name  # the rename above already moved the data
        detail = {
            "widen": "widening keeps every stored value",
            "narrow": "narrowing truncates or rejects values that no longer fit",
            "cast": "the target type is not a safe superset, so every value goes through the cast and may change meaning or fail",
        }[kind]
        if expand_contract and _expand_contract_type_change(table, source_name, after_col, expand, backfill, contract):
            staged = True
        else:
            contract.append(Change(
                sql=postgres.alter_type(table, after_col, cast_type(dialect, after_col)),
                destructive=kind in ("narrow", "cast"),
                reason=f"{label} changes type {before_col.type!r} -> {after_col.type!r}: {detail}",
                phase=CONTRACT,
                kind="alter_column_type",
                table=table.name,
            ))

    # The staged column is built with the final default and nullability, so the steps
    # below would either repeat it or undo it.
    if default_changed and not staged:
        if after_col.default is None:
            contract.append(Change(
                sql=postgres.drop_default(table, after_col),
                destructive=False,
                reason=(
                    f"{label} loses its default; future inserts store NULL unless the column is also NOT NULL, "
                    "existing rows are untouched"
                ),
                phase=CONTRACT,
                kind="drop_default",
                table=table.name,
            ))
        else:
            contract.append(Change(
                sql=postgres.set_default(table, after_col, after_col.default),
                destructive=False,
                reason=f"{label} gains or changes a default, which only affects future inserts",
                phase=EXPAND,
                kind="set_default",
                table=table.name,
            ))

    if nullable_changed and not staged:
        if after_col.nullable:
            contract.append(Change(
                sql=postgres.drop_not_null(table, after_col),
                destructive=False,
                reason=f"{label} becomes nullable; relaxing a constraint never rewrites stored rows",
                phase=EXPAND,
                kind="drop_not_null",
                table=table.name,
            ))
        else:
            contract.append(Change(
                sql=postgres.set_not_null(table, after_col),
                destructive=False,
                reason=(
                    f"{label} becomes NOT NULL; PostgreSQL scans the table and the statement fails while any row "
                    "still holds NULL, so backfill first"
                ),
                phase=CONTRACT,
                kind="set_not_null",
                table=table.name,
            ))

    if auto_changed:
        gaining = is_auto_increment(dialect, after_col)
        statements = postgres.create_identity(table, after_col) if gaining else postgres.drop_identity(table, after_col)
        for statement in statements:
            contract.append(Change(
                sql=statement,
                destructive=not gaining,
                reason=(
                    f"{label} "
                    + ("becomes auto incrementing, so a sequence is created and advanced past the current rows"
                       if gaining else "stops auto incrementing; the sequence is dropped and future inserts must supply a value")
                ),
                phase=CONTRACT,
                kind="create_identity" if gaining else "drop_identity",
                table=table.name,
            ))


def _expand_contract_type_change(table: Table, source_name: str, after_col: Column,
                                 expand: list[Change], backfill: list[Change], contract: list[Change]) -> bool:
    """Retype through a shadow column so the live column is never rewritten in place."""
    shadow = truncate_identifier(f"{after_col.name}{SHADOW_SUFFIX}")
    if table.column(shadow) is not None or after_col.name.lower() == shadow.lower():
        return False
    new_type = cast_type(postgres.DIALECT, after_col)
    staged = replace(after_col, name=shadow, nullable=True, default=None, auto_increment=False)
    expand.append(Change(
        sql=postgres.add_column(table, staged),
        destructive=False,
        reason=f"expand: {shadow!r} will hold {after_col.name} retyped to {after_col.type!r} without touching the live column",
        phase=EXPAND,
        kind="add_column",
        table=table.name,
    ))
    backfill.append(Change(
        sql=(f"UPDATE {postgres.qualify(table)} SET {postgres.quote(shadow)} = "
             f"CAST({postgres.quote(source_name)} AS {new_type})"),
        destructive=False,
        reason=(
            f"backfill: copy {source_name} into {shadow!r} through the cast, so rows that cannot convert fail here "
            "while the original column is still intact"
        ),
        phase=BACKFILL,
        kind="backfill",
        table=table.name,
    ))
    contract.append(Change(
        sql=postgres.drop_column(table, replace(after_col, name=source_name)),
        destructive=True,
        reason=f"contract: drop {source_name} once its retyped copy exists in {shadow!r}",
        phase=CONTRACT,
        kind="drop_column",
        table=table.name,
    ))
    contract.append(Change(
        sql=f"ALTER TABLE {postgres.qualify(table)} RENAME COLUMN {postgres.quote(shadow)} TO {postgres.quote(after_col.name)}",
        destructive=False,
        reason=f"contract: {shadow!r} takes over the name {after_col.name!r}",
        phase=CONTRACT,
        kind="rename_column",
        table=table.name,
    ))
    if after_col.default is not None:
        contract.append(Change(
            sql=postgres.set_default(table, after_col, after_col.default),
            destructive=False,
            reason=f"restore the default on the retyped {after_col.name}",
            phase=CONTRACT,
            kind="set_default",
            table=table.name,
        ))
    if not after_col.nullable:
        contract.append(Change(
            sql=postgres.set_not_null(table, after_col),
            destructive=False,
            reason=f"restore NOT NULL on the retyped {after_col.name}; rows that backfilled as NULL make this fail",
            phase=CONTRACT,
            kind="set_not_null",
            table=table.name,
        ))
    return True


# --------------------------------------------------------------------------
# keys and indexes
# --------------------------------------------------------------------------


def _match_by_signature(before: Sequence[ForeignKey], after: Sequence[ForeignKey]) -> tuple[list, list]:
    """(added, dropped) foreign keys, matched on what the rule does rather than what it is called."""
    before_by_sig = {fk.signature: fk for fk in before}
    after_by_sig = {fk.signature: fk for fk in after}
    shared = set(before_by_sig) & set(after_by_sig)
    added = [fk for s, fk in after_by_sig.items() if s not in shared]
    dropped = [fk for s, fk in before_by_sig.items() if s not in shared]
    return added, dropped


def _match_indexes(source: Table, target: Table) -> tuple[list[Index], list[Index], list[tuple[Index, Index]], list[tuple[Index, Index]]]:
    """(added, dropped, definition_changed, name_only_changed)."""
    before_by_name = {i.name.lower(): i for i in source.indexes}
    after_by_name = {i.name.lower(): i for i in target.indexes}
    before_by_sig = {i.signature: i for i in source.indexes}
    after_by_sig = {i.signature: i for i in target.indexes}
    relabelled_sig = {s for s in set(before_by_sig) & set(after_by_sig) if before_by_sig[s].name.lower() != after_by_sig[s].name.lower()}
    relabelled = [(before_by_sig[s], after_by_sig[s]) for s in sorted(relabelled_sig, key=lambda t: str(t))]
    relabelled_old = {old.name.lower() for old, _ in relabelled}
    relabelled_new = {new.name.lower() for _, new in relabelled}
    changed = [
        (before_by_name[name], index)
        for name, index in after_by_name.items()
        if name in before_by_name and before_by_name[name].signature != index.signature and name not in relabelled_new
    ]
    changed_new = {new.name.lower() for _, new in changed}
    dropped = [i for n, i in before_by_name.items() if n not in after_by_name and n not in relabelled_old and n not in {o.name.lower() for o, _ in changed}]
    added = [i for n, i in after_by_name.items() if n not in before_by_name and i.signature not in before_by_sig and n not in relabelled_new and n not in changed_new]
    return added, dropped, changed, relabelled


def _emit_primary_key_change(physical: Table, target: Table, pk_changed: bool,
                             contract: list[Change], post: list[Change]) -> None:
    if not pk_changed:
        if physical.primary_key is not None and target.primary_key is not None:
            old_name = postgres.primary_key_name(physical, physical.primary_key)
            new_name = postgres.primary_key_name(target, target.primary_key)
            if old_name.lower() != new_name.lower():
                post.append(Change(
                    sql=(f"ALTER TABLE {postgres.qualify(target)} RENAME CONSTRAINT "
                         f"{postgres.quote(old_name)} TO {postgres.quote(new_name)}"),
                    destructive=False,
                    reason=(
                        f"primary key constraint {old_name!r} is renamed to {new_name!r} because the table it is "
                        "named after changed; the columns it covers are unchanged"
                    ),
                    phase=POST,
                    kind="rename_constraint",
                    table=target.name,
                ))
        return
    if physical.primary_key:
        contract.append(Change(
            sql=postgres.drop_constraint(target, postgres.primary_key_name(physical, physical.primary_key)),
            destructive=True,
            reason=(
                f"primary key ({', '.join(physical.primary_key.columns)}) on {target.name} is removed or replaced; "
                "row identity disappears and foreign keys aimed at it stop being enforceable"
            ),
            phase=CONTRACT,
            kind="drop_primary_key",
            table=target.name,
        ))
    if target.primary_key:
        post.append(Change(
            sql=postgres.add_primary_key(target, target.primary_key, postgres.primary_key_name(target)),
            destructive=False,
            reason=(
                f"primary key ({', '.join(target.primary_key.columns)}) is enforced on {target.name}; it fails if "
                "existing rows are duplicated or NULL in those columns"
            ),
            phase=POST,
            kind="add_primary_key",
            table=target.name,
        ))


def _drop_foreign_key_change(physical: Table, target: Table, fk: ForeignKey, why: str) -> Change:
    """A ``DROP CONSTRAINT`` that names the key the server currently holds it under."""
    name = postgres.foreign_key_name(physical, fk)
    return Change(
        sql=postgres.drop_constraint(target, name),
        destructive=True,
        reason=f"{why}, so rows may come to point at values that no longer exist in the parent table",
        phase=CONTRACT,
        kind="drop_foreign_key",
        table=target.name,
    )


def _emit_fk_changes(dialect: str, target: Table, physical: Table, declared: dict[tuple, ForeignKey],
                     before_keys: Sequence[ForeignKey], added: Sequence[ForeignKey],
                     dropped: Sequence[ForeignKey], detached: _Detached,
                     post: list[Change], contract: list[Change]) -> None:
    """Add, drop and rename the keys of one existing table (PostgreSQL; SQLite rebuilds instead)."""
    if dialect == sqlite.DIALECT:
        return  # SQLite foreign keys live in the table body, so the rebuild covers them
    for fk in dropped:
        if detached.will_drop(target.name, fk):
            continue  # already detached ahead of the column rewrite it was standing on
        original = declared.get(fk.signature, fk)
        name = postgres.foreign_key_name(physical, original)
        contract.append(_drop_foreign_key_change(
            physical, target, original,
            f"foreign key {name!r} on {target.name} is removed",
        ))
    kept_by_signature = {fk.signature: fk for fk in target.foreign_keys}
    for old in before_keys:
        if detached.will_drop(target.name, old):
            continue  # detached and re-added under its new definition by the rewrite preflight
        new = kept_by_signature.get(old.signature)
        if new is None:
            continue  # the rule changed, so the drop and add above carry it
        old_name = postgres.foreign_key_name(physical, declared.get(old.signature, old))
        new_name = postgres.foreign_key_name(target, new)
        if old_name.lower() != new_name.lower():
            post.append(Change(
                sql=(f"ALTER TABLE {postgres.qualify(target)} RENAME CONSTRAINT "
                     f"{postgres.quote(old_name)} TO {postgres.quote(new_name)}"),
                destructive=False,
                reason=(
                    f"constraint {old_name!r} is renamed to {new_name!r} because the table or column it is named "
                    "after changed; the rule it enforces is unchanged"
                ),
                phase=POST,
                kind="rename_constraint",
                table=target.name,
            ))
    for fk in added:
        post.append(_add_foreign_key_change(target, fk, f"it was added to the existing table {target.name}"))


def _add_foreign_key_change(table: Table, fk: ForeignKey, why: str) -> Change:
    return Change(
        sql=postgres.add_foreign_key(table, fk),
        destructive=False,
        reason=f"foreign key {postgres.foreign_key_name(table, fk)!r} is added once the tables it links exist ({why})",
        phase=POST,
        kind="add_foreign_key",
        table=table.name,
    )


def _create_index_change(dialect: str, table: Table, index: Index, why: str) -> Change:
    sql = postgres.create_index(table, index) if dialect == postgres.DIALECT else sqlite.create_index(table, index)
    risk = (
        f"; creating it fails if {table.name} already holds duplicate values for ({', '.join(index.columns)})"
        if index.unique else ""
    )
    return Change(
        sql=sql,
        destructive=False,
        reason=f"{why}; an index only adds structure and leaves rows untouched{risk}",
        phase=POST,
        kind="create_index",
        table=table.name,
    )


def _emit_index_changes(dialect: str, target: Table, added: Sequence[Index], dropped: Sequence[Index],
                        changed: Sequence[tuple[Index, Index]], relabelled: Sequence[tuple[Index, Index]],
                        post: list[Change], contract: list[Change]) -> None:
    for old, new in relabelled:
        if dialect == postgres.DIALECT:
            post.append(Change(
                sql=postgres.rename_index(target, old.name, new.name),
                destructive=False,
                reason=f"index {old.name!r} is renamed to {new.name!r}; the definition and the rows are untouched",
                phase=POST,
                kind="rename_index",
                table=target.name,
            ))
            continue
        contract.append(_drop_index_change(dialect, target, old, f"index {old.name!r} becomes {new.name!r} and SQLite has no index rename", False))
        post.append(_create_index_change(dialect, target, new, f"index {new.name!r} replaces {old.name!r}"))

    for old, new in changed:
        contract.append(_drop_index_change(
            dialect, target, old,
            f"index {old.name!r} no longer matches the schema and is rebuilt as {new.name!r}"
            + ("; until the replacement exists nothing prevents duplicate values" if old.unique else ""),
            old.unique,
        ))
        post.append(_create_index_change(dialect, target, new, f"index {new.name!r} replaces {old.name!r}"))

    for index in added:
        post.append(_create_index_change(dialect, target, index, f"index {index.name!r} is new"))

    for index in dropped:
        contract.append(_drop_index_change(
            dialect, target, index,
            f"index {index.name!r} is dropped from {target.name}"
            + (f", removing the guarantee that ({', '.join(index.columns)}) stays unique"
               if index.unique else ", so only lookup speed changes and no row is touched"),
            index.unique,
        ))


def _drop_index_change(dialect: str, table: Table, index: Index, reason: str, unique: bool) -> Change:
    sql = postgres.drop_index(table, index) if dialect == postgres.DIALECT else sqlite.drop_index(index)
    return Change(sql=sql, destructive=unique, reason=reason, phase=CONTRACT, kind="drop_index", table=table.name)
