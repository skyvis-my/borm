"""`bloodflow benchmark` - repeatable local measurements with a regression gate.

These numbers describe the Python CLI (planning, file IO, SQLite replay). They are
not Blood runtime measurements: the driver-parity contract in PLAN.md is proven by
scope 19 in Blood, and nothing here claims those numbers.
"""

from __future__ import annotations

import json
import math
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

from .. import history
from .. import schema as schema_module
from .. import sqltext
from ..db import open_database
from ..errors import EXIT_INVALID, UsageError
from ..text import table
from . import common

NAME = "benchmark"
HELP = "Measure CLI work locally and gate regressions against a baseline"
DESCRIPTION = (
    "Runs interleaved trials of the offline CLI paths (schema load, diff planning,\n"
    "migration file IO, SQLite replay) and reports min/median/p95/max with raw samples.\n"
    "--baseline FILE compares medians and exits 3 when a case is slower than\n"
    "--max-regression allows. Runs are flagged inconclusive when the confidence\n"
    "interval overlaps the baseline."
)


def add_arguments(parser) -> None:
    common.add_schema(parser)
    common.add_directory(parser)
    parser.add_argument("--reps", type=int, default=9, help="measured trials per case (default: 9)")
    parser.add_argument("--warmup", type=int, default=1, help="untimed warmup trials (default: 1)")
    parser.add_argument("--case", action="append", default=[], metavar="NAME", help="run only these cases")
    parser.add_argument("--out", default=None, metavar="FILE", help="write results JSON")
    parser.add_argument("--baseline", default=None, metavar="FILE", help="compare against a previous results file")
    parser.add_argument("--max-regression", type=float, default=0.25,
                        help="allowed median slowdown versus the baseline (default: 0.25 = 25%%)")


def run(args, ctx) -> int:
    ctx.require_config()
    if args.reps < 2:
        raise UsageError("--reps must be at least 2")
    dialect = ctx.dialect()
    target = ctx.target_schema(paths=args.schema, dialect=dialect)
    directory = common.migration_dir(ctx, args)
    meta = common.meta_dir(ctx, args)
    migrations = sqltext.read_sql_files(directory)
    base = None
    latest = history.latest_snapshot(meta)
    if latest:
        try:
            base = ctx.snapshot_schema(latest)
        except Exception as exc:  # noqa: BLE001
            ctx.debug("snapshot unusable for planning benchmark: %s" % exc)
    if base is None:
        base = schema_module.empty(dialect)
    diff_available = ctx.siblings.has("diff")
    migrate_available = ctx.siblings.has("migrate")
    paths = schema_module.expand_paths(ctx.config.root, args.schema or ctx.config.schema_entries)

    cases = [
        Case("schema.load", lambda: schema_module.merge_parts([(p, schema_module.load_file(p)) for p in paths],
                                                              dialect=dialect)),
        Case("schema.fingerprint", lambda: schema_module.fingerprint(target)),
        Case("migrations.read", lambda: sqltext.read_sql_files(directory)),
        Case("metadata.integrity", lambda: history.integrity(directory, meta, dialect=dialect)),
        Case("diff.plan", lambda: common.plan(ctx, base, target, None, action="benchmark"),
             enabled=diff_available, reason="diff module unavailable"),
        Case("sqlite.replay", lambda: _replay(migrations),
             enabled=bool(migrations) and dialect == "sqlite",
             reason="no migration files" if not migrations else "dialect is not sqlite"),
        Case("migrate.apply", lambda: _sibling_apply(ctx, directory, migrations),
             enabled=bool(migrations) and migrate_available and dialect == "sqlite",
             reason="migrate module unavailable" if not migrate_available else "no migration files"),
        Case("studio.serialize", lambda: json.dumps({"schema": target, "summary": schema_module.summarize(target)},
                                                    sort_keys=True)),
    ]
    if args.case:
        wanted = set(args.case)
        unknown = wanted - {case.name for case in cases}
        if unknown:
            raise UsageError("unknown case(s): %s" % ", ".join(sorted(unknown)),
                             hint="Available: %s" % ", ".join(case.name for case in cases))
        cases = [case for case in cases if case.name in wanted]

    results = _measure(cases, reps=args.reps, warmup=args.warmup)
    baseline = _load_baseline(args.baseline) if args.baseline else None
    comparisons = _compare(results, baseline, args.max_regression) if baseline else {}
    payload = {
        "ok": not any(item["verdict"] == "regression" for item in comparisons.values()),
        "command": "benchmark",
        "environment": {
            "python": python_version(),
            "platform": host_platform(),
            "reps": args.reps,
            "warmup": args.warmup,
            "interleaved": True,
            "dialect": dialect,
        },
        "results": results,
        "baseline": args.baseline,
        "comparison": comparisons,
        "scope": "python CLI only; see PLAN.md performance contract for the Blood runtime gate",
    }
    if args.out:
        path = Path(args.out)
        if not path.is_absolute():
            path = ctx.config.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        payload["out"] = str(path)
    ctx.emit(payload, _render(payload))
    if payload["ok"]:
        return 0
    return EXIT_INVALID


class Case:
    def __init__(self, name, fn, enabled: bool = True, reason: str = ""):
        self.name = name
        self.fn = fn
        self.enabled = enabled
        self.reason = reason


