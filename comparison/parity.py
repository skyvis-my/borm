"""Paired trial gate, including uncertainty on both sides of the target."""
from pathlib import Path
from statistics import median
from random import Random
import json
import sys

root = Path("build/comparison")
rng = Random(271828)
# A bootstrap median is the average of two central order statistics.
# Draw the same rank pairs for every metric to keep summaries reproducible.
ranks = [sorted(rng.choices(range(200), k=200))[99:101] for _ in range(10000)]


def estimate(changes, limit):
    ordered = sorted(changes)
    boot = sorted((ordered[a]+ordered[b])/2 for a,b in ranks)
    lo,hi = boot[249],boot[9749]
    gate = "pass" if hi <= limit else "fail" if lo > limit else "inconclusive"
    return median(ordered), lo, hi, gate


def metrics(samples):
    ordered = sorted(samples)
    assert len(ordered) == 1000 and ordered[0] > 0
    return ordered[499], ordered[949], ordered[989], sum(ordered)


def report(majors):
    rows = ["# Paired Bloodflow versus raw Blood pg", "",
            "Each change is the median of 200 within-block ratios. See [method](README.md).",
            "", "| PG | Query | Raw p95 µs | Flow p95 µs | p95 change | 95% interval | ≤1% |",
            "|---|---|---:|---:|---:|---:|---|"]
    details = ["", "## All thresholds", "",
               "| PG | Query | Metric | Change | 95% interval | Gate |", "|---|---|---|---:|---:|---|"]
    passed = True
    for major in majors:
        data = json.loads((root / f"paired-{major}.json").read_text())
        version = data['postgres'].split()[0]
        for name in ("point", "range", "join"):
            blocks = data[name]
            assert len(blocks) == 200
            raw, flow = [[metrics(b[arm]) for b in blocks] for arm in ("raw","flow")]
            for i,(metric,limit) in enumerate([("p50",0.5),("p95",1),("p99",2),("Rate/s",1)]):
                changes = [100*(f[i]/r[i]-1) if i < 3 else 100*(1-r[i]/f[i]) for r,f in zip(raw,flow)]
                delta,lo,hi,gate = estimate(changes,limit)
                if i == 3:
                    delta,lo,hi = -delta,-hi,-lo
                result = f"{delta:+.2f}% | {lo:+.2f}% to {hi:+.2f}% | {gate} |"
                details.append(f"| {version} | {name} | {metric} | {result}")
                if i == 1:
                    a,b = [median(t[1] for t in arm)/1000 for arm in (raw,flow)]
                    rows.append(f"| {version} | {name} | {a:.2f} | {b:.2f} | {result}")
                    passed &= gate == "pass"
    output = "\n".join(rows+details)
    if "--save" in sys.argv:
        (root / "parity.md").write_text(output+"\n")
    print(output)
    return passed


if __name__ == "__main__":
    passed = report([17,18,19])
    if "--gate" in sys.argv and not passed:
        sys.exit(1)
