# Paired Bloodflow versus raw Blood pg

Each change is the median of 200 within-block ratios. See [method](README.md).

| PG | Query | Raw p95 µs | Flow p95 µs | p95 change | 95% interval | ≤1% |
|---|---|---:|---:|---:|---:|---|
| 17.12 | point | 86.25 | 84.38 | -0.12% | -0.67% to +0.24% | pass |
| 17.12 | range | 90.04 | 91.67 | -0.15% | -0.55% to +0.13% | pass |
| 17.12 | join | 81.06 | 82.62 | +0.26% | -0.10% to +0.55% | pass |
| 18.7 | point | 103.90 | 103.90 | +0.17% | -0.15% to +0.57% | pass |
| 18.7 | range | 112.58 | 111.44 | -0.02% | -0.40% to +0.33% | pass |
| 18.7 | join | 67.56 | 66.94 | +0.20% | -0.31% to +0.57% | pass |
| 19.0 | point | 95.85 | 97.46 | -0.24% | -0.51% to +0.16% | pass |
| 19.0 | range | 105.10 | 103.65 | +0.36% | -0.07% to +0.67% | pass |
| 19.0 | join | 86.54 | 87.02 | -0.10% | -0.34% to +0.29% | pass |

## All thresholds

| PG | Query | Metric | Change | 95% interval | Gate |
|---|---|---|---:|---:|---|
| 17.12 | point | p50 | -0.19% | -0.42% to +0.05% | pass |
| 17.12 | point | p95 | -0.12% | -0.67% to +0.24% | pass |
| 17.12 | point | p99 | +0.21% | -0.20% to +0.49% | pass |
| 17.12 | point | Rate/s | -0.03% | -0.18% to +0.09% | pass |
| 17.12 | range | p50 | +0.00% | -0.25% to +0.13% | pass |
| 17.12 | range | p95 | -0.15% | -0.55% to +0.13% | pass |
| 17.12 | range | p99 | +0.34% | +0.08% to +0.78% | pass |
| 17.12 | range | Rate/s | -0.05% | -0.13% to +0.07% | pass |
| 17.12 | join | p50 | -0.11% | -0.26% to +0.11% | pass |
| 17.12 | join | p95 | +0.26% | -0.10% to +0.55% | pass |
| 17.12 | join | p99 | +0.04% | -0.38% to +0.33% | pass |
| 17.12 | join | Rate/s | +0.07% | -0.10% to +0.18% | pass |
| 18.7 | point | p50 | -0.15% | -0.41% to +0.00% | pass |
| 18.7 | point | p95 | +0.17% | -0.15% to +0.57% | pass |
| 18.7 | point | p99 | -0.15% | -0.57% to +0.38% | pass |
| 18.7 | point | Rate/s | +0.04% | -0.06% to +0.12% | pass |
| 18.7 | range | p50 | -0.12% | -0.27% to +0.00% | pass |
| 18.7 | range | p95 | -0.02% | -0.40% to +0.33% | pass |
| 18.7 | range | p99 | -0.28% | -0.67% to +0.19% | pass |
| 18.7 | range | Rate/s | +0.06% | -0.04% to +0.20% | pass |
| 18.7 | join | p50 | -0.00% | -0.14% to +0.14% | pass |
| 18.7 | join | p95 | +0.20% | -0.31% to +0.57% | pass |
| 18.7 | join | p99 | +0.23% | -0.31% to +0.82% | pass |
| 18.7 | join | Rate/s | -0.09% | -0.21% to +0.09% | pass |
| 19.0 | point | p50 | +0.23% | +0.00% to +0.37% | pass |
| 19.0 | point | p95 | -0.24% | -0.51% to +0.16% | pass |
| 19.0 | point | p99 | +0.41% | -0.04% to +0.86% | pass |
| 19.0 | point | Rate/s | -0.14% | -0.21% to -0.04% | pass |
| 19.0 | range | p50 | +0.22% | +0.11% to +0.30% | pass |
| 19.0 | range | p95 | +0.36% | -0.07% to +0.67% | pass |
| 19.0 | range | p99 | +0.25% | -0.18% to +0.70% | pass |
| 19.0 | range | Rate/s | -0.08% | -0.16% to +0.05% | pass |
| 19.0 | join | p50 | -0.06% | -0.33% to +0.12% | pass |
| 19.0 | join | p95 | -0.10% | -0.34% to +0.29% | pass |
| 19.0 | join | p99 | +0.05% | -0.37% to +0.60% | pass |
| 19.0 | join | Rate/s | +0.09% | -0.06% to +0.22% | pass |
