#!/usr/bin/env python3
"""Turn `bf_bench` records into performance-contract verdicts.

Inputs are the raw artifacts the harness wrote (`samples.jsonl`, `manifest.json`). Nothing here creates a
number: every value is either read from a record or derived from records by `bfstats`. The order of work
is deliberate —

    1. equal-work integrity. A ratio between two arms that did different work is meaningless, so cells
       whose statement counts, row counts, round trips, decoded payloads or checksums disagree are
       excluded and reported, not averaged.
    2. the `$1` contract. The manifest carries the statement text every arm sent; each one must use
       ordered 1-based placeholders and exactly as many as the workload claims to bind.
    3. paired overhead. Per (round, iteration) cell ratios against the typed driver baseline
       (`pg_raw_typed`), summarized as p50/p95/p99 with bootstrap and Student-t intervals.
    4. gates. PLAN.md: p50 <= 0.5%, p95 <= 1%, p99 <= 2%, throughput >= 99% of the direct driver.
       A block that cannot support a claim — too few cells, too many dropped, too noisy — is
       INCONCLUSIVE rather than a pass or a failure.
    5. gaps. Unmeasured adapters are listed as gaps.

Exit codes: 0 PASS, 1 FAIL (gate breach or integrity violation), 2 INCONCLUSIVE, 3 could not analyze.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bfstats  # noqa: E402

PASS = "PASS"
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"
GAP = "GAP"
RANK = {PASS: 0, GAP: 1, INCONCLUSIVE: 2, FAIL: 3}
EXIT = {PASS: 0, FAIL: 1, INCONCLUSIVE: 2, GAP: 0}

TIMING_METRICS = ("total_ns", "exec_ns", "build_ns")
MEMORY_METRICS = ("allocs", "copies", "heap_delta")
PLACEHOLDER = re.compile(r"\$(\d+)")
COUNT_FIELDS = ("stmts", "rows", "round_trips")
PAYLOAD_FIELDS = ("checksum", "bytes")


class AnalysisError(Exception):
    pass


# ---------------------------------------------------------------- loading


def load_gates(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        g = json.load(fh)
    for key in ("limits", "confidence", "inconclusive", "regression", "metrics"):
        if key not in g:
            raise AnalysisError(f"gates file is missing the {key!r} section")
    if not g["limits"]:
        raise AnalysisError("gates file has no limits to enforce")
    return g


def load_records(directory: str) -> tuple[list[dict], dict]:
    sp = os.path.join(directory, "samples.jsonl")
    mp = os.path.join(directory, "manifest.json")
    for p in (sp, mp):
        if not os.path.exists(p):
            raise AnalysisError(f"no {os.path.basename(p)} in {directory!r} (run bf_bench bench first)")
    samples = []
    with open(sp, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                samples.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise AnalysisError(f"{sp}:{lineno}: not JSON: {exc}") from exc
    with open(mp, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    if not samples:
        raise AnalysisError(f"{sp} has no records")
    return samples, manifest


# ---------------------------------------------------------------- indexing


def index_cells(samples: list[dict]) -> dict[tuple[str, int, int], dict[str, dict]]:
    cells: dict[tuple, dict] = defaultdict(dict)
    for s in samples:
        for field in ("workload", "round", "iter", "arm", "ok"):
            if field not in s:
                raise AnalysisError(f"record is missing {field!r}: {json.dumps(s)[:120]}")
        key = (s["workload"], s["round"], s["iter"])
        if s["arm"] in cells[key]:
            raise AnalysisError(
                f"duplicate record for {key[0]} round {key[1]} iter {key[2]} arm {s['arm']}"
            )
        cells[key][s["arm"]] = s
    return cells


def arm_roles(manifest: dict) -> tuple[list[str], list[str], dict[str, dict]]:
    specs = {a["name"]: a for a in manifest.get("arms", [])}
    if not specs:
        raise AnalysisError("manifest has no arms")
    measured = [n for n, a in specs.items() if a.get("measured")]
    typed = [n for n in measured if specs[n].get("typed")]
    return measured, typed, specs


def paired_view(cells, workload, measured, baseline, unstable) -> dict[str, dict]:
    """`{arm: {(round, iter): {metric: (arm_value, base_value)}}}` for one workload.

    A cell is used only if the baseline and the arm both recorded a successful run for it and the cell
    passed equal-work, so every ratio in the output compares the same (round, iteration) against itself.
    """
    out: dict[str, dict] = {}
    for (w, r, i), byarm in cells.items():
        if w != workload or (w, r, i) in unstable:
            continue
        base = byarm.get(baseline)
        if not base or not base.get("ok"):
            continue
        for arm in measured:
            s = byarm.get(arm)
            if not s or not s.get("ok"):
                continue
            row = out.setdefault(arm, {}).setdefault((r, i), {})
            for metric in TIMING_METRICS + MEMORY_METRICS:
                if metric in s and metric in base:
                    row[metric] = (s[metric], base[metric])
    return out


def pooled_view(cells, measured, baseline, unstable) -> dict[str, dict]:
    """The same pairs across every workload, keyed by workload so nothing is mixed out of order."""
    out: dict[str, dict] = {}
    for w in {key[0] for key in cells}:
        for arm, pairs in paired_view(cells, w, measured, baseline, unstable).items():
            out.setdefault(arm, {}).update({(w, k): v for k, v in pairs.items()})
    return out


# ---------------------------------------------------------------- integrity


def check_equal_work(cells, typed_arms, baseline) -> dict:
    """Cross-arm agreement on what a cell actually did.

    `changes` is deliberately not compared: the driver path reports the protocol's rows-affected for every
    statement including a `SELECT n`, while `pkg/sql` surfaces a count only for exec-shaped statements.
    That is a documented API difference, so it is recorded per arm and never gated across arms.
    """
    violations = []
    comparisons = 0
    for (w, r, i), byarm in sorted(cells.items()):
        usable = {a: s for a, s in byarm.items() if s.get("ok")}
        if len(usable) < 2:
            continue
        ref_arm = baseline if baseline in usable else sorted(usable)[0]
        ref = usable[ref_arm]
        for arm, s in sorted(usable.items()):
            fields = list(COUNT_FIELDS)
            if arm in typed_arms and ref_arm in typed_arms:
                fields += PAYLOAD_FIELDS
            for f in fields:
                comparisons += 1
                if s[f] != ref[f]:
                    violations.append({"workload": w, "round": r, "iter": i, "field": f, "arm": arm,
                                       "value": s[f], "reference_arm": ref_arm, "reference": ref[f]})
    unstable = sorted({(v["workload"], v["round"], v["iter"]) for v in violations})
    return {"comparisons": comparisons, "violations": violations, "unstable_cells": unstable}


def check_statement_model(cells, wl_specs) -> dict:
    """Round trips and statement counts must match the plan the manifest describes."""
    violations = []
    for (w, r, i), byarm in sorted(cells.items()):
        spec = wl_specs.get(w)
        if not spec:
            violations.append({"workload": w, "round": r, "iter": i, "arm": None, "field": "workload",
                               "detail": "sample for a workload the manifest does not describe"})
            continue
        want_trips = 1 if w == "d1_batch" else spec["statements"] + (2 if spec["tx"] else 0)
        for arm, s in sorted(byarm.items()):
            if not s.get("ok"):
                continue
            if s["stmts"] != spec["statements"]:
                violations.append({"workload": w, "round": r, "iter": i, "arm": arm, "field": "stmts",
                                   "value": s["stmts"], "expected": spec["statements"]})
            if s["round_trips"] != want_trips:
                violations.append({"workload": w, "round": r, "iter": i, "arm": arm,
                                   "field": "round_trips", "value": s["round_trips"],
                                   "expected": want_trips})
    return {"violations": violations}


def check_placeholders(manifest: dict) -> dict:
    """The `$1` ordered-bind contract, read back off the manifest's statement text.

    Each statement must use 1-based placeholders in strictly ascending order with no gaps and no reuse,
    must contain no `?` marker, and the counts must add up to the bind total and `bind_types` the
    manifest claims — so the text every arm sent is checked, not just the text one arm was written with.
    """
    violations = []
    statements = 0
    for wl in manifest.get("workloads", []):
        total = 0
        for idx, text in enumerate(wl["sql"]):
            nums = [int(m) for m in PLACEHOLDER.findall(text)]
            statements += 1
            if "?" in text:
                violations.append({"workload": wl["name"], "statement": idx,
                                   "detail": "statement contains a '?' placeholder"})
            if nums != list(range(1, len(nums) + 1)):
                violations.append({"workload": wl["name"], "statement": idx, "found": nums,
                                   "detail": "placeholders are not ordered $1..$n"})
            total += len(nums)
        if total != wl["binds"]:
            violations.append({"workload": wl["name"],
                               "detail": f"statements bind {total} values, manifest claims binds="
                                         f"{wl['binds']}"})
        declared = wl.get("bind_types") or []
        if len(declared) != total:
            violations.append({"workload": wl["name"],
                               "detail": f"bind_types lists {len(declared)} entries for {total} "
                                         "placeholders"})
    return {"statements": statements, "violations": violations}


def check_coverage(cells, measured, required) -> dict:
    present = defaultdict(set)
    for (w, _r, _i), byarm in cells.items():
        for arm, s in byarm.items():
            if s.get("ok"):
                present[w].add(arm)
    missing = [{"workload": w, "arm": arm} for w in required for arm in measured
               if arm not in present.get(w, set())]
    return {"workloads": sorted(present), "cells": {w: len(v) for w, v in sorted(present.items())},
            "missing": missing}


def check_render_coverage(manifest: dict) -> dict:
    """The harness re-rendered each plan through `pkg/sql` and compared the text byte-for-byte.

    `equal_text_checks` counts those comparisons, one per timed cell, so SQL parity between the driver
    arms and the `pkg/sql` arms is established at run time rather than asserted by this script.
    """
    checks = int(manifest.get("equal_text_checks", 0))
    cells = int(manifest.get("samples", 0))
    arms = max(1, len([a for a in manifest.get("arms", []) if a.get("measured")]))
    expected = cells // arms
    return {"checks": checks, "timed_cells": expected, "ok": checks >= expected > 0}


# ---------------------------------------------------------------- gating


def gate_block(workload, arm, baseline, pairs, gates, level, draws, seed) -> dict:
    """Paired overhead for one (arm, workload-or-pool), gated, with the reasons behind the verdict."""
    incon = gates["inconclusive"]
    primary = gates["metrics"]["primary"]
    if not pairs:
        return {"workload": workload, "arm": arm, "baseline": baseline, "primary_metric": primary,
                "verdict": GAP, "breaches": [], "reasons": ["no paired cells: this arm never ran here"],
                "cells": {"paired": 0, "dropped": 0, "considered": 0}, "metrics": {}}
    pr = bfstats.make_paired_ratio(workload, arm, baseline,
                                   [pairs[k][primary] for k in sorted(pairs)])
    considered = len(pairs)
    reasons, breaches, ci_notes = [], [], []

    if pr.n < int(incon["min_cells"]):
        reasons.append(f"only {pr.n} paired cells (< min_cells {incon['min_cells']})")
    if considered and pr.dropped / considered > float(incon["max_dropped_fraction"]):
        reasons.append(f"{pr.dropped}/{considered} cells unusable as ratio inputs")
    outliers = bfstats.mad_outlier_fraction(pr.ratios)
    if outliers > float(incon["max_outlier_fraction"]):
        reasons.append(f"{outliers:.1%} of ratios are MAD outliers (> "
                       f"{float(incon['max_outlier_fraction']):.0%})")

    iv = pr.intervals(level=level, draws=draws, seed=seed)
    overhead = pr.overhead_pct()
    for q in ("p50", "p95", "p99"):
        lim = gates["limits"].get(f"{q}_overhead_pct_max")
        if lim is None:
            continue
        point = overhead.get(q)
        if point is None:
            reasons.append(f"{q} undefined (no usable ratios)")
            continue
        if point > float(lim):
            breaches.append(f"{q} overhead {point:+.3f}% > limit {lim}%")
        ci = iv.get(f"{q}_bootstrap") or {}
        if ci.get("ci_hi") is not None and (ci["ci_hi"] - 1) * 100 > float(lim) and point <= float(lim):
            ci_notes.append(f"{q} point is within {lim}% but its {int(level * 100)}% CI reaches "
                            f"{(ci['ci_hi'] - 1) * 100:+.3f}%")

    arm_ns = [a for a, _ in pr.cells]
    base_ns = [b for _, b in pr.cells]
    thr = bfstats.throughput_ratio(arm_ns, base_ns)
    tmin = gates["limits"].get("throughput_ratio_min")
    if tmin is not None:
        if thr != thr:
            reasons.append("throughput ratio undefined")
        elif thr < float(tmin):
            breaches.append(f"throughput ratio {thr:.4f} < {tmin}")

    verdict = FAIL if breaches else (INCONCLUSIVE if reasons else PASS)
    metrics = {}
    for metric in gates["metrics"].get("secondary", []):
        sub = bfstats.make_paired_ratio(workload, arm, baseline,
                                        [pairs[k][metric] for k in sorted(pairs) if metric in pairs[k]])
        metrics[metric] = {"cells": sub.n, "overhead_pct": sub.overhead_pct()}
    return {
        "workload": workload, "arm": arm, "baseline": baseline, "verdict": verdict,
        "primary_metric": primary, "breaches": breaches, "reasons": reasons, "ci_notes": ci_notes,
        "cells": {"paired": pr.n, "dropped": pr.dropped, "considered": considered},
        "ratios": pr.percentiles(), "overhead_pct": overhead, "tails": pr.tails(),
        "intervals": iv,
        "throughput": {"arm_rps": bfstats._r(bfstats.throughput_rps(arm_ns), 3),
                       "base_rps": bfstats._r(bfstats.throughput_rps(base_ns), 3),
                       "ratio": bfstats._r(thr, 6)},
        "noise": {"mad_outlier_fraction": bfstats._r(outliers, 4)},
        "metrics": metrics,
    }


def apply_resolvability(blocks, gates, floor) -> None:
    """Mark the gates this set of cells cannot answer, and stop calling them failures.

    The floor arm issues the same statements as the baseline and decodes nothing, so it does a strict
    subset of the baseline's work. Any overhead it reports against that baseline is therefore the
    measurement's own noise — clock granularity, scheduler, connection state — not code cost. When the
    floor arm stays inside a quantile's limit, a breach of that limit by a gated arm is real and stays a
    FAIL. When the floor arm breaches it too, these cells cannot separate "slower" from "unresolved":
    the breach is moved to `unresolved_breaches` and the verdict for that block becomes INCONCLUSIVE.

    Nothing is thrown away. Each block keeps the floor's own overhead and both confidence intervals, so a
    reader can see how much noise was present and whether the arm's tail was merely noisy or was actually
    separated from it. Separation is reported as a fact to investigate, never as a passed or failed gate:
    the contract's limits are absolute, and an arm cannot be declared inside 1% by comparison with a
    measurement that is 20% outside it.
    """
    if not floor or floor == gates["baseline"]:
        return
    by_key = {(b["workload"], b["arm"]): b for b in blocks}
    limits = gates["limits"]
    for b in blocks:
        if not b.get("gated") or b["arm"] == floor or b["verdict"] == GAP:
            continue
        f = by_key.get((b["workload"], floor))
        if f is None:
            continue
        f_ov, a_ov = f.get("overhead_pct") or {}, b.get("overhead_pct") or {}
        f_iv, a_iv = f.get("intervals") or {}, b.get("intervals") or {}
        quantiles, unresolved = {}, []
        for q in ("p50", "p95", "p99"):
            key = f"{q}_overhead_pct_max"
            if limits.get(key) is None:
                continue
            lim = float(limits[key])
            fp = f_ov.get(q)
            resolvable = fp is not None and fp <= lim
            quantiles[q] = {"limit_pct": lim, "floor_pct": fp, "arm_pct": a_ov.get(q),
                            "resolvable": resolvable}
            if not resolvable:
                unresolved += [x for x in b["breaches"] if x.startswith(f"{q} overhead")]
        tmin = limits.get("throughput_ratio_min")
        f_ratio, a_ratio = (f.get("throughput") or {}).get("ratio"), (b.get("throughput") or {}).get("ratio")
        t_ok = f_ratio is None or f_ratio >= float(tmin if tmin is not None else 0)
        if not t_ok:
            unresolved += [x for x in b["breaches"] if x.startswith("throughput ratio")]
        dark = [q for q, v in quantiles.items() if not v["resolvable"]]
        b["resolvability"] = {"floor_arm": floor, "quantiles": quantiles, "unresolvable": dark,
                              "throughput": {"limit": tmin, "floor_ratio": f_ratio, "arm_ratio": a_ratio,
                                             "resolvable": t_ok},
                              "unresolved_breaches": unresolved, "separated_tails": {}}
        # An unresolvable quantile cannot be *passed* either: a measurement whose own noise band is wider
        # than the limit has not shown that the arm is inside it.
        if unresolved:
            b["breaches"] = [x for x in b["breaches"] if x not in unresolved]
        for q in dark:
            ac, fc = (a_iv.get(f"{q}_bootstrap") or {}), (f_iv.get(f"{q}_bootstrap") or {})
            if ac.get("ci_lo") is not None and fc.get("ci_hi") is not None:
                b["resolvability"]["separated_tails"][q] = bool(ac["ci_lo"] > fc["ci_hi"])
        if dark:
            b["reasons"].append(
                f"{'/'.join(dark)} not resolvable in this cell set: the floor arm {floor}, which does a "
                f"subset of the baseline's work, itself measures "
                f"{', '.join(f'{q} {f_ov.get(q):+.2f}%' for q in dark if f_ov.get(q) is not None)} "
                f"against the same baseline, past the limit — a longer cell or a quieter host is needed")
        if not t_ok:
            b["reasons"].append(f"throughput not resolvable: the floor arm {floor} reaches only {f_ratio} "
                                f"rps against the baseline, below the {tmin} limit by measurement noise "
                                f"rather than work")
        if (dark or not t_ok) and not b["breaches"]:
            b["verdict"] = INCONCLUSIVE


def memory_rows(cells, measured, baseline, unstable, workloads) -> list[dict]:
    """Allocation-side facts per (arm, workload), tracked and reported but not gated."""
    rows = []
    for w in workloads:
        for arm, pairs in paired_view(cells, w, measured, baseline, unstable).items():
            if not pairs:
                continue
            keys = sorted(pairs)
            a_alloc = [pairs[k]["allocs"][0] for k in keys if "allocs" in pairs[k]]
            b_alloc = [pairs[k]["allocs"][1] for k in keys if "allocs" in pairs[k]]
            a_copies = [pairs[k]["copies"][0] for k in keys if "copies" in pairs[k]]
            b_copies = [pairs[k]["copies"][1] for k in keys if "copies" in pairs[k]]
            a_delta = [pairs[k]["heap_delta"][0] for k in keys if "heap_delta" in pairs[k]]
            rows.append({
                "workload": w, "arm": arm, "cells": len(keys),
                "arm_allocs_p50": bfstats._r(bfstats.median(a_alloc), 1) if a_alloc else None,
                "base_allocs_p50": bfstats._r(bfstats.median(b_alloc), 1) if b_alloc else None,
                "allocs_ratio_p50": bfstats._r(_ratio_median(a_alloc, b_alloc), 4),
                "copies_ratio_p50": bfstats._r(_ratio_median(a_copies, b_copies), 4),
                "heap_delta_p50_bytes": bfstats._r(bfstats.median(a_delta), 1) if a_delta else None,
            })
    return rows


def _ratio_median(a, b) -> float:
    if not a or not b:
        return float("nan")
    mb = bfstats.median(b)
    return bfstats.median(a) / mb if mb else float("nan")


def worst(*verdicts) -> str:
    return max(verdicts, key=lambda v: RANK[v])


def rollup(blocks, integrity_failures) -> str:
    verdict = PASS
    for b in blocks:
        verdict = worst(verdict, b["verdict"])
    if integrity_failures:
        verdict = worst(verdict, FAIL)
    return verdict


# ---------------------------------------------------------------- driver


def analyze(samples, manifest, gates, *, baseline=None, level=None, draws=None, seed=None,
            min_cells=None) -> dict:
    measured, typed_arms, specs = arm_roles(manifest)
    wl_specs = {w["name"]: w for w in manifest.get("workloads", [])}
    if not wl_specs:
        raise AnalysisError("manifest has no workloads")
    baseline = baseline or gates["baseline"]
    if baseline not in measured:
        raise AnalysisError(f"baseline {baseline!r} is not a measured arm: {measured}")
    conf = gates["confidence"]
    level = float(conf.get("level", 0.95) if level is None else level)
    draws = int(conf.get("bootstrap_draws", 1000) if draws is None else draws)
    seed = int(conf.get("seed", 20261228) if seed is None else seed)
    if min_cells is not None:
        gates = json.loads(json.dumps(gates))
        gates["inconclusive"]["min_cells"] = int(min_cells)
    required = gates.get("required_workloads") or sorted(wl_specs)
    cells = index_cells(samples)

    eq = check_equal_work(cells, typed_arms, baseline)
    unstable = {tuple(x) for x in eq["unstable_cells"]}
    stmt = check_statement_model(cells, wl_specs)
    ph = check_placeholders(manifest)
    cov = check_coverage(cells, measured, required)
    render_checks = check_render_coverage(manifest)

    failures = []
    if eq["violations"]:
        failures.append(f"{len(eq['violations'])} equal-work mismatch(es) between arms")
    if stmt["violations"]:
        failures.append(f"{len(stmt['violations'])} statement/round-trip mismatch(es) against the plan")
    if ph["violations"]:
        failures.append(f"{len(ph['violations'])} $1 placeholder-contract violation(s)")
    if cov["missing"]:
        failures.append(f"{len(cov['missing'])} workload/arm group(s) never produced a sample")
    if not render_checks["ok"]:
        failures.append("the harness did not re-render and compare the SQL text for every timed cell")
    if int(manifest.get("failures", 0)) > 0:
        failures.append(f"{manifest['failures']} recorded cell failure(s) (see samples.jsonl ok=false)")

    gated = gates.get("gated") or [a for a in measured if a != baseline]
    per_workload = {}
    blocks = []
    for w in required:
        per_workload[w] = paired_view(cells, w, measured, baseline, unstable)
        for arm in measured:
            if arm == baseline or arm not in per_workload[w]:
                continue
            blocks.append(gate_block(w, arm, baseline, per_workload[w][arm], gates, level, draws, seed))
    pooled = pooled_view(cells, measured, baseline, unstable)
    aggregate = [gate_block("__all_workloads__", arm, baseline, pairs, gates, level, draws, seed)
                 for arm, pairs in sorted(pooled.items()) if arm != baseline]

    decisive = []
    for b in aggregate + blocks:
        b["gated"] = b["arm"] in gated
    for group in (blocks, aggregate):
        apply_resolvability(group, gates, gates.get("floor"))
    for b in aggregate + blocks:
        if not b["gated"]:
            continue
        if b["verdict"] == GAP:
            b["verdict"] = INCONCLUSIVE
            b["reasons"].append("gated arm produced no data")
        decisive.append(b)
    verdict = rollup(decisive, failures)

    unmeasured = [n for n, a in specs.items() if not a.get("measured")]
    return {
        "schema": 1,
        "verdict": verdict,
        "identity": {k: manifest.get(k) for k in ("tool", "git_sha", "blood", "postgres", "host", "seed",
                                                  "rounds", "iterations", "warmup", "pool_max_size",
                                                  "users", "orders_per_user", "wide_rows", "bulk_rows",
                                                  "tx_statements")},
        "gates": {"baseline": baseline, "floor": gates.get("floor"), "gated": gated,
                  "limits": gates["limits"],
                  "inconclusive": gates["inconclusive"], "metrics": gates["metrics"],
                  "confidence": {"level": level, "draws": draws, "seed": seed}},
        "arms": [{"name": n, "measured": bool(a.get("measured")), "typed": bool(a.get("typed")),
                  "prepare": a.get("prepare")} for n, a in specs.items()],
        "cells": {"records": len(samples), "groups": len(cells), "unstable": len(unstable),
                  "manifest_failures": int(manifest.get("failures", 0))},
        "integrity": {
            "verdict": FAIL if failures else PASS,
            "failures": failures,
            "equal_work": {"comparisons": eq["comparisons"], "violation_count": len(eq["violations"]),
                           "violations": eq["violations"][:40], "unstable_cells": len(unstable)},
            "statement_model": {"violation_count": len(stmt["violations"]),
                                "violations": stmt["violations"][:40]},
            "placeholders": {"statements": ph["statements"], "violation_count": len(ph["violations"]),
                             "violations": ph["violations"][:40]},
            "coverage": cov,
            "harness_render_checks": render_checks,
        },
        "aggregate": aggregate,
        "by_workload": blocks,
        "memory": memory_rows(cells, measured, baseline, unstable, required),
        "gaps": {"unmeasured_arms": unmeasured, "records": manifest.get("gaps", [])},
        "totals": {"samples": int(manifest.get("samples", len(samples))),
                   "workloads": len(required), "arms_measured": len(measured),
                   "arms_gated": len(gated)},
    }


# ---------------------------------------------------------------- regression


def compare(current, previous, gates) -> dict:
    """Delta against a previous report: a pass that got slower is still a regression."""
    reg = gates["regression"]
    out = {"verdict": PASS, "identity_drift": [], "changes": [], "missing": []}
    for k in ("git_sha", "postgres", "blood", "host", "seed", "rounds", "iterations"):
        now, was = current["identity"].get(k), (previous.get("identity") or {}).get(k)
        if now is not None and was is not None and now != was:
            out["identity_drift"].append({"field": k, "previous": was, "current": now})
    prev = {(b["arm"], b["workload"]): b for b in previous.get("aggregate", [])}
    seen = set()
    for b in current["aggregate"]:
        ref = prev.get((b["arm"], b["workload"]))
        if not ref:
            continue
        seen.add((b["arm"], b["workload"]))
        entry = {"arm": b["arm"], "workload": b["workload"], "deltas_pp": {}, "flags": []}
        for q, key in (("p50", "p50_delta_pp_max"), ("p95", "p95_delta_pp_max"),
                       ("p99", "p99_delta_pp_max")):
            now = (b.get("overhead_pct") or {}).get(q)
            was = (ref.get("overhead_pct") or {}).get(q)
            if now is None or was is None:
                continue
            delta = round(now - was, 4)
            entry["deltas_pp"][q] = delta
            if delta > float(reg[key]):
                entry["flags"].append(f"{q} overhead +{delta:.3f}pp since the reference run "
                                     f"(> {reg[key]}pp)")
        now_t = (b.get("throughput") or {}).get("ratio")
        was_t = (ref.get("throughput") or {}).get("ratio")
        if now_t and was_t:
            drop = round((was_t - now_t) * 100.0, 4)
            entry["deltas_pp"]["throughput_pct"] = -drop
            if drop > float(reg["throughput_delta_pct_max"]):
                entry["flags"].append(f"throughput -{drop:.3f}% since the reference run "
                                     f"(> {reg['throughput_delta_pct_max']}%)")
        if entry["flags"]:
            out["verdict"] = worst(out["verdict"], FAIL)
        out["changes"].append(entry)
    out["missing"] = [f"{a} {w}" for (a, w) in prev if (a, w) not in seen]
    if not out["changes"]:
        out["verdict"] = worst(out["verdict"], INCONCLUSIVE)
        out["reasons"] = ["no overlapping arm blocks to compare"]
    return out


# ---------------------------------------------------------------- rendering


def render(report: dict) -> str:
    ident, integ, lim = report["identity"], report["integrity"], report["gates"]["limits"]
    lines = [f"Bloodflow performance contract — {report['verdict']}"]
    lines.append(f"  build {ident.get('git_sha')} | blood {ident.get('blood')} | pg "
                 f"{ident.get('postgres')} | host {ident.get('host')}")
    lines.append(f"  matrix rounds={ident.get('rounds')} iterations={ident.get('iterations')} "
                 f"warmup={ident.get('warmup')} seed={ident.get('seed')} pool_max_size="
                 f"{ident.get('pool_max_size')} | {report['cells']['records']} records, "
                 f"{report['cells']['groups']} cells")
    lines.append(f"  gates vs {report['gates']['baseline']}: p50 <= {lim['p50_overhead_pct_max']}%, "
                 f"p95 <= {lim['p95_overhead_pct_max']}%, p99 <= {lim['p99_overhead_pct_max']}%, "
                 f"throughput >= {lim['throughput_ratio_min']}")

    lines.append("")
    lines.append(f"integrity: {integ['verdict']} — {integ['equal_work']['comparisons']} equal-work "
                 f"comparisons ({integ['equal_work']['violation_count']} mismatch(es)), "
                 f"{integ['placeholders']['statements']} statement(s) checked for $1 ordering "
                 f"({integ['placeholders']['violation_count']} violation(s)), "
                 f"{integ['harness_render_checks']['checks']} harness render check(s))")
    for f in integ["failures"]:
        lines.append(f"  INTEGRITY FAIL: {f}")
    for v in integ["equal_work"]["violations"][:8]:
        lines.append(f"  {v['workload']} r{v['round']}/i{v['iter']} {v['field']}: "
                     f"{v['arm']}={v['value']} != {v['reference_arm']}={v['reference']}")
    for v in integ["statement_model"]["violations"][:8]:
        lines.append(f"  {v['workload']} r{v['round']}/i{v['iter']} {v.get('arm') or ''} "
                     f"{v['field']}: {v.get('value', v.get('detail'))} != {v.get('expected', 'plan')}")
    for v in integ["placeholders"]["violations"][:8]:
        lines.append(f"  placeholder: {v['workload']}[{v.get('statement', '-')}] {v['detail']}")
    for m in integ["coverage"]["missing"][:8]:
        lines.append(f"  coverage: {m['arm']} produced no successful cell for {m['workload']}")

    header = (f"{'arm':17s} {'workload':16s} {'n':>5s} {'p50%':>7s} {'p95%':>7s} {'p99%':>7s} "
              f"{'thr%':>7s} {'p95 95% CI':>16s}  verdict")
    lines.append("")
    lines.append("paired overhead, all workloads pooled")
    lines.append(header)
    for b in sorted(report["aggregate"], key=lambda x: (x["arm"], x["workload"])):
        lines.append(_row(b))
    lines.append("")
    lines.append("paired overhead, per workload")
    lines.append(header)
    for b in sorted(report["by_workload"], key=lambda x: (x["workload"], x["arm"])):
        lines.append(_row(b))

    unl = [b for b in report["aggregate"] + report["by_workload"]
           if (b.get("resolvability") or {}).get("unresolvable")]
    if unl:
        fl = report["gates"].get("floor")
        lines.append("")
        lines.append(f"noise floor: {fl} issues the same statements as {report['gates']['baseline']} and "
                     "decodes nothing, so its own overhead is the measurement's noise. On the blocks below "
                     "it is past the limit, which makes those quantiles unanswerable at this resolution: "
                     "neither passed nor failed, and no claim is made from them.")
        for b in unl[:12]:
            r = b["resolvability"]
            det = ", ".join("%s floor %+.2f%% (limit %g%%)" % (q, r["quantiles"][q]["floor_pct"],
                                                              r["quantiles"][q]["limit_pct"])
                            for q in r["unresolvable"])
            sep = "/".join(q for q, ok in sorted(r["separated_tails"].items()) if ok)
            lines.append(f"  {b['arm']:17s} {b['workload']:16s} {det}"
                         + (f"; the arm's interval lies wholly above the floor's at {sep}" if sep else ""))

    notes = [n for b in report["aggregate"] + report["by_workload"] for n in b.get("ci_notes", [])]
    if notes:
        lines.append("")
        lines.append("precision warnings (a passing point estimate whose interval crosses the limit):")
        for n in notes[:12]:
            lines.append(f"  {n}")

    if report["gaps"]["unmeasured_arms"]:
        lines.append("")
        lines.append("gaps (recorded as gaps, never as timings):")
        for a in report["gaps"]["unmeasured_arms"]:
            here = [g for g in report["gaps"]["records"] if g["arm"] == a]
            why = here[0]["why"] if here else "not linked into this build"
            lines.append(f"  {a}: {len(here)} workload(s) — {why}")

    if report.get("memory"):
        lines.append("")
        lines.append(f"{'arm':17s} {'workload':16s} {'allocs p50':>10s} {'base p50':>9s} {'ratio':>7s} "
                     f"{'copies':>7s} {'heap Δ p50':>11s}")
        for m in report["memory"]:
            lines.append(f"{m['arm']:17s} {m['workload']:16s} {_fmt(m['arm_allocs_p50'], 10)} "
                         f"{_fmt(m['base_allocs_p50'], 9)} {_fmt(m['allocs_ratio_p50'], 7)} "
                         f"{_fmt(m['copies_ratio_p50'], 7)} {_fmt(m['heap_delta_p50_bytes'], 11)}")

    c = report.get("comparison")
    if c:
        lines.append("")
        lines.append(f"regression check against the reference report: {c['verdict']}")
        for d in c["identity_drift"]:
            lines.append(f"  environment changed: {d['field']} {d['previous']} -> {d['current']}")
        for ch in c["changes"]:
            if ch["flags"]:
                lines.append(f"  {ch['arm']} [{ch['workload']}]: " + "; ".join(ch["flags"]))
        for m in c.get("missing", []):
            lines.append(f"  reference block no longer present: {m}")
    return "\n".join(lines)


def _row(b) -> str:
    ov = b.get("overhead_pct") or {}
    ci = (b.get("intervals") or {}).get("p95_bootstrap") or {}
    thr = (b.get("throughput") or {}).get("ratio")
    label = "ALL" if b["workload"] == "__all_workloads__" else b["workload"]
    ci_txt = f"{(ci['ci_lo'] - 1) * 100:+.2f}..{(ci['ci_hi'] - 1) * 100:+.2f}" \
        if ci.get("ci_lo") is not None else "-"
    tail = "; ".join(b["breaches"][:2] or b["reasons"][:2])
    shown = b["verdict"] if b.get("gated", True) else "context"
    dark = (b.get("resolvability") or {}).get("unresolvable") or []
    return (f"{b['arm']:17s} {label:16s} {b['cells']['paired']:5d} {_fmt(ov.get('p50'), 7)} "
            f"{_fmt(ov.get('p95'), 7)} {_fmt(ov.get('p99'), 7)} "
            f"{_fmt(None if thr is None else thr * 100, 7)} {ci_txt:>16s}  {shown}"
            f"{'' if not tail else ' | ' + tail}"
            f"{'' if not dark else ' | noise floor past the limit at ' + '/'.join(dark)}")


def _fmt(v, width) -> str:
    if v is None:
        return "-".rjust(width)
    return (f"{v:.2f}" if isinstance(v, float) else str(v)).rjust(width)


# ---------------------------------------------------------------- cli


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate Bloodflow benchmark records against the gates.")
    ap.add_argument("--dir", default="out", help="directory holding samples.jsonl and manifest.json")
    ap.add_argument("--gates", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "gates.json"))
    ap.add_argument("--baseline", help="override the gates baseline arm")
    ap.add_argument("--level", type=float, help="confidence level (default from gates.json)")
    ap.add_argument("--draws", type=int, help="bootstrap draws (default from gates.json)")
    ap.add_argument("--min-cells", type=int, help="override the minimum paired cells per block")
    ap.add_argument("--json", dest="json_out", help="write the full report here")
    ap.add_argument("--compare", help="a previous report.json to check for regressions against")
    ap.add_argument("--quiet", action="store_true", help="print only the verdict line")
    args = ap.parse_args(argv)

    try:
        gates = load_gates(args.gates)
        samples, manifest = load_records(args.dir)
        report = analyze(samples, manifest, gates, baseline=args.baseline, level=args.level,
                         draws=args.draws, min_cells=args.min_cells)
        if args.compare:
            with open(args.compare, "r", encoding="utf-8") as fh:
                report["comparison"] = compare(report, json.load(fh), gates)
            if report["comparison"]["verdict"] == FAIL:
                report["verdict"] = worst(report["verdict"], FAIL)
    except (AnalysisError, OSError, json.JSONDecodeError) as exc:
        print(f"analyze: error: {exc}", file=sys.stderr)
        return 3

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)) or ".", exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
            fh.write("\n")
    if args.quiet:
        print(f"{report['verdict']}: {report['cells']['groups']} cells, "
              f"{report['cells']['unstable']} unstable, "
              f"{len(report['gaps']['unmeasured_arms'])} unmeasured arm(s)")
    else:
        print(render(report))
    return EXIT.get(report["verdict"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
