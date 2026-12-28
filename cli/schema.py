"""Canonical schema model shared by every CLI command.

The interchange shape is the one agreed with the sibling scopes:

    {
      "dialect": "sqlite" | "postgresql" | "d1",
      "tables": [
        {
          "name": "...",
          "columns": [{"name": "...", "type": "...", "nullable": bool,
                        "default": ...}],
          "primaryKey": [...],
          "indexes": [...],
          "foreignKeys": [...]
        }
      ]
    }

`normalize` widens the accepted spellings (Drizzle flavoured snapshots,
`notNull`, inline `primaryKey`, `references: {table, columns}`) into that
canonical form so the rest of the CLI can rely on it. Serialization to and from
`.json` snapshot files still belongs to `snapshots`; this module only validates
and reads plain JSON.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .errors import SchemaError

DIALECT_SQLITE = "sqlite"
DIALECT_POSTGRES = "postgresql"
DIALECT_D1 = "d1"
DIALECTS = (DIALECT_SQLITE, DIALECT_POSTGRES, DIALECT_D1)

_DIALECT_ALIASES = {
    "sqlite": DIALECT_SQLITE,
    "sqlite3": DIALECT_SQLITE,
    "bsqlite": DIALECT_SQLITE,
    "libsql": DIALECT_SQLITE,
    "postgres": DIALECT_POSTGRES,
    "postgresql": DIALECT_POSTGRES,
    "pgsql": DIALECT_POSTGRES,
    "pg": DIALECT_POSTGRES,
    "psycopg": DIALECT_POSTGRES,
    "psycopg3": DIALECT_POSTGRES,
    "d1": DIALECT_D1,
    "cloudflare-d1": DIALECT_D1,
}

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"


def normalize_dialect(value, source: str = "config") -> str:
    if value is None:
        raise SchemaError("%s: dialect is required" % source)
    if not isinstance(value, str):
        raise SchemaError("%s: dialect must be a string, got %s" % (source, type(value).__name__))
    key = value.strip().lower()
    if key not in _DIALECT_ALIASES:
        raise SchemaError(
            "%s: unsupported dialect %r" % (source, value),
            hint="Expected one of: %s (aliases: %s)"
            % (", ".join(DIALECTS), ", ".join(sorted(_DIALECT_ALIASES))),
        )
    return _DIALECT_ALIASES[key]


def is_d1(dialect: str) -> bool:
    return dialect == DIALECT_D1


class Issue(dict):
    """A validation finding: {"severity", "path", "message"}."""

    @property
    def severity(self) -> str:
        return self["severity"]

    @property
    def path(self) -> str:
        return self["path"]

    @property
    def message(self) -> str:
        return self["message"]

    def __str__(self) -> str:
        return "[%s] %s: %s" % (self["severity"], self["path"], self["message"])


def _issue(severity: str, path: str, message: str) -> Issue:
    return Issue(severity=severity, path=path, message=message)


def empty(dialect: str = DIALECT_SQLITE) -> dict:
    return {"dialect": normalize_dialect(dialect), "tables": []}


def _json_loads(text: str, source: str):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SchemaError("%s: invalid JSON (%s)" % (source, exc)) from exc


def load_file(path) -> dict:
    """Read one schema or snapshot JSON document from disk."""
    p = Path(path)
    if not p.exists():
        raise SchemaError("%s: file not found" % p)
    if not p.is_file():
        raise SchemaError("%s: not a file" % p)
    raw = _json_loads(p.read_text(encoding="utf-8"), str(p))
    return unwrap_snapshot(raw, str(p))


def load_snapshot(path) -> dict:
    """Compatibility alias for callers that know the document is a snapshot."""
    return load_file(path)


def unwrap_snapshot(raw, source: str = "snapshot") -> dict:
    """Strip Drizzle snapshot envelopes (`{"version", "data": {...}}`)."""
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict) and "tables" in raw["data"]:
        data = dict(raw["data"])
        envelope_dialect = raw.get("dialect")
        if not envelope_dialect and isinstance(raw.get("id"), dict):
            envelope_dialect = raw["id"].get("dialect")
        data["dialect"] = data.get("dialect") or envelope_dialect
        for key in ("version", "id", "prevId", "meta"):
            if key in raw and key not in data:
                data["_" + key] = raw[key]
        return data
    return raw


def expand_paths(root, entries) -> list:
    """Turn config `schema` entries into a sorted list of JSON files."""
    files = []
    for entry in entries or []:
        p = Path(entry)
        if not p.is_absolute():
            p = Path(root) / p
        if p.is_dir():
            found = sorted(p.glob("*.json")) + sorted(p.glob("*.schema.json"))
            found = sorted(set(found), key=lambda item: item.name)
            if not found:
                raise SchemaError("%s: no JSON schema files found" % p)
            files.extend(found)
        elif p.exists():
            files.append(p)
        else:
            raise SchemaError("%s: schema path not found" % p)
    unique = []
    seen = set()
    for f in files:
        key = str(f.resolve()) if f.exists() else str(f)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def load_paths(root, entries, dialect: str = "") -> dict:
    """Load and merge every configured schema path into one canonical schema."""
    files = expand_paths(root, entries)
    if not files:
        raise SchemaError(
            "no schema files configured",
            hint="Add a `schema` entry to bloodflow.json or run `bloodflow init`.",
        )
    parts = [(f, load_file(f)) for f in files]
    return merge_parts(parts, dialect=dialect or None, source=str(root))


def merge_parts(parts, dialect: str = None, source: str = "<merge>") -> dict:
    """Merge `(path, raw)` pairs into a single canonical schema."""
    resolved_dialect = dialect
    tables = []
    seen = {}
    for path, raw in parts:
        issues = iter_issues(raw, str(path))
        raise_for_issues(issues, str(path))
        part = normalize(raw, str(path))
        if resolved_dialect and part["dialect"] and part["dialect"] != resolved_dialect:
            raise SchemaError(
                "%s: dialect %r does not match %r" % (path, part["dialect"], resolved_dialect),
                hint="All schema files in one project must use the same dialect.",
            )
        resolved_dialect = resolved_dialect or part["dialect"]
        for table in part["tables"]:
            key = table["name"]
            if key in seen:
                raise SchemaError(
                    "%s: table %r already declared in %s" % (path, key, seen[key]),
                    hint="Rename the table or remove one declaration.",
                )
            seen[key] = str(path)
            tables.append(table)
    return {"dialect": resolved_dialect or dialect or DIALECT_SQLITE, "tables": tables}


def iter_issues(raw, source: str = "<schema>") -> list:
    """Collect validation findings without raising."""
    issues = []
    if not isinstance(raw, dict):
        return [_issue(SEVERITY_ERROR, source, "schema document must be a JSON object, got %s" % type(raw).__name__)]
    dialect = raw.get("dialect")
    if dialect is None:
        issues.append(_issue(SEVERITY_WARNING, source, "dialect is missing; it will be inherited from the project config"))
    else:
        try:
            normalize_dialect(dialect, source)
        except SchemaError as exc:
            issues.append(_issue(SEVERITY_ERROR, source, exc.message))
    if "tables" not in raw:
        issues.append(_issue(SEVERITY_ERROR, source, "missing required key \"tables\""))
        return issues
    tables = raw["tables"]
    if not isinstance(tables, list):
        issues.append(_issue(SEVERITY_ERROR, source + ".tables", "must be a list, got %s" % type(tables).__name__))
        return issues
    if not tables:
        issues.append(_issue(SEVERITY_WARNING, source + ".tables", "schema declares no tables"))
    names = set()
    for index, table in enumerate(tables):
        path = "%s.tables[%d]" % (source, index)
        if not isinstance(table, dict):
            issues.append(_issue(SEVERITY_ERROR, path, "must be an object, got %s" % type(table).__name__))
            continue
        name = table.get("name")
        if not isinstance(name, str) or not name.strip():
            issues.append(_issue(SEVERITY_ERROR, path + ".name", "table name must be a non-empty string"))
            continue
        path = "%s.tables[%s]" % (source, name)
        if name in names:
            issues.append(_issue(SEVERITY_ERROR, path, "duplicate table name %r" % name))
        names.add(name)
        unknown = sorted(set(table) - {"name", "columns", "primaryKey", "indexes", "foreignKeys", "schema", "view", "materialized"})
        for key in unknown:
            issues.append(_issue(SEVERITY_WARNING, "%s.%s" % (path, key), "unsupported table key (ignored)"))
        columns = table.get("columns", [])
        if not isinstance(columns, list):
            issues.append(_issue(SEVERITY_ERROR, path + ".columns", "must be a list"))
            continue
        if not columns:
            issues.append(_issue(SEVERITY_WARNING, path + ".columns", "table has no columns"))
        col_names = set()
        pk_refs = set()
        for cindex, column in enumerate(columns):
            cpath = "%s.columns[%d]" % (path, cindex)
            if not isinstance(column, dict):
                issues.append(_issue(SEVERITY_ERROR, cpath, "column must be an object with \"name\" and \"type\""))
                continue
            cname = column.get("name")
            if not isinstance(cname, str) or not cname.strip():
                issues.append(_issue(SEVERITY_ERROR, cpath + ".name", "column name must be a non-empty string"))
                continue
            cpath = "%s.columns[%s]" % (path, cname)
            if cname in col_names:
                issues.append(_issue(SEVERITY_ERROR, cpath, "duplicate column name %r" % cname))
            col_names.add(cname)
            if not (column.get("type") or column.get("dataType") or column.get("data_type")):
                issues.append(_issue(SEVERITY_ERROR, cpath + ".type", "column type is required"))
            if column.get("primaryKey") is True:
                pk_refs.add(cname)
        pk = table.get("primaryKey")
        for ref in _pk_columns(pk) | pk_refs:
            if ref not in col_names:
                issues.append(_issue(SEVERITY_ERROR, path + ".primaryKey", "unknown column %r" % ref))
        for fkey in table.get("foreignKeys") or []:
            if not isinstance(fkey, dict):
                issues.append(_issue(SEVERITY_ERROR, path + ".foreignKeys", "foreign key must be an object"))
                continue
            for ref in _fk_columns(fkey)[0]:
                if ref not in col_names:
                    issues.append(_issue(SEVERITY_ERROR, "%s.foreignKeys[%s]" % (path, fkey.get("name", "?")), "unknown column %r" % ref))
    return issues


def raise_for_issues(issues, source: str) -> None:
    errors = [issue for issue in issues if issue.severity == SEVERITY_ERROR]
    if errors:
        detail = "\n".join("  " + str(issue) for issue in errors[:10])
        more = "" if len(errors) <= 10 else "\n  ... %d more" % (len(errors) - 10)
        raise SchemaError("%s: %d schema error(s)\n%s%s" % (source, len(errors), detail, more))


def validate(raw, source: str = "<schema>", strict: bool = False) -> dict:
    """Normalize `raw`, raising on errors (and on warnings when strict)."""
    issues = iter_issues(raw, source)
    raise_for_issues(issues, source)
    if strict:
        warnings = [issue for issue in issues if issue.severity == SEVERITY_WARNING]
        if warnings:
            detail = "\n".join("  " + str(issue) for issue in warnings[:10])
            raise SchemaError("%s: %d schema warning(s) with --strict\n%s" % (source, len(warnings), detail))
    return normalize(raw, source)


def _as_bool(value, default=None):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "1"):
            return True
        if low in ("false", "no", "0"):
            return False
    return default


def _pk_columns(pk) -> set:
    if pk is None:
        return set()
    if isinstance(pk, str):
        return {pk}
    if isinstance(pk, (list, tuple)):
        return {c for c in pk if isinstance(c, str)}
    if isinstance(pk, dict):
        for key in ("columns", "fields", "value"):
            if key in pk:
                return _pk_columns(pk[key])
    return set()


def _normalize_pk(pk, inline_columns) -> dict:
    columns = _pk_columns(pk)
    name = ""
    if isinstance(pk, dict):
        name = pk.get("name") or ""
    for col in inline_columns:
        columns.add(col)
    ordered = list(inline_columns) + sorted(columns - set(inline_columns))
    return {"name": name, "columns": ordered}


def _fk_columns(fkey) -> tuple:
    columns = fkey.get("columns") or fkey.get("column") or []
    if isinstance(columns, str):
        columns = [columns]
    ref = fkey.get("references")
    ref_table = fkey.get("table") or fkey.get("referencedTable") or fkey.get("foreignTable") or ""
    ref_columns = fkey.get("foreignColumns") or fkey.get("referencedColumns") or fkey.get("on") or []
    if isinstance(ref, dict):
        ref_table = ref_table or ref.get("table", "")
        ref_columns = ref_columns or ref.get("columns", [])
    elif isinstance(ref, str):
        ref_table = ref_table or ref
    if isinstance(ref_columns, str):
        ref_columns = [ref_columns]
    return tuple(columns), tuple(ref_columns), ref_table


def normalize(raw, source: str = "<schema>") -> dict:
    """Return the canonical form of `raw`; raises only on hard errors."""
    if not isinstance(raw, dict):
        raise SchemaError("%s: schema document must be an object" % source)
    dialect = raw.get("dialect") or DIALECT_SQLITE
    dialect = normalize_dialect(dialect, source)
    tables_in = raw.get("tables")
    if tables_in is None:
        raise SchemaError("%s: missing required key \"tables\"" % source)
    if not isinstance(tables_in, list):
        raise SchemaError("%s: \"tables\" must be a list" % source)
    tables = []
    for index, table in enumerate(tables_in):
        tpath = "%s.tables[%d]" % (source, index)
        if not isinstance(table, dict):
            raise SchemaError("%s: table must be an object" % tpath)
        name = table.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SchemaError("%s: table name must be a non-empty string" % tpath)
        path = "%s.tables[%s]" % (source, name)
        columns = []
        inline_pk = []
        for cindex, column in enumerate(table.get("columns") or []):
            if not isinstance(column, dict):
                raise SchemaError("%s.columns[%d]: column must be an object" % (path, cindex))
            cname = column.get("name")
            if not isinstance(cname, str) or not cname.strip():
                raise SchemaError("%s.columns[%d]: column name must be a non-empty string" % (path, cindex))
            ctype = column.get("type") or column.get("dataType") or column.get("data_type")
            if not isinstance(ctype, str) or not ctype.strip():
                raise SchemaError("%s.columns[%s]: column type must be a non-empty string" % (path, cname))
            nullable = column.get("nullable")
            if nullable is None:
                not_null = column.get("notNull", column.get("not_null"))
                nullable = (not True) if _as_bool(not_null, False) else True
            else:
                coerced = _as_bool(nullable, None)
                nullable = bool(nullable) if coerced is None else coerced
            nullable = bool(nullable)
            out = {
                "name": cname,
                "type": ctype.strip(),
                "nullable": nullable and column.get("primaryKey") is not True,
                "default": column.get("default", None),
            }
            for key in ("autoIncrement", "auto", "generated", "comment", "collate", "identity"):
                if column.get(key) not in (None, False):
                    out[key] = column[key]
            if column.get("primaryKey") is True:
                inline_pk.append(cname)
            columns.append(out)
        pk = _normalize_pk(table.get("primaryKey"), inline_pk)
        indexes = []
        raw_indexes = table.get("indexes") or []
        if isinstance(raw_indexes, dict):
            normalized = []
            for key, value in raw_indexes.items():
                if isinstance(value, dict):
                    entry = dict(value)
                    entry["name"] = key
                else:
                    entry = {"name": key, "columns": value}
                normalized.append(entry)
            raw_indexes = normalized
        if not isinstance(raw_indexes, list):
            raise SchemaError("%s.indexes: must be a list or object" % path)
        for iindex, index_def in enumerate(raw_indexes):
            if isinstance(index_def, dict) and index_def.get("primary"):
                continue
            ipath = "%s.indexes[%d]" % (path, iindex)
            if isinstance(index_def, str):
                raise SchemaError("%s: index must be an object with \"name\" and \"columns\"" % ipath)
            if not isinstance(index_def, dict):
                raise SchemaError("%s: index must be an object" % ipath)
            icols = index_def.get("columns") or index_def.get("on") or []
            if isinstance(icols, str):
                icols = [icols]
            icols = [c if isinstance(c, str) else ((c.get("name") or c.get("column") or c.get("expression")) if isinstance(c, dict) else "") for c in icols]
            icols = [c for c in icols if c]
            if not icols:
                raise SchemaError("%s.columns: index needs at least one column" % ipath)
            iname = index_def.get("name") or "idx_%s_%s" % (name, "_".join(icols))
            out = {"name": iname, "columns": icols, "unique": bool(index_def.get("unique", False))}
            for key in ("using", "where"):
                if index_def.get(key):
                    out[key] = index_def[key]
            indexes.append(out)
        foreign_keys = []
        raw_fkeys = table.get("foreignKeys") or []
        if not isinstance(raw_fkeys, list):
            raise SchemaError("%s.foreignKeys: must be a list" % path)
        for findex, fkey in enumerate(raw_fkeys):
            fpath = "%s.foreignKeys[%d]" % (path, findex)
            if not isinstance(fkey, dict):
                raise SchemaError("%s: foreign key must be an object" % fpath)
            cols, ref_cols, ref_table = _fk_columns(fkey)
            if not cols:
                raise SchemaError("%s.columns: foreign key needs local columns" % fpath)
            if not ref_table:
                raise SchemaError("%s: foreign key needs a referenced table" % fpath)
            if not ref_cols:
                raise SchemaError("%s: foreign key needs referenced columns" % fpath)
            out = {
                "name": fkey.get("name") or "fk_%s_%s" % (name, "_".join(cols)),
                "columns": list(cols),
                "table": ref_table,
                "foreignColumns": list(ref_cols),
            }
            for key in ("onDelete", "onUpdate"):
                if fkey.get(key):
                    out[key] = str(fkey[key]).upper().replace("_", " ")
            foreign_keys.append(out)
        table_out = {
            "name": name,
            "columns": columns,
            "primaryKey": pk,
            "indexes": indexes,
            "foreignKeys": foreign_keys,
        }
        if table.get("schema"):
            table_out["schema"] = table["schema"]
        tables.append(table_out)
    return {"dialect": dialect, "tables": tables}


def table_map(schema: dict) -> dict:
    return {table["name"]: table for table in schema.get("tables", [])}


def column_map(schema: dict, table: str) -> dict:
    entry = table_map(schema).get(table) or {}
    return {column["name"]: column for column in entry.get("columns", [])}


def canonical_json(schema: dict) -> str:
    return json.dumps(_sortable(schema), sort_keys=True, separators=(",", ":"))


def fingerprint(schema: dict) -> str:
    return hashlib.sha256(canonical_json(schema).encode("utf-8")).hexdigest()


def _sortable(schema: dict):
    tables = []
    for table in sorted(schema.get("tables", []), key=lambda t: t.get("name", "")):
        columns = []
        for column in sorted(table.get("columns", []), key=lambda c: c.get("name", "")):
            columns.append({k: v for k, v in sorted(column.items(), key=lambda kv: kv[0])})
        indexes = sorted(
            ({k: v for k, v in sorted(item.items(), key=lambda kv: kv[0])} for item in table.get("indexes", [])),
            key=json.dumps,
        )
        fkeys = sorted(
            ({k: v for k, v in sorted(item.items(), key=lambda kv: kv[0])} for item in table.get("foreignKeys", [])),
            key=json.dumps,
        )
        tables.append(
            {
                "name": table.get("name"),
                "columns": columns,
                "primaryKey": table.get("primaryKey"),
                "indexes": indexes,
                "foreignKeys": fkeys,
            }
        )
    return {"dialect": schema.get("dialect"), "tables": tables}


def summarize(schema: dict) -> dict:
    tables = schema.get("tables", [])
    columns = sum(len(t.get("columns", [])) for t in tables)
    indexes = sum(len(t.get("indexes", [])) for t in tables)
    fkeys = sum(len(t.get("foreignKeys", [])) for t in tables)
    pks = sum(1 for t in tables if _pk_columns(t.get("primaryKey")))
    return {
        "dialect": schema.get("dialect"),
        "tables": len(tables),
        "columns": columns,
        "indexes": indexes,
        "foreignKeys": fkeys,
        "primaryKeys": pks,
        "fingerprint": fingerprint(schema) if tables else fingerprint(empty(schema.get("dialect") or DIALECT_SQLITE)),
    }


def default_key(value) -> str:
    """Comparable form of a column default.

    A schema file writes `"default": 0`, the SQLite catalog reports `"0"` and a quoted
    literal comes back as `"'0'"`. Those are the same constant, so `compare()` must not
    report a rebuild for them.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1].replace("''", "'")
    lowered = text.lower()
    return DEFAULT_KEYWORDS.get(lowered, text)


