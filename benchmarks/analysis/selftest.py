#!/usr/bin/env python3
"""Prove the confidence gates fire, on data that is known to be good and known to be bad.

A gate that never fails is decoration. Each case below feeds `analyze.analyze` — the same entry point the
CLI uses — a synthetic record set built the way the Blood runner builds it (one cell per (round,
iteration), every arm present, equal work unless the case says otherwise), and asserts the verdict and the
reason. Cases cover each limit individually, each inconclusive rule, every integrity check, the gap path
for an unmeasured arm, the gate knobs, the statistics primitives themselves, and the regression comparison.

Run: `python3 analysis/selftest.py [--dir out]` — exits non-zero if any expectation fails.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze  # noqa: E402
import bfstats  # noqa: E402

BASE_NS = 100_000                            # a local round trip, in the ballpark of the measured arms
OK_NS = int(BASE_NS * 1.001)                 # inside every gate: +0.1% overhead
GATES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gates.json")
VERDICTS = set(analyze.RANK)
ARMS = ("pg_raw", "pg_raw_typed", "sql_pg_text", "sql_pg_prepared")

FAILURES: list[str] = []
PASSED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILURES.append(f"{name} — {detail}")
        print(f"  FAIL {name} — {detail}")


# ---------------------------------------------------------------- fixtures


def sample(workload="select_1", arm="pg_raw_typed", r=0, i=0, *, statements=1, tx=False, ok=True,
           total_ns=OK_NS, exec_ns=BASE_NS, build_ns=1_000, rows=1, checksum=7, bytes_=32,
           allocs=80, copies=12, heap_delta=32_000, **over):
    trips = 1 if workload == "d1_batch" else statements + (2 if tx else 0)
    s = {"round": r, "iter": i, "workload": workload, "arm": arm, "build_ns": build_ns,
         "exec_ns": exec_ns, "total_ns": total_ns, "allocs": allocs, "heap_delta": heap_delta,
         "copies": copies, "heap_live": 4_000_000, "stmts": statements, "rows": rows, "changes": 1,
         "checksum": checksum, "bytes": bytes_, "round_trips": trips, "ok": ok,
         "kind": "ok" if ok else "driver", "why": "ok" if ok else "boom"}
    s.update(over)
    return s


def manifest(workloads=("select_1",), arms=None, gaps=None, *, cells=60, failures=0,
             equal_text_checks=None, sql=None, binds=None, **over):
    wl = []
    for name in workloads:
        stmts = 5 if name in ("tx5", "d1_batch") else (2 if name in ("nested", "jsonb") else 1)
        nbinds = 0 if name in ("select_1", "d1_batch", "tx5") else 1
        text = ("SELECT 1 AS v" if nbinds == 0
                else "SELECT id, name, score, active FROM bf_user WHERE id = $1")
        wl.append({"name": name, "statements": stmts, "tx": name == "tx5", "binds": nbinds,
                   "shapes": ["count"] * stmts, "sql": [text] * stmts,
                   "bind_types": ["int8"] * nbinds})
    if sql is not None:
        for w in wl:
            w["sql"] = sql
            if binds is None:
                w["binds"] = sum(len(analyze.PLACEHOLDER.findall(t)) for t in sql)
    if binds is not None:
        for w in wl:
            w["binds"] = binds
    for w in wl:
        w["bind_types"] = ["int8"] * w["binds"]
    arms = arms or [
        {"name": "pg_raw", "measured": True, "typed": False, "prepare": "none"},
        {"name": "pg_raw_typed", "measured": True, "typed": True, "prepare": "none"},
        {"name": "sql_pg_text", "measured": True, "typed": True, "prepare": "never"},
        {"name": "sql_pg_prepared", "measured": True, "typed": True, "prepare": "always"},
        {"name": "bf_postgres", "measured": False, "typed": True, "prepare": "n/a"},
    ]
    man = {"tool": "bf_bench", "git_sha": "selftest", "blood": "blood 0.0.25", "postgres": "19.0",
           "host": "selftest", "rounds": 1, "iterations": cells, "warmup": 0, "seed": 1,
           "users": 1000, "orders_per_user": 5, "wide_rows": 1000, "bulk_rows": 100,
           "tx_statements": 5, "pool_max_size": 1, "arms": arms, "workloads": wl,
           "gaps": gaps if gaps is not None else [
               {"arm": "bf_postgres", "workload": w, "stage": "structural",
                "kind": "adapter_unavailable", "why": "bf_postgres (scope 7) is not in this build"}
               for w in workloads],
           "samples": cells * 4, "failures": failures,
           "equal_text_checks": cells if equal_text_checks is None else equal_text_checks,
           "rss_start": 2_277_376, "rss_end": 4_325_376, "peak_rss": 4_325_376, "wall_ns": 1,
           "heap_allocs_end": 1, "buffer_copies_end": 1}
    man.update(over)
    return man


def grid(arm_values, workload="select_1", statements=1, tx=False, arm="sql_pg_text", others=None):
    """Cells for all four measured arms; `arm` gets `arm_values`, the rest get plausible constants.

    The floor arm (`pg_raw`) does not decode, so it records no checksum and fewer bytes — the analysis
    must not compare those against the typed arms.
    """
    n = len(arm_values)
    values = {"pg_raw": [BASE_NS] * n, "pg_raw_typed": [BASE_NS] * n, "sql_pg_text": [BASE_NS] * n,
              "sql_pg_prepared": [BASE_NS] * n}
    values[arm] = list(arm_values)
    for other, vals in (others or {}).items():
        values[other] = list(vals)
    out = []
    for a in ARMS:
        extra = {"checksum": 0, "bytes_": 1} if a == "pg_raw" else {}
        out += [sample(workload, a, 0, i, total_ns=v, exec_ns=v, statements=statements, tx=tx, **extra)
                for i, v in enumerate(values[a])]
    return out


def load_gates():
    gates = analyze.load_gates(GATES_PATH)
    # Synthetic records simulate the earlier four-arm build, including a missing adapter.
    gates["gated"] = ["sql_pg_text", "sql_pg_prepared"]
    gates["context"] = ["pg_raw"]
    return gates


def report_for(arm_values, man=None, gates=None, workload="select_1", statements=1, tx=False,
               arm="sql_pg_text", full_matrix=False, others=None, **kw):
    """Analyze one arm's cell values against a fixture where every other arm is unremarkable."""
    gates = copy.deepcopy(gates or load_gates())
    man = man or manifest(workloads=(workload,), cells=len(arm_values))
    if not full_matrix:
        gates["required_workloads"] = [w["name"] for w in man["workloads"]]
    samples = grid(arm_values, workload=workload, statements=statements, tx=tx, arm=arm, others=others)
    return analyze.analyze(samples, man, gates, **kw)


