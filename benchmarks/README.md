# Workload measurements

[Matched round results](results.md) · [Recorded samples](samples.tar.gz)

The archived run **does not establish parity**. The individual request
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

Five arms use a shared single-connection pool. The manifest records
`balanced-five-v1`. In every 20 timed iterations each arm occupies each
position four times and follows each other arm four times within a cell.
The seed and round determine the order. Warmup runs separately. Earlier
runs rotated a fixed sequence, which kept most neighbors together.
The optional dynamic filter now alternates between NULL and a bound score
on successive appearances. Older samples always bound the score. These
changes limit direct timing comparisons with the archive.

Each cell shares
one rendered plan and its measured planning cost. Render validation is
outside the timer. The raw and Borm paths both use automatic prepare,
the same statement hash, ordered wire values and typed row shapes.
The raw baseline converts each row into a vector of optional strings.
Borm uses its integer binder and reads required fields directly with
`bf_postgres.text_i64`, `text_bool` and `text_str`. Both arms materialize
the full typed result before checksumming it. The Borm arm executes
bf_postgres.query, exec and Batch.run. Short calls use inline parameter
arrays for one to four binds and six-field inserts. The transaction case uses driver BEGIN and COMMIT on both sides. The SQL
builder paths use sql.pg with preparation forced off or on. The fifth
arm omits typed decoding to help assess noise. Nested results use the
benchmark SQL shape. This does not time generated models or the full
relation loader. Memory counters cover execution only.

The archived samples predate the direct decoder and used the same decoder
on both paths. Each major contributed 25,200 timed samples from 1,000 synthetic users,
5,000 orders, 100-row bulk writes and a 1,000-row wide read. The manifest
records the source base before integration. The measured harness included
the uncommitted Borm adapter integration. All arms completed and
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

## Concurrent pool sizing

Run `make pool-sweep` with Node 22+, sqlite3 and the same database binaries,
Wasm linker and workerd used by `make chaos`. Results go to
`build/pools/<adapter>-<version>.json`. To repeat the longer validation
at the [recorded sizes](pool-profile.json), run
`BF_POOL_PROFILE=benchmarks/pool-profile.json make pool-sweep`.
Replay requires an exact match for the adapter and engine version.

The driver keeps 128 logical clients outstanding, with a FIFO queue and
one in-flight lookup per slot. Each native slot is a persistent Blood
process with a dedicated connection. PostgreSQL uses a one-connection
`sql.pg.Pool` inside each process, so the reported size is the total
connection budget across processes. MySQL uses the disposable local
socket. SQLite uses read-only handles on a shared file. D1 uses a limit
on parallel HTTP requests to the local Wasm worker. The D1 version is
the workerd build. Cloudflare manages the underlying connections.

Each size gets a warmup and three measured trials of 4,096 lookups
(1,024 for D1). Among sizes within 10% of peak median throughput, choose
the smallest with median p95 latency within 15% of the fastest p95 in
that group. Reopen the selected pool and run three trials with four times
as many requests. Every lookup checks its result. Timing includes queueing,
IPC or HTTP, and adapter work. Startup and warmup are excluded.

These profiles cover repeated indexed reads on this host. The serial
comparison keeps its existing pool. For a deployment, reserve server
capacity for other workloads and divide the connection budget across
replicas. Rerun with representative writes, network latency and contention
before applying these sizes to a different workload.
