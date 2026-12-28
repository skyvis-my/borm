"""Compare within-round latency percentiles. The per-call ratio analyzer is separate."""
from collections import defaultdict
import json
import math
from pathlib import Path
from random import Random
from statistics import median

rng = Random(271828)
root = Path("build")
print("""# PostgreSQL workload measurements

Median change from typed raw pg across matched rounds. Each arm has 420 samples
per workload in the recorded run. The interval is a paired round bootstrap.
With just seven rounds of 60 calls, these tails are exploratory. See the
[measurement notes](README.md) before drawing conclusions.

| PG | Workload | Raw p95 µs | Flow p95 µs | p50 Δ | p95 Δ | p95 interval | p99 Δ | Rate Δ |
|---|---|---:|---:|---:|---:|---:|---:|---:|""")
for major in (17,18,19):
    folder = root / f"bench-{major}"
    meta = json.loads((folder/"manifest.json").read_text())
    assert not meta["failures"] and not meta["gaps"]
    groups = defaultdict(list)
    for line in (folder/"samples.jsonl").read_text().splitlines():
        row = json.loads(line)
        assert row["ok"]
        groups[row["workload"],row["round"],row["arm"]].append(row["total_ns"])
    for spec in meta["workloads"]:
        name = spec["name"]
        values = []
        for i in range(meta["rounds"]):
            arms = []
            for arm in ("pg_raw_typed","bf_postgres"):
                times = sorted(groups[name,i,arm])
                assert len(times) == meta["iterations"] and times[0] > 0
                arms.append([times[math.ceil(len(times)*q)-1] for q in (.5,.95,.99)]+[len(times)/sum(times)])
            raw,flow = arms
            values.append([raw[1]/1000,flow[1]/1000]+[100*(a/b-1) for a,b in zip(flow,raw)])
        a,b,p50,p95,p99,rate = map(median,zip(*values))
        ds = [v[3] for v in values]
        boot = sorted(median(rng.choices(ds,k=len(ds))) for _ in range(10000))
        print(f"| {major} | {name} | {a:.1f} | {b:.1f} | {p50:+.2f}% | {p95:+.2f}% | {boot[249]:+.2f}% to {boot[9749]:+.2f}% | {p99:+.2f}% | {rate:+.2f}% |")
