# Workload measurements

[Matched round results](results.md) · [Recorded samples](samples.tar.gz)

The broader suite **does not establish parity**. The individual request
diagnostic returned FAIL on each major. The matched round intervals are
also wide and some exceed the budget. For example, PostgreSQL 17 SELECT 1
showed +8.72% median p95 change with a +3.17% to +12.78% interval.
The [longer paired benchmark](../comparison/parity.md) covers three
specific prepared reads with a different dataset and protocol.

## Run from the workspace root

Use Blood 0.0.25. Install the PostgreSQL binaries for
17, 18 and 19, setting PG17_BIN, PG18_BIN and PG19_BIN as needed.

```sh
make bench-matrix
blood run bf_analysis.main -- --dir build/bench-19 --json build/bench-19/report.json
make bench-resources
make bench-d1
```

The matrix builds a release executable and uses tools/with-postgres to
create and remove a loopback cluster for each major. The benchmark
recreates its tables in a dedicated bf_matrix database. To run just one
major, put its bin directory first on PATH and run `make benchmark`.
Use BF_BENCH_ROUNDS, BF_BENCH_ITERATIONS and BF_BENCH_WARMUP to adjust
the default 7 rounds, 60 samples and 10 warmups per round.
The matrix target tests correctness and writes build/workloads.md.
The separate analyzer exits 1 on failure or 2 for inconclusive results.
To replay the archived measurements, extract the tarball into a fresh
directory and pass its path to the summary command from the workspace root.

```sh
recorded=$(mktemp -d)
tar -xzf benchmarks/samples.tar.gz -C "$recorded"
blood run bf_reports.main -- summary "$recorded"
```

## What is timed

Five arms rotate on a shared single-connection pool. Each cell shares
one rendered plan and its measured planning cost. Render validation is
outside the timer. The raw and Bloodflow paths both use automatic prepare,
the same statement hash, parameters and hand-written typed row decoder.
The Bloodflow arm executes bf_postgres.query, exec and Batch.run. The
transaction case uses driver BEGIN and COMMIT on both sides. The SQL
builder paths use sql.pg with preparation forced off or on. The fifth
arm omits typed decoding to help assess noise. Nested results use the
benchmark SQL shape. This does not time generated models or the full
relation loader. Memory counters cover execution only.

Each major contributed 25,200 timed samples from 1,000 synthetic users,
5,000 orders, 100-row bulk writes and a 1,000-row wide read. The manifest
records the source base before integration. The measured harness included
the uncommitted Bloodflow adapter integration. All arms completed and
the analyzer found zero equal-work mismatches on each major.

The summary compares nearest-rank percentiles within matched rounds,
then reports median changes with 10,000 round resamples for p95 (seed
271828 with Blood's seeded random generator). The rate uses the reciprocal
of mean timed latency. The
diagnostic analyzer instead computes percentiles of individual call
ratios. This is sensitive to single-call jitter. Its p95 is **not** the
ratio of two p95 latencies. Keep the two reports separate.

## D1 and resources

The PostgreSQL workload named d1_batch is a five-statement PG pipeline.
For an actual local D1 binding, make bench-d1 requires wasm-ld, Node and
workerd on PATH. It measures 200 atomic batches of three inserts after
20 warmups, including local HTTP transport and Worker verification. Reset
statements are outside the timer. The recorded local p95 was 1.629 ms.
The D1 Wasm module was 65,545 bytes. No remote D1 service was contacted.

On the Apple M4 Pro test host the native benchmark executable was
2,012,258 bytes. The isolated build took 2.679 s with a fresh Blood store,
0.107 s unchanged and 0.194 s after a comment edit. The standard library
is precompiled. Median startup across 25 help invocations was 3.162 ms.
See resources.json for timings and each cold.txt for pool setup, first
query time and RSS. These are local observations, not deployment estimates.
