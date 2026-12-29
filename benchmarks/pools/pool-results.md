# Local read concurrency results

128 callers on a 14-core Apple Silicon host, Blood 0.0.25. Each row is an independent run. The slot count is the aggregate connection limit, or HTTP concurrency for D1. Throughput and queue-inclusive p95 are medians of three fresh validation trials. See [method and replay](../README.md#concurrent-pool-sizing).

| Adapter | Engine version | Slots | One slot req/s | Validation req/s | p95 ms | Requests per validation trial |
|---|---|---:|---:|---:|---:|---:|
| bf_postgres | 17.12 | 16 | 17,920 | 108,048 | 1.295 | 16,384 |
| bf_postgres | 18.7 | 48 | 22,400 | 121,433 | 1.141 | 16,384 |
| bf_postgres | 19.0 | 16 | 19,634 | 118,051 | 1.156 | 65,536 |
| d1 | 2026-12-17 | 8 | 3,658 | 6,406 | 34.940 | 16,384 |
| mysql | 8.0.46 | 8 | 27,733 | 77,142 | 1.771 | 16,384 |
| pg_raw | 17.12 | 32 | 16,500 | 123,231 | 1.132 | 65,536 |
| pg_raw | 18.7 | 32 | 20,304 | 120,934 | 1.152 | 16,384 |
| pg_raw | 19.0 | 16 | 16,011 | 117,941 | 1.155 | 65,536 |
| pg_raw_typed | 17.12 | 64 | 9,286 | 95,207 | 1.440 | 16,384 |
| pg_raw_typed | 18.7 | 16 | 23,097 | 114,888 | 1.178 | 16,384 |
| pg_raw_typed | 19.0 | 48 | 20,607 | 119,159 | 1.245 | 16,384 |
| sql_pg_prepared | 17.12 | 16 | 8,298 | 102,486 | 1.404 | 16,384 |
| sql_pg_prepared | 18.7 | 16 | 21,184 | 114,345 | 1.188 | 16,384 |
| sql_pg_prepared | 19.0 | 16 | 19,803 | 117,409 | 1.159 | 65,536 |
| sql_pg_text | 17.12 | 64 | 11,914 | 88,866 | 1.897 | 16,384 |
| sql_pg_text | 18.7 | 32 | 17,585 | 112,570 | 1.308 | 16,384 |
| sql_pg_text | 19.0 | 32 | 18,277 | 111,133 | 1.320 | 16,384 |
| sqlite | 3.55.0 | 16 | 64,084 | 143,138 | 1.012 | 16,384 |

For pg_raw on 17 and 19, sql_pg_prepared and bf_postgres on 19, and local D1, the first validation ran more than 20% below peak sweep throughput. The table uses a second sweep with four times the requests per trial for these cases. Other machine activity can shift the selected size. Compare measurements within a row because adapters use different query shapes and transports.
