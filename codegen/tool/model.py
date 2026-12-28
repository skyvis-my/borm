"""Input loading and static query compilation.

Reads the JSON description of a schema and its queries, resolves names and types, and produces the
`CompiledQuery` records the emitter turns into Blood. Everything the tool can determine without a
database is decided here, once: projection names and types, nullability, parameter slots, and the
baked placeholder text for each dialect. A diagnostic raised here is the last chance to catch a
mismatch, because the emitted code has no runtime checks left in it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import sqlscan as S
import sqltypes as T
from diagnostics import DiagnosticList, Source, nearest

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Blood words that cannot be a generated identifier, plus prelude and built-in type names that would
# shadow something a caller expects to resolve.
RESERVED = {
    "and", "as", "assert", "catch", "const", "continue", "derive", "else", "ensures", "enum",
    "fail", "fails", "false", "fine", "for", "from", "fn", "if", "impl", "in", "is", "keep",
    "layer", "let", "linear", "loop", "match", "move", "mut", "namespace", "needs", "ok", "priv",
    "provide", "pub", "requires", "return", "self", "service", "struct", "test", "to", "trait",
    "true", "try", "type", "use", "view", "where", "while",
    "str", "bool", "u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f32", "f64",
    "vec", "option", "result", "map", "set", "order", "ordering", "box", "shared", "channel",
    "some", "none", "value", "row", "params",
}

# Words that end a FROM clause. Anything else after FROM is treated as part of a table reference.
_FROM_STOP = {"where", "group", "order", "having", "limit", "offset", "union", "intersect",
              "except", "window", "for", "returning"}
# A join condition runs until the next JOIN or one of the clause heads above.
_CONDITION = {"on", "using"}
_JOIN_HEAD = {"join", "inner", "left", "right", "full", "cross", "outer", "natural"}
# Nothing in this set can be a table alias. `ON` matters most: without it, `FROM a JOIN b ON ...`
# names the second table `on` and then reads the whole join condition as more table references.
_CLAUSE = _FROM_STOP | _CONDITION | _JOIN_HEAD | {"select", "from", "as"}


@dataclass(frozen=True)
class Column:
    name: str
    logical: T.LogicalType
    nullable: bool
    default: str | None
    offset: int | None = None


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]

    def column(self, name: str) -> Column | None:
        for c in self.columns:
            if c.name == name:
                return c
        return None


@dataclass(frozen=True)
class Param:
    name: str
    slot: int
    logical: T.LogicalType
    nullable: bool
    offset: int | None = None


@dataclass(frozen=True)
class Projection:
    label: str
    slot: int
    logical: T.LogicalType
    nullable: bool
    origin: tuple[str, str] | None = None  # (table, column) when resolved from the schema
    kind: str = "expression"               # column | star | expression


@dataclass(frozen=True)
class Resolved:
    """A projection the compiler traced back to a declared column."""

    name: str
    logical: T.LogicalType
    nullable: bool
    origin_column: tuple[str, str] = ()


@dataclass(frozen=True)
class TableRef:
    alias: str
    table: str | None           # None when the reference is not one of the declared tables
    offset: int | None = None


@dataclass
class CompiledQuery:
    name: str
    sql: str
    params: tuple[Param, ...]
    projections: tuple[Projection, ...]
    pg_sql: str
    sqlite_sql: str
    tables: tuple[TableRef, ...] = ()
    null_aliases: frozenset[str] = frozenset()
    ctes: frozenset[str] = frozenset()
    offset: int | None = None


def read_json(path: str, diags: DiagnosticList) -> tuple[object, Source | None]:
    """One input file, parsed. `src is None` means it could not be read; `root is None` means it was
    read but is not JSON. Either way the reason is already on `diags`, never a traceback."""
    try:
        with open(path, "rb") as handle:
            text = handle.read().decode("utf-8")
    except FileNotFoundError:
        diags.error("missing_file", f"{path}: no such input file",
                    hint="paths resolve from the current working directory")
        return None, None
    except OSError as exc:
        diags.error("unreadable_file", f"{path}: {exc}")
        return None, None
    except UnicodeDecodeError as exc:
        diags.error("not_utf8", f"{path}: {exc}", hint="inputs must be UTF-8")
        return None, None
    src = Source(path, text)
    try:
        return json.loads(text), src
    except ValueError as exc:
        diags.error("bad_json", f"{path}: {exc}", source=src)
        return None, src


def _list_field(root: object, key: str, path: str, src: Source | None,
                diags: DiagnosticList) -> list | None:
    """The entry list of an input file, at the top level or under `key`."""
    if root is None:
        return None
    if isinstance(root, dict):
        root = root.get(key)
        if root is None:
            diags.error("bad_input_list", f"{path}: expected a top-level list or an object with "
                                          f"\"{key}\"", source=src,
                        hint=f"write a list of entry objects, or {{\"{key}\": [...]}}")
            return None
    if not isinstance(root, list):
        diags.error("bad_input_list", f"{path}: expected a list of entries, found "
                                      f"{type(root).__name__}", source=src,
                    hint="each entry is an object")
        return None
    return root


def load_tables(path: str, diags: DiagnosticList) -> tuple[list[Table], Source | None]:
    """Normalise `[{name, columns:[{name, type, nullable, default}]}]` into `Table` records."""
    root, src = read_json(path, diags)
    entries = _list_field(root, "tables", path, src, diags)
    if entries is None:
        return [], src
    out: list[Table] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            diags.error("bad_table_entry", f"table entry must be an object, found "
                                           f"{type(entry).__name__}", source=src)
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            diags.error("missing_table_name", "a table entry declares no name", source=src,
                        hint='each table needs {"name": "...", "columns": [...]}')
            continue
        if name in seen:
            diags.error("duplicate_table", f"table {name!r} is declared twice", source=src,
                        hint="rename one table or merge their columns")
            continue
        seen.add(name)
        out.append(_table(name, entry, src, diags))
    return out, src


def _table(name: str, entry: dict, src: Source, diags: DiagnosticList) -> Table:
    columns: list[Column] = []
    seen: set[str] = set()
    raw_cols = entry.get("columns") or []
    if not isinstance(raw_cols, list):
        diags.error("bad_column_list", f"table {name!r} has a non-list columns field", source=src)
        raw_cols = []
    for col in raw_cols:
        if isinstance(col, str):
            parts = col.split()
            # `"bio text null"` is the shorthand for the object form's `"nullable": true`. A trailing
            # word can never be part of a declared type, so reading it here costs nothing.
            optional = len(parts) > 1 and parts[-1] == "null"
            if optional:
                parts = parts[:-1]
            if len(parts) < 2:
                diags.error("bad_column", f"column {col!r} in table {name!r} needs a name and a "
                                          f"type", source=src)
                continue
            col = {"name": parts[0], "type": " ".join(parts[1:]), "nullable": optional}
        if not isinstance(col, dict):
            diags.error("bad_column", f"a column of table {name!r} is not an object", source=src)
            continue
        cname = col.get("name")
        if not isinstance(cname, str) or not cname.strip():
            diags.error("missing_column_name", f"a column of table {name!r} declares no name",
                        source=src)
            continue
        if cname in seen:
            diags.error("duplicate_column", f"column {cname!r} is declared twice in table {name!r}",
                        source=src, hint=f"declared columns: {', '.join(sorted(seen))}")
            continue
        seen.add(cname)
        logical = T.resolve(str(col.get("type", "")), diags, where=f"column {name}.{cname}",
                            source=src, on_unknown=diags_on_unknown(diags))
        default = col.get("default")
        nullable = _nullable(col)
        columns.append(Column(cname, logical, nullable,
                              None if default is None else str(default)))
    return Table(name, tuple(columns))


def _nullable(entry: dict) -> bool:
    """Whether an entry says a value may be absent; missing means it may not."""
    return bool(nullable_opt(entry))


def nullable_opt(entry: dict) -> bool | None:
    """`nullable` wins, then `not_null` inverted, else None for "the input never said".

    None matters for query projections: a caller may list a column just to pin its type and leave
    nullability to what the compiler derives from the schema and its joins.
    """
    if "nullable" in entry:
        return bool(entry["nullable"])
    for key in ("not_null", "notNull"):
        if key in entry:
            return not bool(entry[key])
    return None


_ON_UNKNOWN = "error"


def diags_on_unknown(diags: DiagnosticList) -> str:
    """How `resolve` should treat an unlisted type; set once by the CLI.

    Carried beside the diagnostic list rather than as a bare argument so every call site in this
    module agrees, and a forgotten flag cannot silently change the emitted types.
    """
    return _ON_UNKNOWN


def set_on_unknown(value: str) -> None:
    global _ON_UNKNOWN
    _ON_UNKNOWN = value


def load_queries(path: str, diags: DiagnosticList) -> tuple[list[dict], Source | None]:
    """Normalise `[{name, sql, params, columns}]`; entries stay raw until they are compiled."""
    root, src = read_json(path, diags)
    entries = _list_field(root, "queries", path, src, diags)
    out: list[dict] = []
    seen: set[str] = set()
    if entries is None:
        return out, src
    for entry in entries:
        if not isinstance(entry, dict):
            diags.error("bad_query_entry", "a query entry is not an object", source=src)
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            diags.error("missing_query_name", "a query entry declares no name", source=src,
                        hint='each query needs {"name": "...", "sql": "...", ...}')
            continue
        if name in seen:
            diags.error("duplicate_query", f"query {name!r} is declared twice", source=src,
                        hint="merge the definitions or rename one")
            continue
        seen.add(name)
        sql = entry.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            diags.error("missing_sql", f"query {name!r} declares no SQL", source=src)
            continue
        out.append({"name": name, "sql": sql, "params": entry.get("params") or [],
                    "columns": entry.get("columns"), "entry": entry})
    return out, src


def compile_query(item: dict, tables: list[Table], src: Source, diags: DiagnosticList) -> (
        CompiledQuery | None):
    """Resolve one query against the schema: parameters, projections, nullability, baked SQL."""
    name = item["name"]
    sql = item["sql"]
    # Offsets below are inside the SQL text, so diagnostics get a SQL-sized source rather than
    # pointing into a byte of the enclosing JSON.
    sql_src = Source(src.path, sql, label=f"query {name!r}")
    regions = S.find_regions(sql)
    markers = S.find_markers(sql, regions)
    styles = {m.style for m in markers}
    if len(styles) > 1:
        diags.error("mixed_placeholder_style",
                    f"query {name!r} mixes $n and ?n parameter markers", source=src,
                    offset=markers[0].start,
                    hint="pick one style; the tool bakes both $n for PostgreSQL and ?n for SQLite")
        return None

    params = _params(name, item["params"], src, diags)
    slots = S.number_slots(markers)
    if not _check_slots(name, markers, slots, params, src, diags):
        return None

    tokens = S.tokenize(sql, regions)
    refs, nulls, ctes = _from_scope(name, tokens, tables, sql_src, diags)
    projections = _projections(name, tokens, tables, refs, nulls, ctes, item["columns"], sql_src,
                               diags)
    if projections is None:
        return None

    return CompiledQuery(
        name=name,
        sql=sql,
        params=params,
        projections=projections,
        pg_sql=S.rewrite_markers(sql, markers, slots, "pg"),
        sqlite_sql=S.rewrite_markers(sql, markers, slots, "sqlite"),
        tables=refs,
        null_aliases=frozenset(nulls),
        ctes=frozenset(ctes),
    )


def _params(query: str, raw: object, src: Source, diags: DiagnosticList) -> tuple[Param, ...]:
    if not isinstance(raw, list):
        diags.error("bad_param_list", f"query {query!r} has a non-list params field", source=src)
        return ()
    out: list[Param] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        if isinstance(entry, str):
            head, _, rest = entry.partition(":")
            entry = {"name": head.strip(), "type": rest.strip()}
        if not isinstance(entry, dict):
            diags.error("bad_param", f"parameter {i + 1} of query {query!r} is neither an object "
                                     f"nor a \"name:type\" string", source=src)
            continue
        pname = entry.get("name")
        if not isinstance(pname, str) or not pname.strip():
            diags.error("missing_param_name", f"parameter {i + 1} of query {query!r} has no name",
                        source=src, hint=f'slot {i + 1} could be {{"name": "id", "type": "int8"}}')
            continue
        if pname in seen:
            diags.error("duplicate_param", f"parameter {pname!r} is declared twice in query "
                                           f"{query!r}", source=src)
            continue
        seen.add(pname)
        logical = T.resolve(str(entry.get("type", "")), diags,
                            where=f"parameter {query}.{pname}", source=src,
                            on_unknown=diags_on_unknown(diags))
        out.append(Param(pname, i + 1, logical, _nullable(entry)))
    return tuple(out)


def _check_slots(query: str, markers: list[S.Marker], slots: list[int], params: tuple[Param, ...],
                 src: Source, diags: DiagnosticList) -> bool:
    used = list(dict.fromkeys(slots))
    ok = True
    for slot in used:
        if slot < 1:
            diags.error("zero_slot", f"query {query!r} uses parameter slot {slot}", source=src,
                        hint="parameter slots are numbered from 1")
            ok = False
        elif slot > len(params):
            diags.error("extra_placeholder",
                        f"query {query!r} references parameter slot {slot} but declares "
                        f"{len(params)}", source=src,
                        hint=_param_list(params))
            ok = False
    for param in params:
        if param.slot not in used:
            diags.error("unused_parameter",
                        f"query {query!r} declares parameter {param.name!r} at slot {param.slot} "
                        f"but its SQL never references it", source=src,
                        hint=_param_list(params))
            ok = False
    return ok


def _param_list(params: tuple[Param, ...]) -> str:
    if not params:
        return 'declare it: "params": [{"name": "...", "type": "..."}]'
    return "declared parameters: " + ", ".join(f"${p.slot} {p.name}" for p in params)


def _from_scope(query: str, tokens: list[S.CodeToken], tables: list[Table], src: Source,
                diags: DiagnosticList) -> tuple[tuple[TableRef, ...], set[str], set[str]]:
    """Table aliases in scope, aliases whose rows may be absent, and CTE names."""
    ctes: set[str] = set()
    if tokens and tokens[0].word == "with":
        ctes = _cte_names(tokens)

    refs: list[TableRef] = []
    nulls: set[str] = set()
    start = _from_index(tokens)
    if start is None:
        return tuple(refs), nulls, ctes

    names = {t.name for t in tables}
    i = start
    pending_join: str | None = None
    while i < len(tokens):
        tok = tokens[i]
        if tok.depth > 0:
            i += 1
            continue
        if tok.kind == "word" and tok.word in _FROM_STOP:
            break
        if tok.kind == "word" and tok.word in _CONDITION:
            i = _skip_condition(tokens, i)
            continue
        if tok.kind == "word" and tok.word in _JOIN_HEAD:
            if tok.word == "full" or tok.word == "natural":
                diags.error("unsupported_join",
                            f"query {query!r} uses a {tok.word.upper()} JOIN, which the compiler "
                            f"cannot assign nullability to", source=src, offset=tok.start,
                            hint="rewrite with LEFT JOIN, or declare each column's nullability "
                                 "under columns")
                return tuple(refs), nulls, ctes
            if tok.word in ("inner", "cross", "outer"):
                i += 1
                continue
            # LEFT/RIGHT already set the kind; the JOIN that follows must not reset it.
            if tok.word == "join":
                if pending_join is None:
                    pending_join = "inner"
            else:
                pending_join = "left" if tok.word == "left" else "right"
            i += 1
            continue
        if tok.kind == "punct" and tok.text == ",":
            pending_join = None
            i += 1
            continue
        if tok.kind in ("word", "quoted"):
            ref, i = _table_ref(tokens, i, names, ctes, query, src, diags)
        elif tok.kind == "punct" and tok.text == "(":
            ref, i = _derived_ref(query, tokens, i, src, diags)
        else:
            i += 1
            continue
        if ref is not None:
            if pending_join == "left":
                nulls.add(ref.alias)
            elif pending_join == "right":
                nulls.update(r.alias for r in refs)
            refs.append(ref)
        pending_join = None
        continue

    return tuple(refs), nulls, ctes


def _from_index(tokens: list[S.CodeToken]) -> int | None:
    """Index of the top-level FROM token, or None for a query that reads no table."""
    for i, tok in enumerate(tokens):
        if tok.depth == 0 and tok.kind == "word" and tok.word == "from":
            return i + 1
    return None


def _cte_names(tokens: list[S.CodeToken]) -> set[str]:
    """Names bound by a leading WITH, so their columns are not resolved against real tables."""
    out: set[str] = set()
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok.depth == 0 and tok.kind == "word" and tok.word == "select":
            break
        if tok.depth == 0 and tok.kind == "word":
            out.add(tok.text)
            # only the identifier immediately before AS names the CTE
            nxt = tokens[i + 1] if i + 1 < len(tokens) else None
            if nxt is not None and nxt.word != "as":
                out.discard(tok.text)
        i += 1
    return {n for n in out}


def _skip_condition(tokens: list[S.CodeToken], at: int) -> int:
    """Index of the first token after a join condition: ON/USING ends at the next JOIN or clause."""
    depth = tokens[at].depth
    i = at + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok.depth == depth and tok.kind == "word" and (
                tok.word in _JOIN_HEAD or tok.word in _FROM_STOP):
            return i
        if tok.depth == depth and tok.kind == "punct" and tok.text == ",":
            return i
        i += 1
    return i


def _skip_parens(tokens: list[S.CodeToken], at: int) -> int:
    """Index just past the group opening at `at`, or the end of the run if it never closes."""
    depth = tokens[at].depth + 1
    i = at + 1
    while i < len(tokens):
        if tokens[i].depth < depth:
            return i + 1 if tokens[i].text == ")" else i
        i += 1
    return i


def _table_ref(tokens: list[S.CodeToken], i: int, names: set[str], ctes: set[str], query: str,
               src: Source, diags: DiagnosticList) -> tuple[TableRef | None, int]:
    """Read `schema.table [[AS] alias]`, returning the reference and the next index."""
    parts = [tokens[i].text]
    j = i + 1
    while j + 1 < len(tokens) and tokens[j].kind == "punct" and tokens[j].text == ".":
        parts.append(tokens[j + 1].text)
        j += 2
    if j < len(tokens) and tokens[j].kind == "punct" and tokens[j].text == "(":
        j = _skip_parens(tokens, j)
        if j < len(tokens) and tokens[j].kind == "word" and tokens[j].word == "as":
            j += 1
        if j < len(tokens) and tokens[j].kind in ("word", "quoted"):
            return TableRef(_unquote_ref(tokens[j].text), None, tokens[i].start), j + 1
        diags.warning("anonymous_subquery",
                      f"query {query!r} reads an unaliased subquery", source=src,
                      offset=tokens[i].start,
                      hint="give it an alias; its columns cannot be resolved without one")
        return None, j

    alias = parts[-1]
    if j < len(tokens) and tokens[j].kind == "word" and tokens[j].word == "as":
        j += 1
    if j < len(tokens) and tokens[j].kind in ("word", "quoted") and tokens[j].word not in _CLAUSE:
        alias = _unquote_ref(tokens[j].text)
        j += 1

    bare = _unquote_ref(parts[-1])
    table = bare if bare in names else None
    if table is None and bare not in ctes:
        diags.warning("unresolved_table",
                      f"query {query!r} reads {bare!r}, which is not a declared table",
                      source=src, offset=tokens[i].start,
                      hint="declared tables: " + (", ".join(sorted(names)) or "(none)")
                      if names else "no tables were declared")
    return TableRef(alias, table, tokens[i].start), j


def _derived_ref(query: str, tokens: list[S.CodeToken], at: int, src: Source,
                 diags: DiagnosticList) -> tuple[TableRef | None, int]:
    """A parenthesised subquery in FROM: its alias enters scope, its columns do not.

    Nothing can be derived about a derived table without running it, so the alias is recorded with no
    table behind it and any column read through it is routed to the declared-columns path.
    """
    start = tokens[at].start
    i = _skip_parens(tokens, at)
    if i < len(tokens) and tokens[i].kind == "word" and tokens[i].word == "as":
        i += 1
    if i < len(tokens) and tokens[i].kind in ("word", "quoted") and tokens[i].word not in _CLAUSE:
        return TableRef(_unquote_ref(tokens[i].text), None, start), i + 1
    diags.warning("anonymous_subquery",
                  f"query {query!r} reads an unaliased subquery", source=src, offset=start,
                  hint="give it an alias; its columns cannot be resolved without one")
    return None, i


def _unquote_ref(text: str) -> str:
    return text[1:-1].replace('""', '"') if text.startswith('"') else text


def _projections(query: str, tokens: list[S.CodeToken], tables: list[Table],
                 refs: tuple[TableRef, ...], nulls: set[str], ctes: set[str], declared: object,
                 src: Source, diags: DiagnosticList) -> tuple[Projection, ...] | None:
    """Resolve the top-level select list into typed, nullability-correct projections."""
    items = _select_items(tokens)
    if items is None:
        diags.error("no_select_list", f"query {query!r} has no top-level SELECT list to compile",
                    source=src, hint="only SELECT queries are generated; mutations are scope 4")
        return None

    decls = _declared_columns(query, declared, src, diags)
    out: list[Projection] = []
    consumed: set[str] = set()

    for group in items:
        star = _star_target(group)
        if star is not False:
            expanded = _expand_star(query, star, refs, tables, nulls, src, diags)
            if expanded is None:
                return None
            out.extend(expanded)
            continue
        label, colref, body = _classify(query, group, src, diags)
        if label is None:
            return None
        slot = len(out)
        col: Column | None = None
        if colref is not None and not _unresolved_scope(colref[0], refs):
            col = _resolve_column(query, label, colref, refs, tables, nulls, src, diags,
                                  group[0].start)
            if col is None:
                return None
        if col is None:
            want = _take_declared(query, decls, consumed, label, group, src, diags)
            if want is None:
                return None
            out.append(Projection(label, slot, want["logical"], bool(want["nullable"]), None,
                                  "expression"))
            continue
        proj = Projection(label, slot, col.logical, col.nullable, col.origin_column, "column")
        if not _agree_with_declared(query, proj, decls, consumed, slot, src, diags):
            return None
        out.append(proj)

    leftovers = [d for key, d in decls.items() if key not in consumed]
    if decls and leftovers:
        diags.error("extra_declared_column",
                    f"query {query!r} declares {len(leftovers)} column(s) its SELECT list does not "
                    f"produce: {', '.join(d['name'] for d in leftovers)}",
                    source=src,
                    hint=f"the list projects {len(out)} column(s)")
        return None

    return tuple(out)


def _select_items(tokens: list[S.CodeToken]) -> list[list[S.CodeToken]] | None:
    """Groups of tokens between the top-level SELECT and its FROM."""
    head = None
    for tok in tokens:
        if tok.depth == 0 and tok.kind == "word" and tok.word == "select":
            head = tok.end
            break
    if head is None:
        return None
    groups: list[list[S.CodeToken]] = []
    cur: list[S.CodeToken] = []
    for tok in tokens:
        if tok.start < head:
            continue
        if tok.depth == 0 and tok.kind == "word" and tok.word in ("from", "into"):
            break
        if tok.depth == 0 and tok.kind == "punct" and tok.text == ",":
            groups.append(cur)
            cur = []
            continue
        cur.append(tok)
    if cur:
        groups.append(cur)
    return groups or None


def _star_target(group: list[S.CodeToken]) -> str | None | bool:
    """False when not a star, None for a bare `*`, otherwise the qualifier."""
    words = [t for t in group if t.kind in ("word", "quoted")]
    stars = [t for t in group if t.kind == "punct" and t.text == "*"]
    if not stars or len(stars) != 1 or len(group) > 3:
        return False
    if len(group) == 1:
        return None
    if len(group) == 3 and group[1].kind == "punct" and group[1].text == ".":
        return _unquote_ref(group[0].text)
    return False


def _expand_star(query: str, star: str | None, refs: tuple[TableRef, ...], tables: list[Table],
                 nulls: set[str], src: Source, diags: DiagnosticList) -> list[Projection] | None:
    wanted = [r for r in refs if star is None or r.alias == star]
    if star is not None and not wanted:
        diags.error("unknown_table_alias",
                    f"query {query!r} projects {star}.*, which is not in its FROM clause",
                    source=src, hint="aliases in scope: " + _alias_list(refs))
        return None
    usable = [r for r in wanted if r.table]
    if not usable:
        diags.error("star_without_table",
                    f"query {query!r} projects {('*' if star is None else star + '.*')}, which the "
                    f"compiler cannot expand without a declared table",
                    source=src,
                    hint="list the columns instead, so a schema change cannot silently add a field")
        return None
    out: list[Projection] = []
    for ref in usable:
        table = next(t for t in tables if t.name == ref.table)
        for col in table.columns:
            out.append(Projection(col.name, len(out), col.logical,
                                  col.nullable or ref.alias in nulls,
                                  (table.name, col.name), "star"))
    return out


def _classify(query: str, group: list[S.CodeToken], src: Source,
              diags: DiagnosticList) -> tuple[str | None, tuple[str, str] | None, str]:
    """`label` and `(alias, column)` for one select item, with None label meaning "refused"."""
    as_at = None
    for k, tok in enumerate(group):
        if tok.depth == group[0].depth and tok.kind == "word" and tok.word == "as":
            as_at = k
            break
    if as_at is not None:
        tail = group[as_at + 1:]
        if len(tail) != 1 or tail[0].kind not in ("word", "quoted"):
            diags.error("bad_alias", f"query {query!r} has an unusable alias after AS",
                        source=src, offset=group[0].start,
                        hint=S.untokenize(group, "") or "give the projection one identifier")
            return None, None, ""
        label = _unquote_ref(tail[0].text)
        body = group[:as_at]
        return label, S.column_path(body) if _is_plain_ref(body) else None, _text(body)

    if _is_plain_ref(group):
        path = S.column_path(group)
        if path is None:
            diags.error("bad_column_ref", f"query {query!r} projects "
                                          f"{_text(group)!r}, which is not a column reference",
                        source=src, offset=group[0].start)
            return None, None, ""
        return path[1], path, _text(group)

    if group and group[-1].kind in ("word", "quoted") and len(group) >= 2:
        body = group[:-1]
        if body and body[-1].kind in ("word", "quoted", "punct"):
            label = _unquote_ref(group[-1].text)
            return label, S.column_path(body) if _is_plain_ref(body) else None, _text(body)

    diags.error("unlabeled_projection",
                f"query {query!r} projects {(_text(group) or '?')[:60]!r} with no name to bind it "
                f"to", source=src, offset=group[0].start if group else None,
                hint="add an alias: coalesce(bio, '') AS bio")
    return None, None, ""


def _is_plain_ref(group: list[S.CodeToken]) -> bool:
    if not group:
        return False
    kinds = [t.kind for t in group]
    if any(k not in ("word", "quoted", "punct") for k in kinds):
        return False
    if group[0].kind not in ("word", "quoted"):
        return False
    # `SELECT 1` is a constant, not a column named 1; numbers are tokenized as words.
    if group[0].kind == "word" and group[0].text[:1].isdigit():
        return False
    for t in group:
        if t.kind == "punct" and t.text != ".":
            return False
    return all(not (a.kind == "punct" and b.kind == "punct")
               for a, b in zip(group, group[1:]))


def _text(group: list[S.CodeToken]) -> str:
    return " ".join(t.text for t in group)


def _unresolved_scope(alias: str | None, refs: tuple[TableRef, ...]) -> bool:
    """Whether `alias.col` reads through a CTE or subquery whose columns cannot be seen."""
    return alias is not None and any(r.alias == alias and not r.table for r in refs)


def _resolve_column(query: str, label: str, colref: tuple[str, str] | None,
                    refs: tuple[TableRef, ...], tables: list[Table], nulls: set[str],
                    src: Source, diags: DiagnosticList,
                    offset: int | None) -> Column | None:
    """The declared column a projection reads, or None when it is not a plain column."""
    assert colref is not None
    alias, colname = colref
    holders: list[TableRef] = []
    for ref in refs:
        if alias is not None and ref.alias != alias:
            continue
        if not ref.table:
            continue
        table = next((t for t in tables if t.name == ref.table), None)
        if table is not None and table.column(colname) is not None:
            holders.append(ref)
    if not holders:
        known = {c.name for r in refs if r.table for t in tables if t.name == r.table
                 for c in t.columns}
        diags.error("unknown_column",
                    f"query {query!r} projects column {colname!r}"
                    + (f" of {alias!r}" if alias else "")
                    + ", which its FROM clause does not declare",
                    source=src, offset=offset, hint=_column_hint(colname, known, alias, refs))
        return None
    if len(holders) > 1 and alias is None:
        diags.error("ambiguous_column",
                    f"query {query!r} projects {colname!r}, which "
                    + " and ".join(f"{r.alias!r}" for r in holders) + " both declare",
                    source=src, offset=offset, hint=f"qualify it: {holders[0].alias}.{colname}",
                    related=[f"{r.alias} -> {r.table}" for r in holders])
        return None
    ref = holders[0]
    table = next(t for t in tables if t.name == ref.table)
    col = table.column(colname)
    assert col is not None
    return Resolved(label, col.logical, col.nullable or ref.alias in nulls,
                    (table.name, colname))


def _column_hint(colname: str, known: set[str], alias: str | None,
                 refs: tuple[TableRef, ...]) -> str:
    close = nearest(colname, known)
    if close:
        prefix = f"{alias}." if alias else ""
        return "did you mean " + ", ".join(f"`{prefix}{c}`" for c in close) + "?"
    if alias is not None:
        return f"aliases in scope: {_alias_list(refs)}"
    return "no declared column matches that name"


def _alias_list(refs: tuple[TableRef, ...]) -> str:
    return ", ".join(f"{r.alias} -> {r.table or 'unresolved'}" for r in refs) or "(none)"


def _declared_columns(query: str, declared: object, src: Source,
                      diags: DiagnosticList) -> dict[str, dict]:
    """Entries the caller supplied under `columns`, keyed by name, for cross-checking."""
    if declared is None:
        return {}
    if not isinstance(declared, list):
        diags.error("bad_column_list", f"query {query!r} has a non-list columns field", source=src)
        return {}
    out: dict[str, dict] = {}
    for entry in declared:
        if isinstance(entry, str):
            head, _, rest = entry.partition(":")
            entry = {"name": head.strip(), "type": rest.strip() or "text"}
        if not isinstance(entry, dict):
            diags.error("bad_declared_column", f"a column of query {query!r} is neither an object "
                                               f'nor a "name:type" string', source=src)
            continue
        cname = entry.get("name")
        if not isinstance(cname, str) or not cname.strip():
            diags.error("missing_column_name", f"query {query!r} declares a column with no name",
                        source=src)
            continue
        if cname in out:
            diags.error("duplicate_column", f"column {cname!r} is declared twice in query {query!r}",
                        source=src)
            continue
        logical = T.resolve(str(entry.get("type", "")), diags,
                            where=f"projection {query}.{cname}", source=src,
                            on_unknown=diags_on_unknown(diags))
        out[cname] = {"name": cname, "logical": logical, "nullable": nullable_opt(entry)}
    return out


def _take_declared(query: str, decls: dict[str, dict], consumed: set[str], label: str,
                   group: list[S.CodeToken], src: Source, diags: DiagnosticList) -> dict | None:
    """Type for a projection the compiler cannot derive on its own."""
    found = decls.get(label)
    if found is None:
        diags.error("unresolved_projection",
                    f"query {query!r} projects {label!r} from an expression, so its type cannot be "
                    f"derived from the schema", source=src,
                    offset=group[0].start if group else None,
                    hint=f'add {{"name": "{label}", "type": "..."}} to the query\'s columns')
        return None
    consumed.add(label)
    nullable = found["nullable"]
    return {"logical": found["logical"], "nullable": bool(nullable)}


def _agree_with_declared(query: str, proj: Projection, decls: dict[str, dict],
                         consumed: set[str], slot: int, src: Source,
                         diags: DiagnosticList) -> bool:
    """Check a derived projection against the caller's declaration, when there is one."""
    found = decls.get(proj.label)
    if found is None:
        return True
    consumed.add(proj.label)
    ok = True
    declared_nullable = found["nullable"]
    if declared_nullable is not None and declared_nullable != proj.nullable:
        diags.error("projection_nullability_mismatch",
                    f"query {query!r} declares column {proj.label!r} as "
                    f"{'nullable' if declared_nullable else 'NOT NULL'} but the schema derives "
                    f"{'nullable' if proj.nullable else 'NOT NULL'}", source=src,
                    hint=_why_nullable(query, proj))
        ok = False
    if not T.accepts(proj.logical, found["logical"]):
        diags.error("projection_type_mismatch",
                    f"query {query!r} declares column {proj.label!r} as "
                    f"{found['logical'].variant} but the schema derives {proj.logical.variant}"
                    + (f" from {'.'.join(proj.origin)}" if proj.origin else ""),
                    source=src,
                    hint="the emitted field would decode real rows into the wrong type")
        ok = False
    return ok


def _why_nullable(query: str, proj: Projection) -> str:
    if proj.origin is None:
        return "check the declared columns of the source table"
    table, column = proj.origin
    return (f"{table}.{column} is nullable in the schema, or arrives through a JOIN that can miss "
            f"a row")