def block(rep, arm, workload="__all_workloads__"):
    for b in rep["aggregate"] + rep["by_workload"]:
        if b["arm"] == arm and b["workload"] == workload:
            return b
    raise AssertionError(f"no block for {arm}/{workload}: "
                         f"{[(b['arm'], b['workload']) for b in rep['aggregate']]}")


# ---------------------------------------------------------------- gate limits


def case_identical_work_passes():
    rep = report_for([OK_NS] * 60)
    b = block(rep, "sql_pg_text")
    check("work inside every limit passes", b["verdict"] == analyze.PASS,
          json.dumps({"v": b["verdict"], "breaches": b["breaches"], "reasons": b["reasons"]}))
    check("the overhead is reported, not hidden", 0 < b["overhead_pct"]["p50"] < 0.5,
          json.dumps(b["overhead_pct"]))
    check("the run verdict follows the blocks", rep["verdict"] == analyze.PASS, rep["verdict"])
    check("the unmeasured seam is listed as a gap",
          rep["gaps"]["unmeasured_arms"] == ["bf_postgres"], str(rep["gaps"]["unmeasured_arms"]))
    check("no timing is invented for the gap arm",
          all(b["arm"] != "bf_postgres" for b in rep["aggregate"] + rep["by_workload"]), "timed gap")


