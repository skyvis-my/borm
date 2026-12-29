# bf_stream — cursor fold vs buffered query vs COPY streaming

One seeded table, one connection, three read paths over the same projection, timed with equal work
enforced. Reports time to first row, total duration, and the counts that prove the paths read the
same thing.

| Arm | API | Measured unit |
|---|---|---|
| `cursor_fold` | `bf_postgres.Cursor.open` + `Cursor.fold` | one `FETCH` per `BF_STREAM_BATCH` rows |
| `buffered` | `bf_postgres.query` | one whole result set (nothing is folded before it lands) |
| `copy_stream` | `bf_postgres.copy_out_stream` | one `CopyData` payload, as the server frames it |

## Run

```sh
blood build bf_stream.main --release -o build/bf-stream
tools/database/with-postgres --tcp benchmarks/scripts/bench-stream            # interleaved matrix
tools/database/with-postgres --tcp benchmarks/scripts/bench-stream single     # one arm per process, for RSS attribution
tools/database/with-postgres --tcp benchmarks/scripts/bench-stream copy       # one named arm
make bench-stream-rss                                   # builds, then ./benchmarks/scripts/stream-rss
```

`benchmarks/scripts/bench-stream` requires the disposable cluster env (`PGDATA`, `BORM_TEST_URL`) that
`tools/database/with-postgres --tcp` sets, creates the `bf_stream` database, and runs
`BF_STREAM_MODE=all … verify` before any timed pass.

## Knobs

All from the environment, so one binary serves every run shape.

| Variable | Default | Meaning |
|---|---|---|
| `BF_PG_URL` | required | must be loopback and point at `/bf_stream?sslmode=disable` |
| `BF_STREAM_MODE` | `all` | `all`, `cursor`, `buffered`, `copy` |
| `BF_STREAM_ROWS` | `20000` | rows seeded, 1..5,000,000 |
| `BF_STREAM_BATCH` | `1000` | cursor `FETCH` size |
| `BF_STREAM_ROUNDS` / `BF_STREAM_ITERATIONS` / `BF_STREAM_WARMUP` | `3` / `20` / `3` | repeats; warmup cells are run but not recorded |
| `BF_STREAM_SEED` | `20261229` | seeds the data and the per-round arm rotation |
| `BF_STREAM_OUT` | `build/stream` | record directory |
| `BF_PG_VERSION`, `BF_BLOOD_VERSION`, `BF_STREAM_HOST`, `BF_STREAM_GIT_SHA`, `BF_STREAM_GIT_DIRTY` | unset | provenance copied into the manifest; `bench-stream` sets the tree state from `git status` |

## Output

`build/stream/<label>/`: `summary.txt` (per-arm p50/p95 for first-row and total, plus each arm
against `buffered`), `samples.jsonl` (one JSON line per timed cell: `first_ns`, `total_ns`, `rows`,
`bytes`, `units`, `hash`, `sum`, `tag`, `bad`, `ok`/`kind`/`why`), `manifest.json` (config,
provenance, RSS start/end/peak, wall time, equal-work tally).

Exit status is nonzero if any cell failed or any equal-work check mismatched.

## Equal work

Every arm folds rows through the same `Feed.row`, with the same decimal parsing and no string
intermediates, so `rows`, `hash`, `sum` and `bytes` must match within each iteration. `units` and the
driver's COPY row count (`tag`) are recorded per arm as cross-checks, never compared across arms —
they *should* differ, that is the point of the test.

`schema.blood` seeds `label` values that need no `COPY` text escaping and refuses to run otherwise, so
the byte-level `COPY` line parser is unambiguous. `verify` runs the three paths against a small table
and asserts only the checks.

## Reading the numbers

- The `copy_stream` arm parses `COPY` text in the sink. That parsing is part of the measured path, and
  it is why the three arms are given identical work rather than identical syscalls.
- `peak_rss` inside a process is only attributable to one arm when the process ran one arm — hence
  `single`. Externally: `/usr/bin/time -l build/bf-stream bench` with `BF_STREAM_MODE=copy`.
- Single connection, no pool, no concurrency. This measures read shape, not server throughput; use
  `benchmarks/scripts/benchmark` and `make bench-matrix` for those.
- No PostgreSQL major is pinned here (unlike `benchmarks/scripts/benchmark`); the version actually used is recorded.

## Tests

`blood test -k bf_stream` — 19 pure-logic tests over the shared sink: `COPY` lines split at every byte
offset, malformed and truncated payloads, `NULL` sentinels, cells-vs-`COPY` hash equality, arm
rotation, percentiles, formatting.