def _measure(cases, reps: int, warmup: int) -> dict:
    """Interleave trials so drift in machine load affects every case equally."""
    results = {}
    for case in cases:
        if not case.enabled:
            results[case.name] = {"status": "skipped", "reason": case.reason}
            continue
        results[case.name] = {"status": "running", "samples": []}
    for round_index in range(warmup + reps):
        for case in cases:
            record = results.get(case.name)
            if not record or record["status"] != "running":
                continue
            started = time.perf_counter()
            try:
                case.fn()
            except Exception as exc:  # noqa: BLE001 - a failing case must not kill the run
                record["status"] = "error"
                record["error"] = "%s: %s" % (type(exc).__name__, exc)
                continue
            elapsed = (time.perf_counter() - started) * 1000.0
            if round_index < warmup:
                continue
            record["samples"].append(round(elapsed, 6))
    for name, record in results.items():
        if record.get("status") != "running":
            continue
        record["status"] = "ok"
        record.update(describe(record["samples"]))
    return results


def describe(samples) -> dict:
    values = sorted(float(s) for s in samples)
    if not values:
        return {}
    n = len(values)
    median = statistics.median(values)
    stdev = statistics.stdev(values) if n > 1 else 0.0
    half = 1.96 * stdev / math.sqrt(n) if n > 1 and stdev else 0.0
    return {
        "n": n,
        "minMs": values[0],
        "maxMs": values[-1],
        "meanMs": round(sum(values) / n, 6),
        "medianMs": round(median, 6),
        "p95Ms": round(percentile(values, 95), 6),
        "ci95": [round(max(0.0, median - half), 6), round(median + half, 6)],
        "inconclusive": bool(median and half / median > 0.20),
    }


def percentile(sorted_values, pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(math.floor(position))
    high = min(low + 1, len(sorted_values) - 1)
    weight = position - low
    return sorted_values[low] * (1 - weight) + sorted_values[high] * weight


def _replay(migrations) -> None:
    with tempfile.TemporaryDirectory(prefix="bloodflow-bench-") as scratch:
        database = open_database(dialect="sqlite", url=str(Path(scratch) / "bench.sqlite"))
        try:
            for migration in migrations:
                result = database.execute_statements(migration["statements"])
                if result["failed"]:
                    raise RuntimeError("%s failed: %s" % (migration["name"], result["failed"]["error"]))
        finally:
            database.close()


def _sibling_apply(ctx, directory, migrations) -> None:
    with tempfile.TemporaryDirectory(prefix="bloodflow-bench-") as scratch:
        database = open_database(dialect="sqlite", url=str(Path(scratch) / "bench.sqlite"))
        try:
            ctx.siblings.migrate.apply(database.conn, str(directory))
        finally:
            database.close()


def _load_baseline(path: str) -> dict:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    results = document.get("results", document)
    if not isinstance(results, dict):
        raise UsageError("%s: expected an object of case -> results" % path)
    return results


def _compare(results: dict, baseline: dict, max_regression: float) -> dict:
    comparisons = {}
    for name, record in results.items():
        if record.get("status") != "ok":
            comparisons[name] = {"verdict": record.get("status", "unknown"),
                                 "detail": record.get("reason") or record.get("error") or ""}
            continue
        old = baseline.get(name)
        if not isinstance(old, dict) or not isinstance(old.get("medianMs"), (int, float)) or old["medianMs"] <= 0:
            comparisons[name] = {"verdict": "new", "detail": "no baseline median for this case",
                                 "medianMs": record["medianMs"]}
            continue
        ratio = record["medianMs"] / old["medianMs"]
        low, high = (record.get("ci95") or [0.0, float("inf")])[:2]
        overlaps = low <= old["medianMs"] <= high
        verdict = "ok"
        if ratio > 1.0 + max_regression:
            verdict = "inconclusive" if overlaps else "regression"
        comparisons[name] = {
            "verdict": verdict,
            "baselineMedianMs": old["medianMs"],
            "medianMs": record["medianMs"],
            "ratio": round(ratio, 4),
            "threshold": round(1.0 + max_regression, 4),
            "overlapsBaselineCi": overlaps,
        }
    return comparisons


def _render(payload):
    def render(document):
        lines = ["benchmark python %s (%s)" % (document["environment"]["python"], document["environment"]["platform"])]
        lines.append("  reps=%d warmup=%d  %s" % (document["environment"]["reps"], document["environment"]["warmup"],
                                                  document["scope"]))
        header = ["case", "n", "min(ms)", "med(ms)", "p95(ms)", "max(ms)", "verdict"]
        rows = []
        for name, record in document["results"].items():
            if record.get("status") != "ok":
                rows.append([name, "-", "-", "-", "-", "-", "%s: %s" % (record["status"],
                                                                        record.get("reason") or record.get("error"))])
                continue
            verdict = (document["comparison"].get(name) or {}).get("verdict", "-")
            flags = " inconclusive" if record.get("inconclusive") else ""
            rows.append([name, record["n"], "%.3f" % record["minMs"], "%.3f" % record["medianMs"],
                         "%.3f" % record["p95Ms"], "%.3f" % record["maxMs"], verdict + flags])
        lines.extend("  " + line for line in table(rows, header))
        if document["comparison"]:
            regressions = [name for name, item in document["comparison"].items() if item["verdict"] == "regression"]
            if regressions:
                lines.append("  REGRESSION: %s" % ", ".join(regressions))
        if document.get("out"):
            lines.append("  wrote %s" % document["out"])
        return lines

    return render


def python_version() -> str:
    return "%d.%d.%d" % sys.version_info[:3]


def host_platform() -> str:
    return "%s/%s" % (platform.system().lower(), platform.machine().lower())
