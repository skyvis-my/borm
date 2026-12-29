# Mixed workload replay

December 29, 2026. 128 callers, Blood 0.0.25, Apple M4 Pro. Median requests per second and queue-inclusive p95 across three trials per mix. [Method and limits](../README.md#mixed-reads-and-writes). D1 uses local workerd and an HTTP concurrency limit. SQLite uses one handle after errors with concurrent handles.

| Adapter | Version | Slots | 80/20 req/s | p95 ms | 50/50 req/s | p95 ms |
|---|---|---:|---:|---:|---:|---:|
| pg_raw | 17.12 | 16 | 58,374 | 3.623 | 73,794 | 2.353 |
| pg_raw_typed | 17.12 | 16 | 82,564 | 2.024 | 80,061 | 1.862 |
| sql_pg_text | 17.12 | 32 | 79,693 | 2.049 | 31,537 | 12.683 |
| sql_pg_prepared | 17.12 | 48 | 98,902 | 1.567 | 86,708 | 1.817 |
| bf_postgres | 17.12 | 16 | 100,905 | 1.465 | 84,429 | 1.842 |
| pg_raw | 18.7 | 16 | 94,080 | 1.789 | 50,293 | 4.104 |
| pg_raw_typed | 18.7 | 48 | 90,708 | 1.898 | 81,847 | 1.95 |
| sql_pg_text | 18.7 | 32 | 45,186 | 4.885 | 62,476 | 3.366 |
| sql_pg_prepared | 18.7 | 48 | 66,421 | 3.165 | 36,999 | 6.964 |
| bf_postgres | 18.7 | 48 | 98,689 | 1.608 | 93,682 | 1.851 |
| pg_raw | 19.0 | 48 | 54,504 | 5.127 | 49,858 | 4.963 |
| pg_raw_typed | 19.0 | 80 | 75,321 | 2.761 | 53,552 | 6.819 |
| sql_pg_text | 19.0 | 80 | 77,891 | 2.233 | 60,235 | 5.963 |
| sql_pg_prepared | 19.0 | 64 | 64,292 | 3.566 | 28,129 | 9.26 |
| bf_postgres | 19.0 | 80 | 48,313 | 6.229 | 35,400 | 8.306 |
| mysql | 8.0.46 | 64 | 26,755 | 14.858 | 20,731 | 13.541 |
| sqlite | 3.55.0 | 1 | 195 | 809.292 | 88 | 1800.223 |
| d1 | 2026-12-17 | 32 | 829 | 421.561 | 1,495 | 236.567 |
