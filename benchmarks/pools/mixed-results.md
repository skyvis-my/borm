# Mixed workload replay

128 callers, Blood 0.0.25, Apple M4 Pro. Median requests per second and queue-inclusive p95 across three trials per mix. [Method and limits](../README.md#mixed-reads-and-writes). D1 uses local workerd and an HTTP concurrency limit. SQLite uses one handle after errors with concurrent handles.

| Adapter | Version | Slots | 80/20 req/s | p95 ms | 50/50 req/s | p95 ms |
|---|---|---:|---:|---:|---:|---:|
| pg_raw | 17.12 | 16 | 39,350 | 8.618 | 42,575 | 6.429 |
| pg_raw_typed | 17.12 | 16 | 69,299 | 2.597 | 83,441 | 1.738 |
| sql_pg_text | 17.12 | 32 | 110,112 | 1.302 | 96,822 | 1.597 |
| sql_pg_prepared | 17.12 | 48 | 99,843 | 1.49 | 90,178 | 1.836 |
| bf_postgres | 17.12 | 16 | 90,047 | 1.706 | 48,366 | 6.644 |
| pg_raw | 18.7 | 16 | 76,800 | 2.325 | 76,120 | 2.537 |
| pg_raw_typed | 18.7 | 48 | 92,465 | 1.63 | 81,852 | 2.012 |
| sql_pg_text | 18.7 | 32 | 71,451 | 1.674 | 76,630 | 2.168 |
| sql_pg_prepared | 18.7 | 48 | 96,930 | 1.614 | 86,154 | 1.86 |
| bf_postgres | 18.7 | 48 | 88,126 | 2.243 | 82,932 | 1.878 |
| pg_raw | 19.0 | 48 | 59,569 | 3.31 | 79,092 | 2.734 |
| pg_raw_typed | 19.0 | 80 | 103,587 | 1.533 | 91,298 | 1.788 |
| sql_pg_text | 19.0 | 80 | 91,611 | 1.876 | 76,718 | 2.83 |
| sql_pg_prepared | 19.0 | 64 | 78,126 | 2.63 | 82,795 | 1.972 |
| bf_postgres | 19.0 | 80 | 66,509 | 3.353 | 84,087 | 2.209 |
| mysql | 8.0.46 | 64 | 63,880 | 4.467 | 54,325 | 5.764 |
| sqlite | 3.55.0 | 1 | 241 | 631.874 | 101 | 1415.929 |
| d1 | 2026-12-17 | 32 | 4,089 | 45.572 | 3,832 | 51.266 |
