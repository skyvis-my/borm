"""Summarize trial-level quantiles and bootstrap paired p95 changes."""
from pathlib import Path
from statistics import median
from random import Random
import json

root = Path("build/comparison")
rng = Random(271828)
names = {"raw":"Blood pg", "flow":"Bloodflow", "drizzle":"Bun + Drizzle"}
cases = {"point":"Key lookup", "range":"10 rows", "join":"Branch join"}
report = ["# Prepared account reads", "", "Median trial latency in microseconds. Rate is the reciprocal of mean timed latency, excluding validation. See [method](README.md).", "",
          "| PG | Query | Client | p50 | p95 | p99 | Rate/s |", "|---|---|---|---:|---:|---:|---:|"]
bounds = ["", "## Bloodflow p95 change relative to raw Blood pg", "",
          "| PG | Query | Median paired change | 95% interval | ≤1% gate |", "|---|---|---:|---:|---|"]
groups = []
for major in (17,18,19):
    data = json.loads((root / f"{major}.json").read_text())
    version = data["postgres"].split()[0]
    assert len(data["trials"]) == 12
    for case, label in cases.items():
        stats = {}
        for arm, name in names.items():
            trials = [sorted(t[arm][case]) for t in data["trials"]]
            stats[arm] = [t[949] for t in trials]
            p = [median(t[i] for t in trials)/1000 for i in (499,949,989)]
            rate = median(1e9*len(t)/sum(t) for t in trials)
            report.append(f"| {version} | {label} | {name} | {p[0]:.2f} | {p[1]:.2f} | {p[2]:.2f} | {rate:.0f} |")
        ratios = [(x/y-1)*100 for x,y in zip(stats["flow"],stats["raw"])]
        samples = sorted(median(rng.choices(ratios,k=len(ratios))) for _ in range(10000))
        lo,hi = samples[249],samples[9749]
        gate = "pass" if hi <= 1 else "fail" if lo > 1 else "inconclusive"
        bounds.append(f"| {version} | {label} | {median(ratios):+.2f}% | {lo:+.2f}% to {hi:+.2f}% | {gate} |")
        groups.append((version,label,[median(v)/1000 for v in stats.values()]))
(root / "results.md").write_text("\n".join(report+bounds)+"\n")
colors = ["#8293a9","#0caa8a","#d78a33"]
maximum = max(max(values) for _,_,values in groups)
html = """<!doctype html><meta charset="utf-8"><style>
body{font:13px system-ui; font-variant-numeric:tabular-nums;margin:14px}
section{display:grid;grid-template-columns:128px 1fr;align-items:center;margin:9px 0}
b{display:block;height:10px;border-radius:2px}span{display:flex;gap:6px;align-items:center;font-size:11px}
small{display:inline-block;margin-right:18px;font-size:12px}h3{margin:0 0 6px}
</style><h3>Prepared PostgreSQL reads · p95 in µs</h3>"""
for color,name in zip(colors,names.values()):
    html += f'<small><strong style="color:{color}">■</strong> {name}</small>'
for version,label,values in groups:
    html += f"<section><div>PG {version}<br>{label}</div><div>"
    for value,color in zip(values,colors):
        html += f'<span><b style="background:{color};width:{value/maximum*78:.2f}%"></b>{value:.1f}</span>'
    html += "</div></section>"
html += "Median of 12 trials · 1,000 reads per trial · one connection · lower is faster"
(root/"latency.html").write_text(html)
