#!/usr/bin/env python3
"""Print a latency distribution for the BF_D1_TIMINGS file written by packages/runtime/d1/js/harness.mjs.

That file is exactly {"wasmBytes": int, "workload": str, "samples": [number]}, each sample a
process.hrtime.bigint() delta in nanoseconds; anything else is rejected, not reinterpreted.
Local workerd timings only - nothing here measures or implies hosted Cloudflare latency.

Usage: python3 testing/scripts/d1_timings.py build/d1-samples.json
"""
import json, math, sys

BUCKETS = 8
NS_PER_MS = 1e6


def fail(message):
    print(f"d1_timings: {message}", file=sys.stderr)
    raise SystemExit(2)


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def load(path):
    try:
        with open(path) as handle:
            doc = json.load(handle)
    except (OSError, ValueError) as err:
        fail(f"cannot read {path}: {err}")
    keys = sorted(doc) if isinstance(doc, dict) else None
    if keys != ["samples", "wasmBytes", "workload"]:
        fail(f"{path}: want keys samples, wasmBytes, workload; got {keys or type(doc).__name__}")
    if not isinstance(doc["workload"], str) or not doc["workload"]:
        fail("workload must be a non-empty string")
    if isinstance(size := doc["wasmBytes"], bool) or not isinstance(size, int) or size < 1:
        fail("wasmBytes must be a positive integer")
    if not isinstance(samples := doc["samples"], list) or not samples or not all(map(number, samples)):
        fail(f"samples must be a non-empty list of finite non-negative numbers; got {samples!r:.90}")
    return doc


def operation(doc):
    ms = sorted(v / NS_PER_MS for v in doc["samples"])
    n = len(ms)
    rank = lambda f: min(n - 1, max(0, math.ceil(f * n) - 1))
    width = ms[-1] / BUCKETS or 1.0
    counts = [0] * BUCKETS
    for value in ms:
        counts[min(BUCKETS - 1, int(value / width))] += 1
    return {"operation": doc["workload"], "samples": n, "unit": "ms",
            "min": round(ms[0], 3), "max": round(ms[-1], 3), "mean": round(sum(ms) / n, 3),
            **{f"p{p}": round(ms[rank(p / 100)], 3) for p in (50, 90, 95, 99)},
            "histogram": {f"<= {round((i + 1) * width, 3)}ms": c for i, c in enumerate(counts) if c}}


def main(argv):
    if len(argv) != 2:
        fail("usage: d1_timings.py <BF_D1_TIMINGS json path>")
    doc = load(argv[1])
    print(json.dumps({"source": argv[1], "wasmBytes": doc["wasmBytes"], "basis": "local workerd harness",
                      "hostedMeasured": False, "note": "Local harness only; no hosted latency is measured.",
                      "operations": [operation(doc)]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
