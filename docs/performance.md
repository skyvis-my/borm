# PostgreSQL performance

Prepared Borm queries can reuse rendered SQL and a statement cache key. The
paired benchmark measures the remaining execution path against raw Blood pg.
Its results estimate overhead for the tested queries under local conditions.
A passing case establishes the 1% p95 budget for that case.

## Prepared PostgreSQL performance

The December 29, 2026 paired run measured 3.6 million reads against raw
Blood pg. Four of nine cases met the **1% p95 overhead budget**. The
remaining five had confidence intervals that crossed +1%, leaving the
overall gate inconclusive. The largest median increase was **+0.42%**,
and the highest upper bound of an individual 95% interval was **+1.71%**.

| PostgreSQL | Key lookup | 10 rows | Branch join |
|---|---:|---:|---:|
| 17.12 | −0.48% | −0.42% | −0.64% |
| 18.7 | +0.16% | +0.37% | −0.04% |
| 19.0 | +0.42% | −0.30% | +0.38% |

These are median paired p95 changes on warm, local pgbench data. Each
client ran the same key on the same connection in alternating order.
See the [paired confidence intervals](../comparison/measurements/parity.md) and the
[separate comparison with Bun and Drizzle](../comparison/measurements/results.md).
These figures exclude writes, concurrent traffic, additional codec work
and other database engines.

## Broader workload measurements

The [12-workload suite](../benchmarks/README.md) ran 75,600 samples across five
client paths. All equal-work checks passed. The broader latency and rate
diagnostic failed on each PostgreSQL major. [Explore the measurements](../benchmarks/reports/results.md)
for inserts, bulk writes, JSONB, transactions and large reads. Use
`make bench-matrix` for PostgreSQL and `make bench-d1` for local D1.

## Mixed reads and writes

The [mixed workload results](../benchmarks/pools/mixed-results.md) report throughput and queue-inclusive p95 latency at 128 concurrent callers across PostgreSQL, MySQL, SQLite and local D1.

## Compare PostgreSQL clients

Run `make compare-pg` for Borm, raw Blood pg and Drizzle on Bun against
the same pgbench data. See the [method and samples](../comparison/README.md)
and [recorded results](../comparison/measurements/results.md).
Use `make parity-pg` for the [paired p95 gate](../comparison/measurements/parity.md) on the same connection across PostgreSQL 17, 18 and 19.
