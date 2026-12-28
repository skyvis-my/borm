"""Statistics for the Bloodflow performance contract.

Everything here is deliberately small and dependency-free: percentiles, paired relative overhead,
bootstrap and Student-t confidence intervals, throughput ratios. The harness produces paired samples
(one cell = one (round, iteration) hit by every arm in a rotated order), so the unit of analysis is the
per-cell ratio, never a raw mean of two independent runs.

Conventions
    * Ratios are arm / baseline. 1.0 means identical cost.
    * Percentages are (ratio - 1) * 100.
    * Confidence intervals are two-sided and default to 95%.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field


def t_critical(df: int, level: float = 0.95) -> float:
    """Two-sided Student-t critical value, by inverting the t CDF (no scipy)."""
    if df <= 0:
        return float("inf")
    tail = (1.0 + level) / 2.0
    lo, hi = 0.0, 5.0
    while _t_cdf(hi, df) < tail:
        lo, hi = hi, hi * 2.0
        if hi > 1e6:
            break
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if _t_cdf(mid, df) < tail:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _t_cdf(t: float, df: int) -> float:
    """P(T <= t) for a Student-t with `df` degrees of freedom."""
    x = df / (df + t * t)
    p = 0.5 * _betainc(df / 2.0, 0.5, x)
    return 1.0 - p if t > 0 else p


def _betainc(a: float, b: float, x: float, itmax: int = 300, eps: float = 3e-14) -> float:
    """Regularised incomplete beta I_x(a, b) via the Lentz continued fraction."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x, itmax, eps) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x, itmax, eps) / b


