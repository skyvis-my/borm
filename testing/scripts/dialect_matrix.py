#!/usr/bin/env python3
"""Dialect certification matrix: run existing Makefile targets and record what each one proves.

Python stdlib only. The matrix is a table of (dialect, capability) cells; every cell carries an
evidence basis, and a cell may only report `pass` when a make target actually ran for it.

Evidence bases:
  live-target    a make target exists for this cell and its exit status is evidence about the dialect
  sqlite-standin only the SQLite stand-in ran, so the dialect claim stays unproven
  unmapped       no make target in this workspace says anything about this cell

`pass` / `fail` therefore mean "a target ran and did / did not exit 0". Anything else - not run,
plan mode, make or the target absent, stand-in, unmapped - is `unverified`, never a silent pass and
never an invented "unsupported". The built-in self-check rejects any pass without a recorded exit 0.

Usage:
  python3 testing/scripts/dialect_matrix.py --plan          # enumerate, invoke nothing
  python3 testing/scripts/dialect_matrix.py --dialect sqlite
  python3 testing/scripts/dialect_matrix.py --only postgres:migrations --json out.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = 1
REQUIRED_TOOLCHAIN = "blood 0.0.25"
ROOT = Path(__file__).resolve().parents[2]

DIALECTS = ("postgres", "sqlite", "d1", "mysql")

LIVE = "live-target"
STANDIN = "sqlite-standin"
UNMAPPED = "unmapped"

PASS = "pass"
FAIL = "fail"
UNVERIFIED = "unverified"

TAIL_CHARS = 400


@dataclass(frozen=True)
class Cell:
    """One (dialect, capability) slot and the make targets that could certify it."""

    capability: str
    subject: str
    targets: tuple[str, ...] = ()
    basis: str = UNMAPPED
    note: str = ""


@dataclass
class Invocation:
    """A single command the harness actually started."""

    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int | None = None

    @property
    def ran(self) -> bool:
        return self.returncode is not None

    def to_json(self) -> dict:
        return {
            "argv": list(self.argv),
            "env": dict(self.env),
            "returncode": self.returncode,
            "duration_ms": self.duration_ms,
            "stdout_tail": tail(self.stdout),
            "stderr_tail": tail(self.stderr),
        }


@dataclass
class Result:
    dialect: str
    capability: str
    subject: str
    targets: tuple[str, ...]
    basis: str
    note: str
    verdict: str = UNVERIFIED
    reasons: list[str] = field(default_factory=list)
    invocations: list[Invocation] = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "dialect": self.dialect,
            "capability": self.capability,
            "subject": self.subject,
            "verdict": self.verdict,
            "evidence_basis": self.basis,
            "note": self.note,
            "reasons": list(self.reasons),
            "make_targets": list(self.targets),
            "invocations": [i.to_json() for i in self.invocations],
        }


def tail(text: str) -> str:
    text = text.strip()
    return text[-TAIL_CHARS:] if len(text) > TAIL_CHARS else text


def live(capability: str, subject: str, targets: tuple[str, ...], note: str = "") -> Cell:
    return Cell(capability, subject, targets, LIVE, note)


def standin(capability: str, subject: str, targets: tuple[str, ...], note: str) -> Cell:
    return Cell(capability, subject, targets, STANDIN, note)


def unmapped(capability: str, subject: str, note: str) -> Cell:
    return Cell(capability, subject, (), UNMAPPED, note)


# Capability rows. A target appears here only when the Makefile recipe behind it reaches the
# dialect it is credited for: `d1-admin` builds D1 SQL but executes it on SQLite, so it is a
# stand-in for d1 and live evidence for sqlite.
MATRIX: dict[str, dict[str, Cell]] = {
    "ordered_binds": {
        "postgres": live("ordered_binds", "Dense ascending $1..$n binds", ("native",)),
        "sqlite": live("ordered_binds", "Dense ascending ?1..?n binds", ("native",)),
        "d1": standin(
            "ordered_binds", "?1 binds through a Worker binding", ("sqlite-native",),
            "SQLite rendering agreement is portability, not evidence about a D1 Worker binding.",
        ),
        "mysql": unmapped("ordered_binds", "MySQL bind syntax",
                          "MySQL placeholders are outside the bf_testing ordered-bind contract."),
    },
    "ddl_render": {
        "postgres": live("ddl_render", "PostgreSQL DDL for the notices fixture", ("ddl",)),
        "sqlite": live("ddl_render", "SQLite DDL for the notices fixture", ("ddl",)),
        "d1": standin(
            "ddl_render", "D1 DDL", ("ddl",),
            "build/notices.sqlite.sql is a SQLite rendering reused as the D1 artifact.",
        ),
        "mysql": unmapped("ddl_render", "MySQL DDL", "No make target renders D1/MySQL DDL here."),
    },
    "server_parity_oracle": {
        "postgres": live("server_parity_oracle", "Parity oracle against a live server", ("oracle",)),
        "sqlite": live("server_parity_oracle", "Parity oracle statements", ("oracle",)),
        "d1": unmapped("server_parity_oracle", "Parity oracle on D1",
                       "The oracle never opens a D1 connection."),
        "mysql": unmapped("server_parity_oracle", "Parity oracle on MySQL",
                          "MySQL is not part of the parity oracle."),
    },
    "catalog_inspect": {
        "postgres": live("catalog_inspect", "Introspected catalog on PostgreSQL", ("catalog",)),
        "sqlite": live("catalog_inspect", "Local catalog on SQLite", ("sqlite-native",)),
        "d1": unmapped("catalog_inspect", "Catalog through a Worker binding",
                       "No make target introspects a D1 catalog."),
        "mysql": unmapped("catalog_inspect", "MySQL catalog", "No make target introspects MySQL."),
    },
    "compound_expressions": {
        "postgres": live("compound_expressions", "Expression and compound rendering", ("compound",)),
        "sqlite": unmapped("compound_expressions", "Compound expressions on SQLite",
                           "make compound runs the flow checks, not a SQLite server."),
        "d1": unmapped("compound_expressions", "Compound expressions on D1", "Not exercised."),
        "mysql": unmapped("compound_expressions", "Compound expressions on MySQL", "Not exercised."),
    },
    "eager_relations": {
        "postgres": live("eager_relations", "Eager relation loading", ("eager",)),
        "sqlite": unmapped("eager_relations", "Eager loading on SQLite",
                           "make eager drives tools/relations against PostgreSQL."),
        "d1": unmapped("eager_relations", "Eager loading on D1", "Not exercised."),
        "mysql": unmapped("eager_relations", "Eager loading on MySQL", "Not exercised."),
    },
    "host_binding": {
        "postgres": live("host_binding", "Host-level driver probe", ("host-check",)),
        "sqlite": unmapped("host_binding", "Host probe on SQLite", "make host-check is PostgreSQL-only."),
        "d1": unmapped("host_binding", "Host probe on D1", "A Worker host is not probed here."),
        "mysql": unmapped("host_binding", "Host probe on MySQL", "Not exercised."),
    },
    "version_probe": {
        "postgres": live("version_probe", "Server version probe", ("pg-matrix",)),
        "sqlite": unmapped("version_probe", "Version probe on SQLite", "No SQLite version probe target."),
        "d1": unmapped("version_probe", "Version probe on D1", "Not exercised."),
        "mysql": unmapped("version_probe", "Version probe on MySQL", "Not exercised."),
    },
    "generated_codegen": {
        "postgres": live("generated_codegen", "Generated code stays in sync", ("generated-check",)),
        "sqlite": live("generated_codegen", "Generated code for the SQLite fixture", ("generated-check",)),
        "d1": standin("generated_codegen", "Generated code on D1", ("d1-admin",),
                      "bf_d1kit runs with BORM_D1_GENERATED against a SQLite stand-in."),
        "mysql": unmapped("generated_codegen", "Generated code on MySQL", "Not exercised."),
    },
    "acceptance_cli": {
        "postgres": live("acceptance_cli", "CLI acceptance flow on a live server", ("cli-check",)),
        "sqlite": live("acceptance_cli", "CLI acceptance flow build and checks", ("cli-check",)),
        "d1": unmapped("acceptance_cli", "CLI acceptance on D1", "Not exercised."),
        "mysql": unmapped("acceptance_cli", "CLI acceptance on MySQL", "Not exercised."),
    },
    "migrations": {
        "postgres": live("migrations", "Migration plan applied to a live database", ("migration-check",)),
        "sqlite": live("migrations", "D1-kit migration on SQLite", ("d1-admin",)),
        "d1": standin("migrations", "Migrations on a Worker binding", ("d1-admin",),
                      "bf_d1kit never opens a D1 connection, only the SQLite stand-in."),
        "mysql": live("migrations", "MySQL migration and diff", ("mysql-migrations",)),
    },
    "roundtrip_snapshots": {
        "postgres": live("roundtrip_snapshots", "Snapshot roundtrip on a live server", ("roundtrip",)),
        "sqlite": live("roundtrip_snapshots", "Snapshot suite on SQLite", ("snapshots",)),
        "d1": unmapped("roundtrip_snapshots", "Snapshots on D1", "Not exercised."),
        "mysql": unmapped("roundtrip_snapshots", "Snapshots on MySQL", "Not exercised."),
    },
    "introspection": {
        "postgres": live("introspection", "Introspect a live schema", ("introspection",)),
        "sqlite": unmapped("introspection", "SQLite introspection", "make introspection is PostgreSQL-only."),
        "d1": unmapped("introspection", "D1 introspection", "Not exercised."),
        "mysql": unmapped("introspection", "MySQL introspection", "Not exercised."),
    },
    "schema_diff": {
        "postgres": live("schema_diff", "Schema diff against a live server", ("schema-diff",)),
        "sqlite": unmapped("schema_diff", "SQLite schema diff", "Not exercised by a make target."),
        "d1": unmapped("schema_diff", "D1 schema diff", "Not exercised."),
        "mysql": live("schema_diff", "MySQL schema diff", ("mysql-migrations",),
                      "tools/test-mysql-diff runs inside make mysql-migrations."),
    },
    "native_example": {
        "postgres": live("native_example", "Native example binary plus blood check and lint", ("native",)),
        "sqlite": unmapped("native_example", "Native example on SQLite",
                           "native_example.main is exercised on the PostgreSQL path."),
        "d1": unmapped("native_example", "Native example on D1", "Not exercised."),
        "mysql": live("native_example", "MySQL example binary", ("mysql-native",)),
    },
    "negative_diagnostics": {
        "postgres": live("negative_diagnostics", "Expected compiler refusals", ("fixtures",)),
        "sqlite": live("negative_diagnostics", "Expected compiler refusals", ("fixtures",)),
        "d1": unmapped("negative_diagnostics", "D1 refusals", "No negative D1 case exists."),
        "mysql": unmapped("negative_diagnostics", "MySQL refusals", "Not exercised."),
    },
    "worker_binding": {
        "postgres": unmapped("worker_binding", "Worker binding", "Not a D1 concern."),
        "sqlite": unmapped("worker_binding", "Worker binding", "Not a D1 concern."),
        "d1": live("worker_binding", "Local Worker harness against a D1 binding", ("d1-worker",),
                   "Evidence from d1/js/harness.mjs, not from the bf_testing fixtures."),
        "mysql": unmapped("worker_binding", "Worker binding", "Not a D1 concern."),
    },
    "wasm_build": {
        "postgres": unmapped("wasm_build", "wasm32 cdylib", "Not exercised."),
        "sqlite": unmapped("wasm_build", "wasm32 cdylib", "Not exercised."),
        "d1": live("wasm_build", "bf_d1 compiled to wasm32-unknown-unknown", ("d1-wasm",)),
        "mysql": unmapped("wasm_build", "wasm32 cdylib", "Not exercised."),
    },
}

UNVERIFIABLE = (
    (STANDIN, "SQLite stand-in ran; the D1 claim is unproven."),
    (UNMAPPED, "No make target maps this cell; nothing was claimed."),
)


def make_targets(makefile: Path) -> set[str]:
    """Target names declared in the Makefile, including .PHONY listings."""
    found: set[str] = set()
    if not makefile.is_file():
        return found
    rule = re.compile(r"^([A-Za-z0-9_.$%-]+):\s")
    for line in makefile.read_text(encoding="utf-8").splitlines():
        if line.startswith(("\t", "#")):
            continue
        if line.startswith(".PHONY:"):
            found.update(line.split(":", 1)[1].split())
            continue
        match = rule.match(line)
        if match:
            found.add(match.group(1))
    return found


class MakeRunner:
    """Runs `make -C <root> <target>` and captures output. Injectable for tests."""

    def __init__(self, root: Path, make_bin: str = "make") -> None:
        self.root = root
        self.make_bin = make_bin
        self.cache: dict[tuple[str, ...], Invocation] = {}

    def available(self) -> bool:
        return shutil.which(self.make_bin) is not None

    def toolchain(self) -> Invocation:
        return self._spawn(("blood", "--version"), {})

    def target(self, name: str, env: dict[str, str] | None = None) -> Invocation:
        env = env or {}
        key = (name, *sorted(env.items()))
        if key not in self.cache:
            self.cache[key] = self._spawn(("make", "-C", str(self.root), name), env)
        return self.cache[key]

    def _spawn(self, argv: tuple[str, ...], env: dict[str, str]) -> Invocation:
        started = time.monotonic()
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout())
        except (OSError, subprocess.SubprocessError) as exc:
            return Invocation(argv, env=tuple(env.items()),
                              stderr=f"{type(exc).__name__}: {exc}")
        return Invocation(
            argv,
            env=tuple(env.items()),
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    @staticmethod
    def timeout() -> float | None:
        raw = os.environ.get("BORM_MATRIX_TIMEOUT", "")
        return float(raw) if raw else None


class FakeRunner:
    """Stand-in runner for tests: records argv, returns canned exit codes."""

    def __init__(self, exits: dict[str, int] | None = None, toolchain: str = REQUIRED_TOOLCHAIN,
                 available: bool = True) -> None:
        self.exits = dict(exits or {})
        self.toolchain_text = toolchain
        self.is_available = available
        self.calls: list[tuple[str, ...]] = []

    def available(self) -> bool:
        return self.is_available

    def toolchain(self) -> Invocation:
        self.calls.append(("blood", "--version"))
        return Invocation(("blood", "--version"), returncode=0, stdout=self.toolchain_text + "\n")

    def target(self, name: str, env: dict[str, str] | None = None) -> Invocation:
        argv = ("make", "-C", "<root>", name)
        self.calls.append(argv)
        return Invocation(argv, env=tuple((env or {}).items()),
                          returncode=self.exits.get(name, 0), stdout=f"ran {name}\n")


def cells(dialects: tuple[str, ...], capabilities: tuple[str, ...],
          allowed: set[tuple[str, str]] | None = None) -> list[tuple[str, str, Cell]]:
    out = []
    for capability in capabilities:
        row = MATRIX[capability]
        for dialect in dialects:
            if dialect in row and (allowed is None or (dialect, capability) in allowed):
                out.append((dialect, capability, row[dialect]))
    return out


def certify(cell: Cell, runner, known: set[str], *, plan: bool) -> tuple[str, list[str], list[Invocation]]:
    """Decide one cell. The basis gate runs first, so stand-in and unmapped can never reach pass."""
    for basis, reason in UNVERIFIABLE:
        if cell.basis == basis:
            return UNVERIFIED, [reason] + ([cell.note] if cell.note else []), []
    if plan:
        return UNVERIFIED, ["Plan mode: targets were listed, not invoked."], []
    if not runner.available():
        return UNVERIFIED, ["`make` is not on PATH, so nothing was invoked."], []

    invocations = [runner.target(name) for name in cell.targets]
    missing = [name for name in cell.targets if name not in known]
    reasons = [f"`{name}` is not a target of {ROOT.name}/Makefile." for name in missing]
    never_started = [i for i in invocations if not i.ran]
    if never_started:
        reasons += [f"{' '.join(i.argv)} never reported an exit status: {tail(i.stderr) or 'unknown'}"
                    for i in never_started]
    if missing or never_started:
        return UNVERIFIED, reasons, invocations

    failed = [i for i in invocations if i.returncode != 0]
    if failed:
        detail = ", ".join(
            f"{' '.join(i.argv)} -> " + (f"exit {i.returncode}" if i.ran else "did not run")
            for i in failed)
        return FAIL, [f"A make target exited non-zero: {detail}."], invocations
    return PASS, [f"{' '.join(i.argv) if i.argv else name} exited 0."
                  for i, name in zip(invocations, cell.targets)], invocations


def self_check(results: list[Result]) -> list[str]:
    """Refuse any pass that has no recorded exit-0 invocation, and any non-unverified stand-in."""
    problems = []
    for res in results:
        if res.verdict == PASS:
            if res.basis != LIVE:
                problems.append(f"{res.dialect}:{res.capability} passed on a {res.basis} basis")
            elif not any(i.ran and i.returncode == 0 for i in res.invocations):
                problems.append(f"{res.dialect}:{res.capability} passed without a recorded exit 0")
        if res.basis in (STANDIN, UNMAPPED) and res.verdict != UNVERIFIED:
            problems.append(f"{res.dialect}:{res.capability} is a {res.basis} cell but reports {res.verdict}")
    return problems


def build(runner, dialects, capabilities, *, plan=False, allowed=None) -> dict:
    known = make_targets(ROOT / "Makefile")
    tool = runner.toolchain()
    toolchain_version = tail(tool.stdout) if tool.ran else ""
    selected = cells(dialects, capabilities, allowed)
    results = []
    for dialect, capability, cell in selected:
        verdict, reasons, invocations = certify(cell, runner, known, plan=plan)
        results.append(Result(dialect, capability, cell.subject, cell.targets, cell.basis,
                              cell.note, verdict, reasons, invocations))
    problems = self_check(results)
    counts = {v: sum(1 for r in results if r.verdict == v) for v in (PASS, FAIL, UNVERIFIED)}
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": None if plan else time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "mode": "plan" if plan else "run",
        "workspace": ROOT.name,
        "toolchain": {"argv": ["blood", "--version"], "required": REQUIRED_TOOLCHAIN,
                      "reported": toolchain_version,
                      "matches": toolchain_version.startswith(REQUIRED_TOOLCHAIN)},
        "make_targets_known": sorted(known),
        "dialects": [d for d in DIALECTS if any(r.dialect == d for r in results)],
        "capabilities": [c for c in MATRIX if any(r.capability == c for r in results)],
        "counts": counts,
        "cells": [r.to_json() for r in results],
        "self_check": "ok" if not problems else problems,
        "_results": results,
    }


SYMBOL = {PASS: "pass", FAIL: "fail", UNVERIFIED: "unverified"}


def markdown(report: dict) -> str:
    dialects = report["dialects"]
    lines = [
        "# Dialect certification matrix",
        "",
        f"Mode `{report['mode']}`. Toolchain `{report['toolchain']['reported'] or 'unknown'}` "
        f"(Makefile gate requires `{REQUIRED_TOOLCHAIN}`).",
        "",
        "`pass` is only printed when a listed make target exited 0 for that cell. `unverified` means "
        "no evidence was booked: the cell was not run, is a SQLite stand-in for D1, or has no make "
        "target at all. It is not a claim that a dialect lacks the capability.",
        "",
        "| capability | " + " | ".join(dialects) + " |",
        "| --- |" + " --- |" * len(dialects),
    ]
    by_cap: dict[str, dict[str, Result]] = {}
    for res in report["_results"]:
        by_cap.setdefault(res.capability, {})[res.dialect] = res
    for capability in report["capabilities"]:
        row = by_cap[capability]
        lines.append(f"| `{capability}` | " + " | ".join(
            f"{SYMBOL[row[d].verdict]} \\[{row[d].basis[:4]}\\]" if d in row else "-"
            for d in dialects) + " |")

    lines += ["", f"Totals: {report['counts'][PASS]} pass, {report['counts'][FAIL]} fail, "
                  f"{report['counts'][UNVERIFIED]} unverified.", "",
              "## Evidence", ""]
    booked = [r for r in report["_results"] if r.verdict in (PASS, FAIL)]
    if not booked:
        lines.append("No cell has recorded exit status. Nothing below is claimed.")
    for res in booked:
        lines.append(f"### {res.dialect} / {res.capability} - {SYMBOL[res.verdict]}")
        lines.append("")
        for inv in res.invocations:
            status = f"exit {inv.returncode}" if inv.ran else "did not run"
            env = "" if not inv.env else " " + " ".join(f"{k}={v}" for k, v in inv.env)
            lines.append(f"- `{' '.join(inv.argv)}`{env} -> {status}"
                         + (f", {inv.duration_ms} ms" if inv.duration_ms is not None else ""))
            for note in (tail(inv.stderr), tail(inv.stdout)):
                if note:
                    lines.append(f"  - {' '.join(note.splitlines()[-2:])}")
        lines.append("")

    lines += ["## Not claimed", ""]
    quiet = [r for r in report["_results"] if r.verdict == UNVERIFIED]
    if not quiet:
        lines.append("Every cell had exit status to report.")
    for res in quiet:
        lines.append(f"- {res.dialect} / `{res.capability}` ({res.basis}): " + " ".join(res.reasons))
    lines.append("")
    lines.append("## Basis key")
    lines.append("")
    lines.append(f"- `{LIVE}` - a make target's exit status is evidence for this cell")
    lines.append(f"- `{STANDIN}` - a SQLite stand-in ran; the D1 claim stays unproven")
    lines.append(f"- `{UNMAPPED}` - no make target addresses this cell")
    if report["self_check"] != "ok":
        lines += ["", "## Self check failed", ""] + [f"- {p}" for p in report["self_check"]]
    return "\n".join(lines) + "\n"


def parse(args: argparse.Namespace) -> tuple[tuple[str, ...], tuple[str, ...], set[tuple[str, str]]]:
    dialects = tuple(args.dialect or ()) or DIALECTS
    bad = [d for d in dialects if d not in DIALECTS]
    if bad:
        raise SystemExit(f"unknown dialect(s): {', '.join(bad)}; expected {', '.join(DIALECTS)}")
    capabilities = tuple(args.capability or ()) or tuple(MATRIX)
    bad = [c for c in capabilities if c not in MATRIX]
    if bad:
        raise SystemExit(f"unknown capability(ies): {', '.join(bad)}; expected {', '.join(MATRIX)}")
    allowed: set[tuple[str, str]] = set()
    for spec in args.only:
        dialect, _, capability = spec.partition(":")
        if dialect not in dialects or capability not in capabilities or dialect not in MATRIX[capability]:
            raise SystemExit(f"--only {spec}: not in the selected dialects/capabilities")
        allowed.add((dialect, capability))
    return dialects, capabilities, allowed or None


def main(argv: list[str] | None = None, runner=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", action="store_true", help="enumerate cells and invoke nothing")
    parser.add_argument("--dialect", action="append", choices=DIALECTS, help="limit to a dialect")
    parser.add_argument("--capability", action="append", choices=tuple(MATRIX), help="limit to a capability")
    parser.add_argument("--only", action="append", default=[], metavar="DIALECT:CAPABILITY",
                        help="certify only this cell, running only its make targets")
    parser.add_argument("--json", metavar="PATH", help="write JSON evidence (default build/dialect-matrix)")
    parser.add_argument("--markdown", metavar="PATH", help="write the markdown matrix")
    parser.add_argument("--out-dir", default=str(ROOT / "build" / "dialect-matrix"),
                        help="directory for the default evidence files")
    opts = parser.parse_args(argv)
    dialects, capabilities, allowed = parse(opts)

    active = runner or MakeRunner(ROOT)
    report = build(active, dialects, capabilities, plan=opts.plan, allowed=allowed)

    json_path = Path(opts.json) if opts.json else Path(opts.out_dir) / "dialect-matrix.json"
    md_path = Path(opts.markdown) if opts.markdown else Path(opts.out_dir) / "dialect-matrix.md"
    for path in (json_path, md_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in report.items() if k != "_results"}
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(markdown(report), encoding="utf-8")

    for res in report["_results"]:
        print(f"{res.dialect:9} {res.capability:22} {SYMBOL[res.verdict]:11} ({res.basis})")
    print(f"evidence: {json_path} {md_path}")

    if report["self_check"] != "ok":
        for problem in report["self_check"]:
            print(f"self-check: {problem}", file=sys.stderr)
        return 2
    if opts.plan:
        return 0
    return 1 if report["counts"][FAIL] else 0


if __name__ == "__main__":
    raise SystemExit(main())