DEFAULT_KEYWORDS = {
    "null": "", "current_timestamp": "current_timestamp", "current_date": "current_date",
    "current_time": "current_time", "now()": "current_timestamp", "true": "1", "false": "0",
}


def fk_key(fk: dict) -> tuple:
    """Identity of a foreign key: engines that cannot name a constraint still have the relation."""
    return (str(fk.get("table", "")), tuple(fk.get("columns", []) or []), tuple(fk.get("foreignColumns", []) or []))


def _fk_on_delete(fk: dict) -> str:
    return str(fk.get("onDelete") or "").upper()


def fk_label(fk: dict) -> str:
    return str(fk.get("name") or "%s -> %s(%s)" % (",".join(str(c) for c in fk.get("columns", [])),
                                                  fk.get("table", "?"), ",".join(str(c) for c in fk.get("foreignColumns", []))))


def _fk_map(tables) -> dict:
    return {fk_key(fk): fk for fk in tables}


def compare(before: dict, after: dict) -> dict:
    """Structural summary used for human reporting.

    Rename disambiguation and dependency ordering stay in scope 13; this only
    answers "which names appeared, vanished or changed".
    """
    before_tables = table_map(before)
    after_tables = table_map(after)
    added = sorted(set(after_tables) - set(before_tables))
    removed = sorted(set(before_tables) - set(after_tables))
    changed = []
    for name in sorted(set(before_tables) & set(after_tables)):
        left, right = before_tables[name], after_tables[name]
        entry = {"table": name, "columns": {"added": [], "removed": [], "changed": []},
                 "primaryKey": None, "indexes": {"added": [], "removed": []},
                 "foreignKeys": {"added": [], "removed": []}}
        lc, rc = column_map(before, name), column_map(after, name)
        entry["columns"]["added"] = sorted(set(rc) - set(lc))
        entry["columns"]["removed"] = sorted(set(lc) - set(rc))
        for col in sorted(set(lc) & set(rc)):
            a, b = lc[col], rc[col]
            if (str(a.get("type", "")).lower(), bool(a.get("nullable", True)), default_key(a.get("default"))) != (
                    str(b.get("type", "")).lower(), bool(b.get("nullable", True)), default_key(b.get("default"))):
                entry["columns"]["changed"].append(
                    {
                        "name": col,
                        "before": {"type": a.get("type"), "nullable": a.get("nullable"), "default": a.get("default")},
                        "after": {"type": b.get("type"), "nullable": b.get("nullable"), "default": b.get("default")},
                    }
                )
        lpk, rpk = (left.get("primaryKey") or {}).get("columns", []), (right.get("primaryKey") or {}).get("columns", [])
        if lpk != rpk:
            entry["primaryKey"] = {"before": lpk, "after": rpk}
        lidx = {i["name"]: i for i in left.get("indexes", [])}
        ridx = {i["name"]: i for i in right.get("indexes", [])}
        entry["indexes"]["added"] = sorted(set(ridx) - set(lidx))
        entry["indexes"]["removed"] = sorted(set(lidx) - set(ridx))
        for iname in sorted(set(lidx) & set(ridx)):
            if lidx[iname] != ridx[iname]:
                entry["indexes"].setdefault("changed", []).append({"name": iname, "before": lidx[iname], "after": ridx[iname]})
        lfk, rfk = _fk_map(left.get("foreignKeys", [])), _fk_map(right.get("foreignKeys", []))
        entry["foreignKeys"]["added"] = sorted(fk_label(rfk[key]) for key in set(rfk) - set(lfk))
        entry["foreignKeys"]["removed"] = sorted(fk_label(lfk[key]) for key in set(lfk) - set(rfk))
        for key in sorted(set(lfk) & set(rfk), key=str):
            if _fk_on_delete(lfk[key]) != _fk_on_delete(rfk[key]):
                entry["foreignKeys"].setdefault("changed", []).append(
                    {"name": fk_label(lfk[key]), "before": lfk[key], "after": rfk[key]})
        if any([entry["columns"]["added"], entry["columns"]["removed"], entry["columns"]["changed"],
                entry["primaryKey"], entry["indexes"]["added"], entry["indexes"]["removed"],
                entry["indexes"].get("changed"), entry["foreignKeys"]["added"], entry["foreignKeys"]["removed"],
                entry["foreignKeys"].get("changed")]):
            changed.append(entry)
    return {
        "dialect": {"before": before.get("dialect"), "after": after.get("dialect"),
                    "changed": before.get("dialect") != after.get("dialect")},
        "tables": {"added": added, "removed": removed, "changed": changed},
    }


