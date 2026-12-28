# Prepared account reads

Median trial latency in microseconds. Rate is the reciprocal of mean timed latency, excluding validation. See [method](README.md).

| PG | Query | Client | p50 | p95 | p99 | Rate/s |
|---|---|---|---:|---:|---:|---:|
| 17.12 | Key lookup | Blood pg | 29.79 | 37.96 | 50.73 | 32455 |
| 17.12 | Key lookup | Bloodflow | 31.23 | 39.42 | 57.00 | 30832 |
| 17.12 | Key lookup | Bun + Drizzle | 36.96 | 51.85 | 72.19 | 25685 |
| 17.12 | 10 rows | Blood pg | 33.60 | 43.79 | 61.85 | 28996 |
| 17.12 | 10 rows | Bloodflow | 33.21 | 45.17 | 60.56 | 28725 |
| 17.12 | 10 rows | Bun + Drizzle | 38.54 | 52.65 | 73.81 | 24313 |
| 17.12 | Branch join | Blood pg | 31.98 | 40.96 | 58.17 | 29888 |
| 17.12 | Branch join | Bloodflow | 30.73 | 39.85 | 61.44 | 30607 |
| 17.12 | Branch join | Bun + Drizzle | 34.21 | 46.42 | 63.12 | 27378 |
| 18.7 | Key lookup | Blood pg | 32.19 | 39.54 | 54.27 | 30473 |
| 18.7 | Key lookup | Bloodflow | 30.23 | 36.56 | 46.75 | 32222 |
| 18.7 | Key lookup | Bun + Drizzle | 36.58 | 53.25 | 70.90 | 26313 |
| 18.7 | 10 rows | Blood pg | 33.17 | 40.06 | 48.94 | 29448 |
| 18.7 | 10 rows | Bloodflow | 33.63 | 41.71 | 55.00 | 28884 |
| 18.7 | 10 rows | Bun + Drizzle | 38.62 | 49.90 | 65.27 | 24401 |
| 18.7 | Branch join | Blood pg | 33.17 | 39.67 | 54.08 | 29764 |
| 18.7 | Branch join | Bloodflow | 32.73 | 39.54 | 52.90 | 30115 |
| 18.7 | Branch join | Bun + Drizzle | 36.56 | 45.15 | 58.67 | 26540 |
| 19.0 | Key lookup | Blood pg | 32.56 | 44.54 | 59.98 | 30207 |
| 19.0 | Key lookup | Bloodflow | 33.67 | 44.50 | 57.92 | 28853 |
| 19.0 | Key lookup | Bun + Drizzle | 37.48 | 51.56 | 76.19 | 25275 |
| 19.0 | 10 rows | Blood pg | 34.19 | 46.27 | 61.04 | 27926 |
| 19.0 | 10 rows | Bloodflow | 34.90 | 49.87 | 65.40 | 26867 |
| 19.0 | 10 rows | Bun + Drizzle | 40.12 | 58.27 | 78.60 | 23230 |
| 19.0 | Branch join | Blood pg | 34.06 | 43.38 | 62.42 | 28569 |
| 19.0 | Branch join | Bloodflow | 34.02 | 46.33 | 61.23 | 28627 |
| 19.0 | Branch join | Bun + Drizzle | 36.85 | 50.46 | 70.94 | 25922 |

## Bloodflow p95 change relative to raw Blood pg

| PG | Query | Median paired change | 95% interval | ≤1% gate |
|---|---|---:|---:|---|
| 17.12 | Key lookup | +1.01% | -9.55% to +14.66% | inconclusive |
| 17.12 | 10 rows | -2.46% | -10.39% to +9.17% | inconclusive |
| 17.12 | Branch join | -4.49% | -16.08% to +0.76% | pass |
| 18.7 | Key lookup | -3.10% | -13.58% to +7.51% | inconclusive |
| 18.7 | 10 rows | +6.90% | -2.57% to +14.68% | inconclusive |
| 18.7 | Branch join | +2.47% | -1.63% to +4.03% | inconclusive |
| 19.0 | Key lookup | -2.17% | -9.03% to +5.30% | inconclusive |
| 19.0 | 10 rows | +7.15% | -10.34% to +16.61% | inconclusive |
| 19.0 | Branch join | +9.05% | -10.85% to +26.75% | inconclusive |
