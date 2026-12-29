# Prepared account reads

Median trial latency in microseconds. Rate is the reciprocal of mean timed latency, excluding validation. See [method](../README.md).

| PG | Query | Client | p50 | p95 | p99 | Rate/s |
|---|---|---|---:|---:|---:|---:|
| 17.12 | Key lookup | Blood pg | 20.94 | 31.73 | 49.10 | 44927 |
| 17.12 | Key lookup | Borm | 20.73 | 26.42 | 42.23 | 46683 |
| 17.12 | Key lookup | Bun + Drizzle | 24.23 | 50.50 | 82.48 | 34593 |
| 17.12 | 10 rows | Blood pg | 22.75 | 31.77 | 48.02 | 41551 |
| 17.12 | 10 rows | Borm | 22.60 | 28.17 | 46.44 | 42702 |
| 17.12 | 10 rows | Bun + Drizzle | 26.04 | 37.58 | 66.77 | 34708 |
| 17.12 | Branch join | Blood pg | 21.77 | 32.23 | 46.75 | 42256 |
| 17.12 | Branch join | Borm | 21.56 | 28.90 | 45.90 | 44312 |
| 17.12 | Branch join | Bun + Drizzle | 23.81 | 35.54 | 61.42 | 37057 |
| 18.7 | Key lookup | Blood pg | 20.90 | 27.94 | 41.10 | 45282 |
| 18.7 | Key lookup | Borm | 20.90 | 25.77 | 35.71 | 46747 |
| 18.7 | Key lookup | Bun + Drizzle | 25.10 | 48.62 | 96.58 | 34432 |
| 18.7 | 10 rows | Blood pg | 23.00 | 31.17 | 43.67 | 41016 |
| 18.7 | 10 rows | Borm | 22.85 | 28.65 | 37.60 | 42051 |
| 18.7 | 10 rows | Bun + Drizzle | 26.13 | 34.02 | 49.85 | 35656 |
| 18.7 | Branch join | Blood pg | 21.44 | 26.90 | 37.98 | 44724 |
| 18.7 | Branch join | Borm | 21.44 | 26.04 | 32.81 | 45551 |
| 18.7 | Branch join | Bun + Drizzle | 24.50 | 33.31 | 53.33 | 37121 |
| 19.0 | Key lookup | Blood pg | 21.60 | 35.67 | 58.90 | 41867 |
| 19.0 | Key lookup | Borm | 23.00 | 36.83 | 93.87 | 37276 |
| 19.0 | Key lookup | Bun + Drizzle | 25.38 | 44.69 | 136.48 | 30607 |
| 19.0 | 10 rows | Blood pg | 24.73 | 42.21 | 108.02 | 32641 |
| 19.0 | 10 rows | Borm | 23.63 | 39.04 | 80.88 | 34123 |
| 19.0 | 10 rows | Bun + Drizzle | 27.77 | 51.27 | 123.46 | 29761 |
| 19.0 | Branch join | Blood pg | 22.83 | 37.02 | 65.25 | 39491 |
| 19.0 | Branch join | Borm | 22.98 | 44.06 | 109.58 | 33932 |
| 19.0 | Branch join | Bun + Drizzle | 25.67 | 51.23 | 126.42 | 30947 |

## Borm p95 change relative to raw Blood pg

| PG | Query | Median paired change | 95% interval | ≤1% gate |
|---|---|---:|---:|---|
| 17.12 | Key lookup | -8.24% | -40.81% to +6.16% | inconclusive |
| 17.12 | 10 rows | -5.90% | -26.69% to +4.94% | inconclusive |
| 17.12 | Branch join | +3.07% | -21.41% to +16.59% | inconclusive |
| 18.7 | Key lookup | -6.36% | -12.81% to +9.31% | inconclusive |
| 18.7 | 10 rows | -3.72% | -20.16% to +1.08% | inconclusive |
| 18.7 | Branch join | +0.30% | -9.60% to +22.69% | inconclusive |
| 19.0 | Key lookup | +1.33% | -11.14% to +18.25% | inconclusive |
| 19.0 | 10 rows | -7.31% | -49.20% to +8.39% | inconclusive |
| 19.0 | Branch join | +2.91% | -22.90% to +77.55% | inconclusive |
