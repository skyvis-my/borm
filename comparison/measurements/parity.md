# Paired Borm versus raw Blood pg

December 29, 2026. Each change is the median of 200 within-block ratios. See [method](../README.md).

| PG | Query | Raw p95 µs | Flow p95 µs | p95 change | 95% interval | ≤1% |
|---|---|---:|---:|---:|---:|---|
| 17.12 | point | 37.12 | 38.50 | -0.48% | -1.02% to +0.21% | pass |
| 17.12 | range | 49.23 | 50.06 | -0.42% | -1.09% to +0.28% | pass |
| 17.12 | join | 42.19 | 41.92 | -0.64% | -1.13% to +0.44% | pass |
| 18.7 | point | 53.58 | 53.60 | +0.16% | -1.39% to +1.71% | inconclusive |
| 18.7 | range | 58.27 | 59.23 | +0.37% | -1.02% to +1.53% | inconclusive |
| 18.7 | join | 91.73 | 91.94 | -0.04% | -1.41% to +1.30% | inconclusive |
| 19.0 | point | 42.17 | 42.79 | +0.42% | -0.00% to +1.21% | inconclusive |
| 19.0 | range | 41.15 | 40.77 | -0.30% | -1.04% to +0.48% | pass |
| 19.0 | join | 45.38 | 45.25 | +0.38% | -0.47% to +1.35% | inconclusive |

## All thresholds

| PG | Query | Metric | Change | 95% interval | Gate |
|---|---|---|---:|---:|---|
| 17.12 | point | p50 | +0.00% | -0.01% to +0.01% | pass |
| 17.12 | point | p95 | -0.48% | -1.02% to +0.21% | pass |
| 17.12 | point | p99 | -0.01% | -1.97% to +2.13% | inconclusive |
| 17.12 | point | Rate/s | +0.04% | -0.23% to +0.44% | pass |
| 17.12 | range | p50 | +0.00% | -0.17% to +0.15% | pass |
| 17.12 | range | p95 | -0.42% | -1.09% to +0.28% | pass |
| 17.12 | range | p99 | -0.52% | -2.90% to +3.06% | inconclusive |
| 17.12 | range | Rate/s | +0.22% | -0.19% to +0.60% | pass |
| 17.12 | join | p50 | +0.00% | -0.17% to +0.16% | pass |
| 17.12 | join | p95 | -0.64% | -1.13% to +0.44% | pass |
| 17.12 | join | p99 | -0.75% | -3.41% to +1.14% | pass |
| 17.12 | join | Rate/s | +0.22% | -0.08% to +0.64% | pass |
| 18.7 | point | p50 | +0.00% | -0.20% to +0.15% | pass |
| 18.7 | point | p95 | +0.16% | -1.39% to +1.71% | inconclusive |
| 18.7 | point | p99 | +0.87% | -3.11% to +6.01% | inconclusive |
| 18.7 | point | Rate/s | +0.47% | -0.41% to +1.36% | pass |
| 18.7 | range | p50 | +0.00% | -0.17% to +0.00% | pass |
| 18.7 | range | p95 | +0.37% | -1.02% to +1.53% | inconclusive |
| 18.7 | range | p99 | -1.19% | -3.77% to +1.47% | pass |
| 18.7 | range | Rate/s | +0.68% | +0.14% to +1.26% | pass |
| 18.7 | join | p50 | -0.00% | -0.18% to +0.05% | pass |
| 18.7 | join | p95 | -0.04% | -1.41% to +1.30% | inconclusive |
| 18.7 | join | p99 | -2.46% | -5.58% to +0.81% | pass |
| 18.7 | join | Rate/s | +0.77% | -0.05% to +1.54% | pass |
| 19.0 | point | p50 | +0.00% | +0.00% to +0.21% | pass |
| 19.0 | point | p95 | +0.42% | -0.00% to +1.21% | inconclusive |
| 19.0 | point | p99 | -2.64% | -4.77% to +1.10% | pass |
| 19.0 | point | Rate/s | +0.10% | -0.37% to +0.65% | pass |
| 19.0 | range | p50 | +0.00% | -0.18% to +0.00% | pass |
| 19.0 | range | p95 | -0.30% | -1.04% to +0.48% | pass |
| 19.0 | range | p99 | -1.80% | -3.49% to +0.56% | pass |
| 19.0 | range | Rate/s | -0.23% | -0.67% to +0.23% | pass |
| 19.0 | join | p50 | +0.00% | +0.00% to +0.16% | pass |
| 19.0 | join | p95 | +0.38% | -0.47% to +1.35% | inconclusive |
| 19.0 | join | p99 | -0.18% | -2.31% to +3.40% | inconclusive |
| 19.0 | join | Rate/s | -0.75% | -1.63% to -0.07% | inconclusive |