def has_changes(summary: dict) -> bool:
    tables = summary["tables"]
    return bool(tables["added"] or tables["removed"] or tables["changed"] or summary["dialect"]["changed"])


def describe_compare(summary: dict) -> list:
    """Render a compare() result as short human-readable lines."""
    lines = []
    if summary["dialect"]["changed"]:
        lines.append("dialect: %s -> %s" % (summary["dialect"]["before"], summary["dialect"]["after"]))
    tables = summary["tables"]
    for name in tables["added"]:
        lines.append("+ table %s" % name)
    for name in tables["removed"]:
        lines.append("- table %s" % name)
    for entry in tables["changed"]:
        parts = []
        for col in entry["columns"]["added"]:
            parts.append("+%s" % col)
        for col in entry["columns"]["removed"]:
            parts.append("-%s" % col)
        for col in entry["columns"]["changed"]:
            parts.append("~%s" % col["name"])
        if entry["primaryKey"]:
            parts.append("~primaryKey")
        for idx in entry["indexes"]["added"]:
            parts.append("+index %s" % idx)
        for idx in entry["indexes"]["removed"]:
            parts.append("-index %s" % idx)
        for fkey in entry["foreignKeys"]["added"]:
            parts.append("+fk %s" % fkey)
        for fkey in entry["foreignKeys"]["removed"]:
            parts.append("-fk %s" % fkey)
        lines.append("%s: %s" % (entry["table"], ", ".join(parts) if parts else "unchanged"))
    return lines
