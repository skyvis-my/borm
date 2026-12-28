#!/usr/bin/env python3
"""Build-time static query compiler for Bloodflow.

Reads JSON descriptions of tables and queries, compiles each query without touching a database, and
writes native Blood: model types, baked `$n`/`?n` SQL, a specialized binder, a specialized row
decoder, and offline metadata. Python is a build tool only; none of it is needed at run time.

    python3 codegen/tool/gen.py generate --group blog \\
        --tables fixtures/blog.tables.json --queries fixtures/blog.queries.json \\
        --out gen/blog

`--check` renders everything, writes nothing, and exits nonzero on drift, which is what a CI target
uses to catch committed output that no longer matches its inputs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import codes as C  # noqa: E402
import emit as E  # noqa: E402
import manifest as X  # noqa: E402
import model as M  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from diagnostics import DiagnosticList, Source, nearest  # noqa: E402

EXIT_OK, EXIT_DIAGNOSTICS, EXIT_DRIFT, EXIT_USAGE = 0, 1, 2, 3
DEFAULT_OUT = "gen"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EPILOG = (
    "examples:\n"
    "  gen.py generate --group blog --tables fixtures/blog.tables.json \\\n"
    "      --queries fixtures/blog.queries.json --out gen/blog\n"
    "  gen.py generate --config fixtures/codegen.json --check\n"
    "  gen.py explain unknown_column\n"
    "\n"
    "exit codes: 0 ok, 1 diagnostics, 2 --check found drift, 3 usage or an unknown code\n"
)


@dataclass
class Group:
    """One generated namespace: its inputs, its output directory, and its manifest."""

    name: str
    table_paths: list[str]
    query_paths: list[str]
    out: str


def main(argv: list[str]) -> int:
    """Entry point for both the CLI and the tests, which call it with argv instead of a subprocess."""
    diags = DiagnosticList()
    try:
        args = _parse(argv)
    except SystemExit as exc:  # argparse already explained itself
        # argparse exits 2 on a usage error, and 2 is ours for "--check found drift".
        return EXIT_OK if not exc.code else EXIT_USAGE
    M.set_on_unknown(args.on_unknown)
    if args.command == "explain":
        return _explain(args)
    groups = _groups(args, diags)
    reports: list[dict[str, object]] = []
    for group in groups:
        # A group that fails to compile is the one whose namespace is suspect. Stopping the whole run
        # instead would hide every later group's problems behind the first one's, and silence a
        # `--print` of a file only a later group renders.
        mine = DiagnosticList()
        found = _run_group(group, args, mine)
        diags.extend(mine)
        if found is not None:
            reports.append(found)
    return _report(diags, args, reports)


def _shared() -> argparse.ArgumentParser:
    """Flags that mean the same thing wherever they are typed.

    They sit on both the head parser and `generate` with `SUPPRESS` defaults, so `gen.py --json
    generate ...` and `gen.py generate --json ...` agree, and a flag nobody typed keeps the default
    filled in below rather than being overwritten by the subparser.
    """
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="diagnostics and summary as JSON")
    shared.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS,
                        help="print nothing when there is nothing to say")
    shared.add_argument("--on-unknown", choices=("error", "text"), default=argparse.SUPPRESS,
                        help="how to treat a SQL type the tool cannot map (default: refuse)")
    return shared


def _parse(argv: list[str]) -> argparse.Namespace:
    shared = _shared()
    head = argparse.ArgumentParser(prog="gen.py", description=_blurb(),
                                   formatter_class=argparse.RawDescriptionHelpFormatter,
                                   epilog=EPILOG, parents=[shared])
    sub = head.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="compile inputs and write Blood output",
                         parents=[shared])
    gen.add_argument("--group", metavar="NAME", help="namespace and directory name for the output")
    gen.add_argument("--tables", metavar="FILE", nargs="*", default=[],
                     help="JSON: [{name, columns:[{name, type, nullable, default}]}]")
    gen.add_argument("--queries", metavar="FILE", nargs="*", default=[],
                     help="JSON: [{name, sql, params, columns}]")
    gen.add_argument("--out", metavar="DIR", help=f"output directory (default: {DEFAULT_OUT}/<group>)")
    gen.add_argument("--config", metavar="FILE",
                     help='JSON: {"groups":[{"name", "tables", "queries", "out"}]} for many groups')
    gen.add_argument("--check", action="store_true", help="report drift without writing")
    gen.add_argument("--no-prune", action="store_true",
                     help="keep outputs this generator no longer produces")
    gen.add_argument("--print", dest="stdout", metavar="NAME",
                     help="write one rendered file to stdout and stop (models, metadata, or a query)")

    info = sub.add_parser("explain", help="what a diagnostic code means and how to clear it")
    info.add_argument("code", nargs="?", help="omit to list every code")
    args = head.parse_args(argv)
    args.json = getattr(args, "json", False)
    args.quiet = getattr(args, "quiet", False)
    args.on_unknown = getattr(args, "on_unknown", "error")
    return args


def _blurb() -> str:
    return __doc__.splitlines()[0]


def _groups(args: argparse.Namespace, diags: DiagnosticList) -> list[Group]:
    if args.config:
        return _from_config(args, diags)
    if not args.group:
        diags.error("missing_group", "generate needs --group NAME or --config FILE",
                    hint="a group names one Blood namespace, so two groups cannot share a tree")
        return []
    label = _ident(args.group, "group name", diags)
    if label is None:
        return []
    if not args.tables and not args.queries:
        diags.error("missing_inputs", f"group {label!r} names no --tables or --queries file")
        return []
    return [Group(label, args.tables, args.queries,
                    args.out or os.path.join(DEFAULT_OUT, label))]


def _from_config(args: argparse.Namespace, diags: DiagnosticList) -> list[Group]:
    src, raw = _read_json(args.config, diags)
    if raw is None:
        return []
    entries = raw.get("groups") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        diags.error("bad_config", f"{args.config}: expected a non-empty list under \"groups\"",
                    source=src,
                    hint='write {"groups":[{"name":"blog","tables":[...],"queries":[...]}]}')
        return []
    out: list[Group] = []
    seen: set[str] = set()
    for at, item in enumerate(entries):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            diags.error("bad_group_entry", f"{args.config}: groups[{at}] needs a string \"name\"",
                        source=src)
            continue
        label = _ident(item["name"], f"groups[{at}].name", diags, source=src)
        if label is None:
            continue
        if label in seen:
            diags.error("duplicate_group", f"group {label!r} appears twice in {args.config}",
                        source=src, hint="both entries would claim one manifest")
            continue
        seen.add(label)
        out.append(Group(label, _str_list(item, "tables"), _str_list(item, "queries"),
                           item.get("out") or os.path.join(DEFAULT_OUT, label)))
    return out


def _ident(value: str, what: str, diags: DiagnosticList,
           source: Source | None = None) -> str | None:
    """A group name becomes a namespace segment, so it has to be a legal Blood identifier already."""
    if _IDENT.match(value):
        return value
    diags.error("bad_group_name", f"{what} {value!r} is not a Blood identifier", source=source,
                hint="use letters, digits and underscores, starting with a letter or underscore")
    return None


def _str_list(item: dict, key: str) -> list[str]:
    value = item.get(key, [])
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _read_json(path: str, diags: DiagnosticList) -> tuple[Source | None, object]:
    """The same reader the table and query loaders use, so a bad file says the same thing anywhere."""
    root, src = M.read_json(path, diags)
    return src, root


def _run_group(group: Group, args: argparse.Namespace,
               diags: DiagnosticList) -> dict[str, object] | None:
    tables, inputs = _load_tables(group, diags)
    queries = _load_queries(group, tables, diags, inputs)
    if diags.errors:
        return None
    _check_collisions(group, tables, queries, diags)
    if diags.errors:
        return None

    files = _render(group, tables, queries, inputs, diags)
    if args.stdout:
        return _print_one(args.stdout, files, group, diags)
    result, failures = X.apply(group.out, files, inputs, E.CONTRACT_VERSION,
                              check=args.check, prune=not args.no_prune)
    for item in failures:
        diags.error("write_failed", item)
    if result.keep_foreign:
        diags.warning("foreign_output",
                      f"{group.out} holds files this generator did not write: "
                      + ", ".join(result.keep_foreign),
                      hint="keep hand-written code beside a generated tree, not inside it")
    if result.unreadable:
        diags.warning("unreadable_manifest", result.unreadable,
                      hint="every file is re-rendered and the manifest is rewritten")
    if args.check and result.changed:
        diags.warning("output_drift", f"{group.out} is not up to date with its inputs",
                      hint=f"run: python3 codegen/tool/gen.py generate --group {group.name} "
                           f"--out {group.out}")
        return {"group": group.name, "out": group.out, "drift": True, "detail": result.describe(),
                "write": result.write, "prune": result.prune}
    return {"group": group.name, "out": group.out, "tables": len(tables), "queries": len(queries),
            "files": len(files), "plan": result.describe(), "drift": False}


def _load_tables(group: Group, diags: DiagnosticList) -> tuple[list[M.Table], dict[str, str]]:
    tables: list[M.Table] = []
    inputs: dict[str, str] = {}
    for path in group.table_paths:
        found, src = M.load_tables(path, diags)
        if src is not None:
            inputs[src.path] = X.digest(src.text)
        tables.extend(found)
    return tables, inputs


def _load_queries(group: Group, tables: list[M.Table], diags: DiagnosticList,
                  inputs: dict[str, str]) -> list[M.CompiledQuery]:
    out: list[M.CompiledQuery] = []
    for path in group.query_paths:
        items, src = M.load_queries(path, diags)
        if src is not None:
            inputs[src.path] = X.digest(src.text)
        for item in items:
            compiled = M.compile_query(item, tables, src, diags)
            if compiled is not None:
                out.append(compiled)
    return out


def _check_collisions(group: Group, tables: list[M.Table], queries: list[M.CompiledQuery],
                      diags: DiagnosticList) -> None:
    for name, owners in E.find_collisions(tables, queries):
        diags.error("name_collision",
                    f"group {group.name!r}: {len(owners)} inputs would declare {name!r}: "
                    + ", ".join(owners),
                    hint="generated names are public, so they have to stay unique within a group")


def _render(group: Group, tables: list[M.Table], queries: list[M.CompiledQuery],
            inputs: dict[str, str], diags: DiagnosticList) -> dict[str, str]:
    """Path to text for the whole group. Rendering is total, so --check needs no write permission."""
    sources = sorted(inputs)
    files: dict[str, str] = {}
    if tables:
        files["models.blood"] = E.emit_models(group.name, tables, sources)
    for cq in queries:
        text, _ = E.emit_query(group.name, cq, _owner(cq, sources), _sql_src(cq), diags)
        files[f"q_{E.snake(cq.name)}.blood"] = text
    files["metadata.blood"] = E.emit_metadata(group.name, tables, queries, sources)
    return files


def _owner(cq: M.CompiledQuery, sources: list[str]) -> str:
    """Which input file a query came from, for the header. Falls back to the last input."""
    for path in sources:
        if "quer" in os.path.basename(path):
            return path
    return sources[-1] if sources else "<memory>"


def _sql_src(cq: M.CompiledQuery) -> Source:
    return Source("<sql>", cq.sql, label=f"query {cq.name!r}")


def _stem(rel: str) -> str:
    return rel[:-6] if rel.endswith(".blood") else rel


def _print_one(which: str, files: dict[str, str], group: Group,
               diags: DiagnosticList) -> dict[str, object] | None:
    """Write one rendered file to stdout. A name that matches nothing is an error, not a note: a
    build script that asked for `models` and got silence has to fail."""
    for rel in sorted(files):
        if _stem(rel) in (which, f"q_{E.snake(which)}", f"query_{which}"):
            sys.stdout.write(files[rel])
            return {"printed": rel}
    diags.error("unknown_output", f"group {group.name!r} renders no file as {which!r}",
                hint="available: " + ", ".join(_stem(k) for k in sorted(files)))
    return None


def _explain(args: argparse.Namespace) -> int:
    table = C.all_codes()
    if getattr(args, "code", None):
        found = table.get(args.code)
        if found is None:
            close = nearest(args.code, table)
            sys.stdout.write(f"no code {args.code!r}" +
                             (f"; did you mean {', '.join(close)}" if close else "") + "\n")
            return EXIT_USAGE
        sys.stdout.write(f"{args.code}\n  {found}\n")
        return EXIT_OK
    for code in sorted(table):
        sys.stdout.write(f"{code:32} {table[code]}\n")
    return EXIT_OK


def _report(diags: DiagnosticList, args: argparse.Namespace,
            reports: list[dict[str, object]]) -> int:
    if args.json:
        sys.stdout.write(json.dumps({"ok": diags.ok, "errors": len(diags.errors),
                                     "summary": diags.summary(), "groups": reports},
                                    indent=2, sort_keys=True) + "\n")
    else:
        if diags.items and not args.quiet or diags.errors:
            sys.stderr.write(diags.render_text() + "\n")
        for item in reports:
            if "printed" in item:
                continue
            if item.get("drift"):
                sys.stderr.write(f"drift in {item['out']}: {item['detail']}\n")
                sys.stderr.write("  would write: " + (", ".join(item["write"]) or "nothing") + "\n")
                sys.stderr.write("  would prune: " + (", ".join(item["prune"]) or "nothing") + "\n")
            elif not args.quiet:
                sys.stdout.write(f"{item['group']}: {item['tables']} table(s), "
                                 f"{item['queries']} query(ies), {item['files']} file(s) -> "
                                 f"{item['out']} ({item['plan']})\n")
    if not diags.ok:
        return EXIT_DIAGNOSTICS
    if any(item.get("drift") for item in reports):
        return EXIT_DRIFT
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
