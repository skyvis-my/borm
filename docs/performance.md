# PostgreSQL performance

## Prepared PostgreSQL performance

All nine prepared read cases stayed within the **1% p95 overhead budget**
against raw Blood pg. Across 3.6 million timed reads, the largest median
increase was **+0.36%** and the highest upper bound of the individual 95%
intervals was **+0.67%**.

| PostgreSQL | Key lookup | 10 rows | Branch join |
|---|---:|---:|---:|
| 17.12 | −0.12% | −0.15% | +0.26% |
| 18.7 | +0.17% | −0.02% | +0.20% |
| 19.0 | −0.24% | +0.36% | −0.10% |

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

## Compare PostgreSQL clients

Run `make compare-pg` for Borm, raw Blood pg and Drizzle on Bun against
the same pgbench data. See the [method and samples](../comparison/README.md)
and [recorded results](../comparison/measurements/results.md).
Use `make parity-pg` for the [paired p95 gate](../comparison/measurements/parity.md) on the same connection across PostgreSQL 17, 18 and 19.