def _betacf(a: float, b: float, x: float, itmax: int, eps: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1.0 / (1e-300 if abs(d) < 1e-300 else d)
    h = d
    for m in range(1, itmax + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (1e-300 if abs(d) < 1e-300 else d)
        c = 1.0 + aa / (1e-300 if abs(c) < 1e-300 else c)
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (1e-300 if abs(d) < 1e-300 else d)
        c = 1.0 + aa / (1e-300 if abs(c) < 1e-300 else c)
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def sorted_copy(xs) -> list[float]:
    return sorted(float(x) for x in xs)


def percentile(sorted_xs, q: float) -> float:
    """Linear-interpolated percentile (`sorted_xs` must already be sorted, numpy method 7)."""
    xs = sorted_xs if isinstance(sorted_xs, list) else sorted_copy(sorted_xs)
    n = len(xs)
    if n == 0:
        return float("nan")
    if n == 1:
        return float(xs[0])
    pos = (n - 1) * (q / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(xs[int(pos)])
    return float(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo))


def median(xs) -> float:
    return percentile(sorted_copy(xs), 50.0)


def mean(xs) -> float:
    xs = list(xs)
    if not xs:
        return float("nan")
    return math.fsum(xs) / len(xs)


def stdev(xs) -> float:
    xs = list(xs)
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(math.fsum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def trimmed_mean(xs, keep: float = 0.9) -> float:
    """Mean after dropping the outer `(1 - keep)` fraction on both ends."""
    xs = sorted_copy(xs)
    n = len(xs)
    if n == 0:
        return float("nan")
    cut = int(math.floor(n * (1.0 - keep) / 2.0))
    return mean(xs[cut : n - cut]) if cut else mean(xs)


@dataclass
class Interval:
    lo: float
    hi: float
    point: float
    method: str

    def as_dict(self) -> dict:
        return {
            "point": _r(self.point, 6),
            "ci_lo": _r(self.lo, 6),
            "ci_hi": _r(self.hi, 6),
            "method": self.method,
        }

    @property
    def width(self) -> float:
        return self.hi - self.lo


def student_t_interval(xs, level: float = 0.95) -> Interval:
    xs = list(xs)
    m = mean(xs)
    n = len(xs)
    if n < 2:
        return Interval(m, m, m, "t(n<2)")
    se = stdev(xs) / math.sqrt(n)
    tc = t_critical(n - 1, level)
    return Interval(m - tc * se, m + tc * se, m, f"t(df={n - 1}, {int(level * 100)}%)")


def bootstrap_interval(
    xs, stat=median, *, samples: int = 4000, level: float = 0.95, seed: int = 20261228,
) -> Interval:
    """Percentile bootstrap for an arbitrary statistic over paired values."""
    xs = list(xs)
    n = len(xs)
    point = stat(xs)
    if n < 2:
        return Interval(point, point, point, "bootstrap(n<2)")
    rng = random.Random(seed)
    dist = []
    for _ in range(samples):
        resample = [xs[rng.randrange(n)] for _ in range(n)]
        dist.append(stat(resample))
    dist.sort()
    alpha = (1.0 - level) / 2.0
    return Interval(
        percentile(dist, alpha * 100.0),
        percentile(dist, (1.0 - alpha) * 100.0),
        point,
        f"bootstrap({samples} draws, {int(level * 100)}%)",
    )


def bootstrap_ci(xs, stat=median, **kw) -> tuple[float, float]:
    iv = bootstrap_interval(xs, stat, **kw)
    return iv.lo, iv.hi


@dataclass
class PairedRatio:
    """Per-cell ratio of arm to baseline, plus the summaries the contract gates on."""

    workload: str
    arm: str
    baseline: str
    n: int
    ratios: list[float] = field(default_factory=list)
    cells: list[tuple[float, float]] = field(default_factory=list)
    dropped: int = 0

    def percentiles(self) -> dict:
        s = sorted_copy(self.ratios)
        return {
            "p50": _r(percentile(s, 50.0), 6),
            "p90": _r(percentile(s, 90.0), 6),
            "p95": _r(percentile(s, 95.0), 6),
            "p99": _r(percentile(s, 99.0), 6),
            "mean": _r(mean(s), 6),
            "trimmed_mean": _r(trimmed_mean(s), 6),
            "min": _r(s[0], 6) if s else None,
            "max": _r(s[-1], 6) if s else None,
        }

    def overhead_pct(self) -> dict:
        p = self.percentiles()
        return {k: None if v is None else round((v - 1.0) * 100.0, 4) for k, v in p.items()}

    def tails(self) -> dict:
        """Percentiles of each side on its own, and the ratio between them.

        `overhead_pct` is the median of per-cell ratios; this is the alternative reading of "p95
        overhead" — the slow end of the arm against the slow end of the baseline. Both are reported so a
        reader can see which one a gate was decided by.
        """
        a = sorted_copy(x for x, _ in self.cells)
        b = sorted_copy(y for _, y in self.cells)
        out = {}
        for q in (50.0, 95.0, 99.0):
            va, vb = percentile(a, q), percentile(b, q)
            tag = f"p{int(q)}"
            out[tag] = {
                "arm_ns": _r(va, 1),
                "base_ns": _r(vb, 1),
                "ratio": _r(va / vb, 6) if vb > 0 else None,
                "overhead_pct": round((va / vb - 1.0) * 100.0, 4) if vb > 0 else None,
            }
        return out

    def intervals(self, level: float = 0.95, draws: int = 1000, seed: int = 20261228) -> dict:
        """Confidence intervals for the three gated quantiles, plus the paired mean."""
        if not self.ratios:
            return {}
        boot = bootstrap_percentiles(
            self.ratios, (50.0, 95.0, 99.0), samples=draws, level=level, seed=seed
        )
        return {
            "p50_bootstrap": boot[50.0].as_dict(),
            "p95_bootstrap": boot[95.0].as_dict(),
            "p99_bootstrap": boot[99.0].as_dict(),
            "mean_t": student_t_interval(self.ratios, level).as_dict(),
        }


def bootstrap_percentiles(
    xs, quantiles=(50.0, 95.0, 99.0), *, samples: int = 1000, level: float = 0.95,
    seed: int = 20261228,
) -> dict[float, Interval]:
    """Percentile bootstrap for several quantiles at once.

    One resample per draw feeds every requested quantile, which is both cheaper and more honest than
    bootstrapping each quantile independently: the draws stay correlated, so the intervals describe the
    same resampled worlds.
    """
    xs = sorted_copy(xs)
    n = len(xs)
    points = {q: percentile(xs, q) for q in quantiles}
    dist = {q: [] for q in quantiles}
    if n >= 2:
        rng = random.Random(seed)
        randrange = rng.randrange
        for _ in range(samples):
            draw = sorted(xs[randrange(n)] for _ in range(n))
            for q in quantiles:
                dist[q].append(percentile(draw, q))
    alpha = (1.0 - level) / 2.0
    out: dict[float, Interval] = {}
    for q in quantiles:
        ds = sorted(dist[q])
        method = f"bootstrap({samples} draws, {int(level * 100)}%)" if n >= 2 else "bootstrap(n<2)"
        if ds:
            out[q] = Interval(percentile(ds, alpha * 100.0), percentile(ds, (1.0 - alpha) * 100.0),
                              points[q], method)
        else:
            out[q] = Interval(points[q], points[q], points[q], method)
    return out


def make_paired_ratio(workload: str, arm: str, baseline: str, cells) -> PairedRatio:
    """`cells` is an iterable of (arm_value, baseline_value) pairs from the same (round, iter).

    A pair is dropped — and counted — when either side is missing or non-positive, because a ratio against
    a zero would silently invent an infinite or undefined overhead.
    """
    kept = []
    dropped = 0
    for a, b in cells:
        if a is None or b is None or a <= 0 or b <= 0:
            dropped += 1
            continue
        kept.append((float(a), float(b)))
    return PairedRatio(workload=workload, arm=arm, baseline=baseline, n=len(kept),
                       ratios=[a / b for a, b in kept], cells=kept, dropped=dropped)


def throughput_rps(ns_values) -> float:
    """Operations per second from per-op durations in nanoseconds (harmonic-free: rate = n/sum)."""
    xs = [float(v) for v in ns_values if v and v > 0]
    total = math.fsum(xs)
    if total <= 0:
        return float("nan")
    return len(xs) / (total / 1e9)


def throughput_ratio(arm_ns, base_ns) -> float:
    a = throughput_rps(arm_ns)
    b = throughput_rps(base_ns)
    if b != b or b == 0.0:
        return float("nan")
    return a / b


def mad_outlier_fraction(xs, threshold: float = 3.0) -> float:
    """Fraction of values beyond `threshold` median-absolute-deviations (robust noise probe)."""
    s = sorted_copy(xs)
    if len(s) < 4:
        return 0.0
    med = percentile(s, 50.0)
    devs = sorted_copy(abs(x - med) for x in s)
    mad = percentile(devs, 50.0)
    if mad <= 0:
        return 0.0
    # 1.4826 rescales MAD to a sigma equivalent for normal data.
    scale = 1.4826 * mad
    return sum(1 for x in s if abs(x - med) > threshold * scale) / len(s)


def _r(x: float, nd: int = 6) -> float:
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return round(float(x), nd)