def case_p50_breach():
    b = block(report_for([int(BASE_NS * 1.008)] * 60), "sql_pg_text")
    check("p50 above 0.5% fails the p50 gate", any("p50" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("p50 is the only limit a uniform +0.8% breaches", b["breaches"] and
          not any(x.startswith(("p95", "p99", "throughput")) for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("the breach makes the run fail", b["verdict"] == analyze.FAIL, b["verdict"])


def case_p95_breach():
    vals = [OK_NS] * 60
    for k in range(50, 55):                       # 5 of 60 cells: the 95..99 percentile band
        vals[k] = int(BASE_NS * 1.015)
    b = block(report_for(vals), "sql_pg_text")
    check("a p95 band above 1% fails the p95 gate", any("p95" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("p50 is untouched when only the band moves",
          not any("p50" in x for x in b["breaches"]), json.dumps(b["breaches"]))
    check("p99 stays inside 2%", not any("p99" in x for x in b["breaches"]), json.dumps(b["breaches"]))


def case_p99_breach():
    vals = [OK_NS] * 58 + [int(BASE_NS * 1.05)] * 2   # the top 2 of 60 cells
    b = block(report_for(vals), "sql_pg_text")
    check("a p99 tail above 2% fails the p99 gate", any("p99" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("a tail that short does not reach p95", not any("p95" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))


def case_throughput_breach():
    vals = [OK_NS] * 199 + [OK_NS * 40]
    b = block(report_for(vals), "sql_pg_text")
    check("throughput below 99% of the baseline fails", any("throughput" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("one slow cell does not move p99", not any("p9" in x for x in b["breaches"]),
          json.dumps(b["breaches"]))
    check("a single slow cell is not called noisy", not b["reasons"], json.dumps(b["reasons"]))
    check("the throughput ratio is recorded", b["throughput"]["ratio"] < 0.9,
          json.dumps(b["throughput"]))


def case_ci_crossing_limit_is_a_warning_not_a_breach():
    vals = [OK_NS] * 57 + [int(BASE_NS * 1.012)] * 3   # 3 of 60: inside p95, but the interval sees them
    b = block(report_for(vals), "sql_pg_text")
    check("a passing point whose interval reaches past the limit is still a pass",
          b["verdict"] == analyze.PASS, json.dumps({"v": b["verdict"], "b": b["breaches"]}))
    check("the interval crossing is written down", bool(b["ci_notes"]), json.dumps(b["ci_notes"]))


def case_noise_floor_decides_what_a_gate_can_answer():
    """The floor arm does a subset of the baseline's work, so its overhead is the harness's own noise."""
    dirty = [OK_NS] * 60
    for k in range(50, 55):                       # the floor arm carries a tail the baseline does not
        dirty[k] = int(BASE_NS * 1.06)
    rep = report_for([OK_NS] * 60, others={"pg_raw": dirty})
    f, b = block(rep, "pg_raw"), block(rep, "sql_pg_text")
    check("the floor arm's own tail is measured, not assumed", f["overhead_pct"]["p95"] > 1.0,
          json.dumps(f["overhead_pct"]))
    check("the floor arm is context and gets no resolvability verdict",
          "resolvability" not in f, json.dumps(sorted(f)))
    check("a quantile the harness cannot resolve is not reported as a pass",
          b["verdict"] == analyze.INCONCLUSIVE and not b["breaches"],
          json.dumps({"v": b["verdict"], "b": b["breaches"]}))
    check("the unanswerable quantiles are listed with the floor's numbers",
          b["resolvability"]["unresolvable"] == ["p95", "p99"]
          and b["resolvability"]["quantiles"]["p95"]["floor_pct"] > 1.0,
          json.dumps(b["resolvability"]))
    check("a quantile the floor stays inside is still answerable",
          b["resolvability"]["quantiles"]["p50"]["resolvable"] is True
          and b["resolvability"]["quantiles"]["p95"]["resolvable"] is False,
          json.dumps(b["resolvability"]["quantiles"]))
    check("the reason names the floor arm and says what would resolve it",
          "pg_raw" in b["reasons"][0] and "resolvable" in b["reasons"][0], json.dumps(b["reasons"]))

    rep = report_for([int(BASE_NS * 1.02)] * 60, others={"pg_raw": dirty})
    b = block(rep, "sql_pg_text")
    check("a breach inside the floor's noise is moved, never deleted",
          any(x.startswith("p95") for x in b["resolvability"]["unresolved_breaches"])
          and not any(x.startswith("p95") for x in b["breaches"]),
          json.dumps({"kept": b["breaches"], "moved": b["resolvability"]["unresolved_breaches"]}))
    check("a breach the floor can resolve still fails",
          any(x.startswith("p50") for x in b["breaches"]) and b["verdict"] == analyze.FAIL,
          json.dumps({"v": b["verdict"], "b": b["breaches"]}))

    slow = [OK_NS] * 59 + [OK_NS * 60]            # the floor arm cannot sustain 99% of the baseline's rate
    rep = report_for([OK_NS] * 60, others={"pg_raw": slow})
    b = block(rep, "sql_pg_text")
    check("throughput the floor arm itself misses is not answerable",
          b["resolvability"]["throughput"]["resolvable"] is False
          and b["verdict"] == analyze.INCONCLUSIVE,
          json.dumps({"r": b["resolvability"]["throughput"], "v": b["verdict"]}))

    rep = report_for([int(BASE_NS * 1.015)] * 60)
    b = block(rep, "sql_pg_text")
    check("with a clean floor the same breach is a failure", b["verdict"] == analyze.FAIL
          and b["resolvability"]["unresolvable"] == [],
          json.dumps({"v": b["verdict"], "u": b["resolvability"]["unresolvable"]}))
    check("a clean floor adds no noise-floor section to the report",
          "noise floor" not in analyze.render(rep), analyze.render(rep)[-160:])
    shown = analyze.render(report_for([OK_NS] * 60, others={"pg_raw": dirty}))
    check("the rendered report explains the noise floor instead of hiding it",
          "noise floor" in shown and "unanswerable at this resolution" in shown, shown[-260:])


# ---------------------------------------------------------------- inconclusive rules


def case_insufficient_cells():
    rep = report_for([OK_NS] * 6)
    b = block(rep, "sql_pg_text")
    check("too few paired cells is inconclusive, not a pass", b["verdict"] == analyze.INCONCLUSIVE,
          json.dumps(b["verdict"]))
    check("the reason names the floor", "min_cells" in " ".join(b["reasons"]), json.dumps(b["reasons"]))
    check("inconclusive outranks pass in the rollup", rep["verdict"] == analyze.INCONCLUSIVE,
          rep["verdict"])
    loosened = report_for([OK_NS] * 6, min_cells=4)
    check("the floor is a knob, not a constant",
          block(loosened, "sql_pg_text")["verdict"] == analyze.PASS,
          json.dumps(block(loosened, "sql_pg_text")["reasons"]))


def case_unusable_cells():
    vals = [OK_NS] * 40 + [0] * 40                 # half the arm timings are unusable
    b = block(report_for(vals), "sql_pg_text")
    check("most of the cells unusable is inconclusive", b["verdict"] == analyze.INCONCLUSIVE,
          json.dumps({"v": b["verdict"], "r": b["reasons"]}))
    check("dropped cells are counted, not silently absent", b["cells"]["dropped"] == 40,
          json.dumps(b["cells"]))
    check("the paired count is what remains", b["cells"]["paired"] == 40, json.dumps(b["cells"]))


def case_noisy_environment():
    vals = [int(BASE_NS * (1.001 + (k % 3) * 0.0002)) for k in range(90)] + [int(BASE_NS * 0.5)] * 30
    b = block(report_for(vals), "sql_pg_text")
    check("a wild ratio distribution refuses a verdict", b["verdict"] == analyze.INCONCLUSIVE,
          json.dumps({"v": b["verdict"], "r": b["reasons"], "b": b["breaches"]}))
    check("the MAD probe is what noticed", "MAD" in " ".join(b["reasons"]), json.dumps(b["reasons"]))
    check("the outlier fraction is recorded", b["noise"]["mad_outlier_fraction"] > 0.2,
          json.dumps(b["noise"]))


def case_missing_data_is_not_zero_overhead():
    b = block(report_for([OK_NS] * 60), "sql_pg_text")
    check("a baseline of all-equal cells still has an interval",
          "p95_bootstrap" in b["intervals"] and b["intervals"]["p95_bootstrap"]["method"].startswith(
              "bootstrap"), json.dumps(b["intervals"].get("p95_bootstrap")))


# ---------------------------------------------------------------- integrity


def case_equal_work_violation():
    samples = grid([OK_NS] * 60)
    for s in samples:
        if s["arm"] == "sql_pg_text" and s["iter"] == 3:
            s["rows"] = 2
    rep = analyze.analyze(samples, manifest(cells=60), load_gates())
    check("cross-arm row divergence is an integrity failure",
          rep["integrity"]["verdict"] == analyze.FAIL and rep["integrity"]["equal_work"]["violations"],
          json.dumps(rep["integrity"]["failures"]))
    check("the report says which field diverged",
          rep["integrity"]["equal_work"]["violations"][0]["field"] == "rows",
          json.dumps(rep["integrity"]["equal_work"]["violations"][0]))
    check("a divergent cell is excluded from the ratios, not averaged",
          rep["cells"]["unstable"] == 1, json.dumps(rep["cells"]))
    check("divergent work fails the run", rep["verdict"] == analyze.FAIL, rep["verdict"])


def case_checksum_divergence():
    samples = grid([OK_NS] * 60)
    for s in samples:
        if s["arm"] == "sql_pg_text" and s["iter"] == 5:
            s["checksum"] = 99
    rep = analyze.analyze(samples, manifest(cells=60), load_gates())
    fields = {v["field"] for v in rep["integrity"]["equal_work"]["violations"]}
    check("a decode divergence between typed arms fails the gate", "checksum" in fields, str(fields))


def case_floor_arm_is_not_checksum_compared():
    rep = analyze.analyze(grid([OK_NS] * 60), manifest(cells=60), load_gates())
    check("the undecoded floor arm is excluded from payload comparison",
          rep["integrity"]["equal_work"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["equal_work"]["violations"][:2]))
    check("the floor arm is context, never gated",
          block(rep, "pg_raw")["gated"] is False, json.dumps(block(rep, "pg_raw")))


def case_round_trip_violation():
    samples = grid([OK_NS] * 60)
    for s in samples:
        if s["arm"] == "sql_pg_text":
            s["round_trips"] = 3
    rep = analyze.analyze(samples, manifest(cells=60), load_gates())
    check("an extra round trip is caught against the plan model",
          rep["integrity"]["statement_model"]["violation_count"] == 60,
          json.dumps(rep["integrity"]["failures"]))
    check("extra round trips also destabilise every cell", rep["cells"]["unstable"] == 60,
          str(rep["cells"]["unstable"]))


def case_placeholder_contract():
    def rep_for(sql, binds):
        man = manifest(cells=60, sql=sql, binds=binds)
        return analyze.analyze(grid([OK_NS] * 60), man, load_gates())

    out = rep_for(["SELECT id FROM bf_user WHERE id = $2 AND name = $1"], 2)
    check("placeholders that are not ordered $1..$n are refused",
          out["integrity"]["placeholders"]["violation_count"] > 0,
          json.dumps(out["integrity"]["placeholders"]["violations"][:1]))
    out = rep_for(["SELECT id FROM bf_user WHERE id = ?"], 1)
    check("a '?' placeholder is refused",
          any("?" in v["detail"] for v in out["integrity"]["placeholders"]["violations"]),
          json.dumps(out["integrity"]["placeholders"]["violations"]))
    out = rep_for(["SELECT id FROM bf_user WHERE id = $1"], 3)
    check("a bind count disagreeing with the text is refused",
          out["integrity"]["placeholders"]["violation_count"] > 0,
          json.dumps(out["integrity"]["placeholders"]["violations"]))
    out = rep_for(["SELECT id FROM bf_user WHERE id = $1 AND id < $3"], 2)
    check("a skipped placeholder number is refused",
          out["integrity"]["placeholders"]["violation_count"] > 0,
          json.dumps(out["integrity"]["placeholders"]["violations"]))
    out = rep_for(["SELECT id FROM bf_user WHERE id = $1"], 1)
    check("an ordered $1 statement is accepted",
          out["integrity"]["placeholders"]["violation_count"] == 0,
          json.dumps(out["integrity"]["placeholders"]["violations"]))


def case_coverage():
    samples = [s for s in grid([OK_NS] * 60) if s["arm"] != "pg_raw"]
    rep = analyze.analyze(samples, manifest(cells=60), load_gates())
    check("an arm that never produced a cell is a coverage failure",
          any(m["arm"] == "pg_raw" for m in rep["integrity"]["coverage"]["missing"]),
          json.dumps(rep["integrity"]["coverage"]["missing"]))
    rep = analyze.analyze(grid([OK_NS] * 60), manifest(workloads=("select_1", "join"), cells=60),
                          load_gates())
    check("a required workload that never ran fails the run",
          any(m["workload"] == "join" for m in rep["integrity"]["coverage"]["missing"])
          and rep["verdict"] == analyze.FAIL, json.dumps(rep["integrity"]["failures"]))


def case_failed_records():
    samples = grid([OK_NS] * 60)
    for s in samples:
        if s["arm"] == "sql_pg_text" and s["iter"] == 2:
            s.update(ok=False, kind="driver", why="server closed the connection", total_ns=1)
    rep = analyze.analyze(samples, manifest(cells=60, failures=1), load_gates())
    check("a failed cell is surfaced, not averaged away",
          rep["cells"]["manifest_failures"] == 1 and rep["verdict"] == analyze.FAIL,
          json.dumps(rep["integrity"]["failures"]))
    check("the failed cell is not used as a ratio",
          block(rep, "sql_pg_text")["cells"]["paired"] == 59,
          json.dumps(block(rep, "sql_pg_text")["cells"]))


def case_render_checks():
    rep = analyze.analyze(grid([OK_NS] * 60), manifest(cells=60, equal_text_checks=3), load_gates())
    check("if the harness did not compare the SQL text, the run is refused",
          not rep["integrity"]["harness_render_checks"]["ok"] and rep["verdict"] == analyze.FAIL,
          json.dumps(rep["integrity"]["harness_render_checks"]))


def case_unknown_workload():
    rep = analyze.analyze(grid([OK_NS] * 60, workload="made_up"), manifest(cells=60), load_gates())
    check("a sample for an undocumented workload is an integrity failure",
          rep["integrity"]["statement_model"]["violation_count"] > 0,
          json.dumps(rep["integrity"]["failures"]))


def case_batch_and_tx_models():
    rep = analyze.analyze(grid([OK_NS] * 60, workload="d1_batch", statements=5),
                          manifest(workloads=("d1_batch",), cells=60), load_gates())
    check("d1_batch is modelled as one round trip",
          rep["integrity"]["statement_model"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["statement_model"]["violations"][:2]))
    rep = analyze.analyze(grid([OK_NS] * 60, workload="tx5", statements=5, tx=True),
                          manifest(workloads=("tx5",), cells=60), load_gates())
    check("tx5 is modelled as statements + begin + commit",
          rep["integrity"]["statement_model"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["statement_model"]["violations"][:2]))
    bad = grid([OK_NS] * 60, workload="tx5", statements=5, tx=True)
    for s in bad:
        if s["arm"] == "sql_pg_text":
            s["round_trips"] = 5
    rep = analyze.analyze(bad, manifest(workloads=("tx5",), cells=60), load_gates())
    check("a transaction arm that skipped begin/commit accounting is caught",
          rep["integrity"]["statement_model"]["violation_count"] == 60,
          json.dumps(rep["integrity"]["failures"]))


# ---------------------------------------------------------------- knobs, compare, cli


def case_gate_knobs():
    g = load_gates()
    g["required_workloads"] = ["select_1"]
    g["limits"] = {k: None for k in g["limits"]}
    rep = report_for([int(BASE_NS * 1.5)] * 60, gates=g)
    check("a limit set to null is not enforced",
          block(rep, "sql_pg_text")["verdict"] == analyze.PASS,
          json.dumps(block(rep, "sql_pg_text")["breaches"]))
    strict = report_for([int(BASE_NS * 1.008)] * 60)
    check("the strict gate refuses +0.8% at p50",
          block(strict, "sql_pg_text")["verdict"] == analyze.FAIL,
          json.dumps(block(strict, "sql_pg_text")["breaches"]))
    relaxed = report_for([int(BASE_NS * 1.008)] * 60,
                         gates=dict(load_gates(), limits=dict(load_gates()["limits"],
                                                              p50_overhead_pct_max=1.0)))
    check("relaxing only p50 accepts exactly what p50 refused",
          block(relaxed, "sql_pg_text")["verdict"] == analyze.PASS,
          json.dumps(block(relaxed, "sql_pg_text")["breaches"]))


def case_baseline_override():
    rep = report_for([OK_NS] * 60, baseline="pg_raw")
    check("gating against pg_raw uses pg_raw's own timings",
          all(b["baseline"] == "pg_raw" for b in rep["aggregate"]),
          json.dumps([b["baseline"] for b in rep["aggregate"]]))
    try:
        report_for([OK_NS] * 60, baseline="bf_postgres")
        check("an unmeasured baseline is refused", False, "no error")
    except analyze.AnalysisError:
        check("an unmeasured baseline is refused", True)


def case_regression():
    gates = load_gates()
    clean = report_for([OK_NS] * 60)
    slow = report_for([int(BASE_NS * 1.03)] * 60)
    cmp = analyze.compare(_strip(slow), _strip(clean), gates)
    check("a slower arm is a regression even when both sides are inside their gates",
          cmp["verdict"] == analyze.FAIL, json.dumps(cmp["changes"]))
    moved = [c for c in cmp["changes"] if c["arm"] == "sql_pg_text"]
    check("the delta is stated in percentage points",
          len(moved) == 1 and moved[0]["deltas_pp"]["p50"] > 2.0, json.dumps(cmp["changes"]))
    check("an arm that did not change is not flagged",
          all(not c["flags"] for c in cmp["changes"] if c["arm"] != "sql_pg_text"),
          json.dumps(cmp["changes"]))
    same = analyze.compare(_strip(clean), _strip(clean), gates)
    check("an identical rerun is not a regression", same["verdict"] == analyze.PASS,
          json.dumps(same["changes"]))
    drift = analyze.compare(_identity(_strip(clean), {"git_sha": "other"}), _strip(clean), gates)
    check("environment drift is recorded", any(d["field"] == "git_sha" for d in drift["identity_drift"]),
          json.dumps(drift["identity_drift"]))
    orphan = analyze.compare(_strip(clean), {"identity": clean["identity"], "aggregate": [
        {"arm": "sql_pg_text", "workload": "__gone__", "overhead_pct": {}, "throughput": {}}]}, gates)
    check("a reference block that disappeared is reported", bool(orphan["missing"]),
          json.dumps(orphan["missing"]))
    merged = _strip(clean)
    merged["verdict"] = analyze.PASS
    merged["comparison"] = cmp
    check("a regression can flip the overall verdict to fail",
          analyze.worst(merged["verdict"], cmp["verdict"]) == analyze.FAIL, "")


def _strip(rep):
    """The JSON-serializable part of a report, as `--compare` would read it back."""
    return json.loads(json.dumps({k: rep[k] for k in ("identity", "aggregate", "by_workload",
                                                      "verdict", "gates")}))


def _identity(rep, over):
    rep = copy.deepcopy(rep)
    rep["identity"].update(over)
    return rep


def case_stats_primitives():
    known = {1: 12.706, 2: 4.303, 5: 2.571, 10: 2.228, 30: 2.042, 60: 2.000, 120: 1.980}
    err = max(abs(bfstats.t_critical(df) - v) for df, v in known.items())
    check("Student-t critical values match published tables", err < 0.002, f"max err {err:.5f}")
    check("99% and 90% levels are supported too",
          abs(bfstats.t_critical(10, 0.99) - 3.169) < 0.002
          and abs(bfstats.t_critical(10, 0.90) - 1.812) < 0.002, "")
    check("percentile interpolates like numpy's default method",
          bfstats.percentile([1, 2, 3, 4], 50) == 2.5
          and abs(bfstats.percentile([1, 2, 3, 4], 90) - 3.7) < 1e-9, "")
    lo, hi = bfstats.bootstrap_ci(list(range(1, 1001)), bfstats.median, samples=200, seed=7)
    check("a bootstrap interval brackets the median of a symmetric sample", lo < 500 < hi,
          f"{lo:.1f}..{hi:.1f}")
    ti = bfstats.student_t_interval([2.0, 2.0, 2.0, 2.0, 3.0, 1.0])
    check("the t interval is centred on the mean and straddles it",
          abs(ti.point - 2.0) < 1e-9 and ti.lo < 2.0 < ti.hi, json.dumps(ti.as_dict()))
    check("throughput ratio of a 2x slower arm is 0.5",
          abs(bfstats.throughput_ratio([2_000, 2_000], [1_000, 1_000]) - 0.5) < 1e-9, "")
    check("MAD fraction is 0 on constant data", bfstats.mad_outlier_fraction([5] * 20) == 0.0, "")
    pr = bfstats.make_paired_ratio("w", "a", "b", [(10, 5), (0, 5), (4, 0), (6, 3)])
    check("a pair with a non-positive side is dropped and counted",
          pr.n == 2 and pr.dropped == 2, json.dumps({"n": pr.n, "dropped": pr.dropped}))
    check("overhead percent is the ratio percent minus 100",
          abs(pr.overhead_pct()["p50"] - (bfstats.median(pr.ratios) - 1) * 100) < 1e-6,
          json.dumps(pr.overhead_pct()))
    check("trimmed mean ignores the extremes",
          abs(bfstats.trimmed_mean(list(range(100)) + [10_000, 10_000]) - 49.5) < 6, "")


def case_cli_contract():
    tmp = tempfile.mkdtemp(prefix="bf-selftest-")
    with open(os.path.join(tmp, "manifest.json"), "w") as fh:
        fh.write("{}")
    check("a missing samples.jsonl exits 3, not 0",
          analyze.main(["--dir", tmp, "--quiet"]) == 3, "")
    with open(os.path.join(tmp, "samples.jsonl"), "w") as fh:
        fh.write("\n")
    check("an empty samples.jsonl exits 3", analyze.main(["--dir", tmp, "--quiet"]) == 3, "")
    with open(os.path.join(tmp, "samples.jsonl"), "w") as fh:
        fh.write("{not json\n")
    check("a corrupt record exits 3 with a line number", analyze.main(["--dir", tmp, "--quiet"]) == 3,
          "")
    for f in ("samples.jsonl", "manifest.json"):
        os.remove(os.path.join(tmp, f))
    os.rmdir(tmp)
    p = os.path.join(tempfile.mkdtemp(prefix="bf-gates-"), "g.json")
    with open(p, "w") as fh:
        json.dump({"limits": {}, "confidence": {}, "inconclusive": {}, "regression": {},
                   "metrics": {}}, fh)
    try:
        analyze.load_gates(p)
        check("an empty limits map is refused (no gate could ever fire)", False, "accepted")
    except analyze.AnalysisError:
        check("an empty limits map is refused (no gate could ever fire)", True)
    os.remove(p)
    check("the shipped gates file has the contract's numbers",
          load_gates()["limits"] == {"p50_overhead_pct_max": 0.5, "p95_overhead_pct_max": 1.0,
                                     "p99_overhead_pct_max": 2.0, "throughput_ratio_min": 0.99},
          json.dumps(load_gates()["limits"]))
    check("the shipped gates cover all twelve contract workloads",
          len(load_gates()["required_workloads"]) == 12, str(load_gates()["required_workloads"]))
    check("verdicts map to distinct exit codes",
          len({analyze.EXIT[v] for v in (analyze.PASS, analyze.FAIL, analyze.INCONCLUSIVE)}) == 3,
          json.dumps(analyze.EXIT))
    check("worst() ranks fail above inconclusive above pass",
          analyze.worst(analyze.PASS, analyze.FAIL, analyze.INCONCLUSIVE) == analyze.FAIL
          and analyze.worst(analyze.PASS, analyze.INCONCLUSIVE) == analyze.INCONCLUSIVE, "")


def case_rendering():
    rep = report_for([int(BASE_NS * 1.008)] * 60)
    text = analyze.render(rep)
    check("the report names the verdict and the gates", "FAIL" in text and "p50 <= 0.5%" in text,
          text[:80])
    check("the report prints the equal-work and $1 counts", "equal-work" in text
          and "$1 ordering" in text, "")
    check("the report lists the unmeasured arm as a gap", "bf_postgres" in text, "")
    check("the report shows the memory table", "allocs p50" in text, "")
    rep = report_for([OK_NS] * 60)
    rep["comparison"] = analyze.compare(_strip(rep), _strip(report_for([BASE_NS] * 60)), load_gates())
    check("a comparison section renders", "regression check" in analyze.render(rep), "")


def real_records(directory):
    """The same code path against whatever the runner actually wrote, if it is present."""
    try:
        samples, man = analyze.load_records(directory)
    except analyze.AnalysisError as exc:
        print(f"  --   no real records to analyse: {exc}")
        return
    rep = analyze.analyze(samples, man, analyze.load_gates(GATES_PATH))
    text = analyze.render(rep)
    check("real records analyse without error", rep["verdict"] in VERDICTS,
          f"{rep['verdict']} over {rep['cells']['records']} records")
    check("real records agree on work across arms",
          rep["integrity"]["equal_work"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["equal_work"]["violations"][:3]))
    check("real records satisfy the $1 placeholder contract",
          rep["integrity"]["placeholders"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["placeholders"]["violations"][:3]))
    check("real records match the round-trip model",
          rep["integrity"]["statement_model"]["violation_count"] == 0,
          json.dumps(rep["integrity"]["statement_model"]["violations"][:3]))
    check("the report renders", "paired overhead" in text and len(text) > 500, str(len(text)))
    print(f"  info real verdict: {rep['verdict']} over {rep['cells']['groups']} cells "
          f"({rep['totals']['samples']} timed samples), gaps: "
          f"{rep['gaps']['unmeasured_arms'] or 'none'}")


# ---------------------------------------------------------------- runner


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Test the performance-contract gates.")
    ap.add_argument("--dir", default=None, help="also analyse real records from this directory")
    args = ap.parse_args(argv)

    cases = [globals()[n] for n in sorted(globals()) if n.startswith("case_") and callable(globals()[n])]
    print(f"analyze/bfstats selftest: {len(cases)} cases, gates {GATES_PATH}")
    for fn in cases:
        print(f"{fn.__name__[5:].replace('_', ' ')}:")
        fn()
    directory = args.dir or os.path.join(os.getcwd(), "out")
    if os.path.isdir(directory):
        print("real records:")
        real_records(directory)
    print(f"\n{PASSED} checks passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
