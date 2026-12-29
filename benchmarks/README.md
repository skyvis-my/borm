# Workload measurements

[Matched round results](reports/results.md) · [Recorded samples](reports/samples.tar.gz)

The archived run **does not establish parity**. The individual request
diagnostic returned FAIL on each major. The matched round intervals are
also wide and some exceed the budget. For example, PostgreSQL 17 SELECT 1
showed +8.72% median p95 change with a +3.17% to +12.78% interval.
The [longer paired benchmark](../comparison/measurements/parity.md) covers three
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

The matrix builds a release executable and uses tools/database/with-postgres to
create and remove a loopback cluster for each major. The benchmark
recreates its tables in a dedicated bf_matrix database. To run just one
major, put its bin directory first on PATH and run `make benchmark`.
Use BF_BENCH_ROUNDS, BF_BENCH_ITERATIONS and BF_BENCH_WARMUP to adjust
the default 7 rounds, 60 samples and 10 warmups per round.
The matrix target tests correctness and writes build/workloads.md.
Use `make bench-gate` to run a fresh matrix with strict enforcement.
The gate rejects differences in recorded build, host or workload settings
between majors. Two dirty trees at the same commit can still differ.
To check saved samples, run `benchmarks/scripts/bench-reports --gate` to
require PASS on all three versions. It writes all reports before exiting
with 1 for a failed budget or 2 for a gap or inconclusive result. A failure
takes precedence when versions disagree. Use fresh samples from the same
checkout. The command analyzes existing samples without starting servers.
To replay the archived measurements, extract the tarball into a fresh
directory and pass its path to the summary command from the workspace root.

```sh
recorded=$(mktemp -d)
tar -xzf benchmarks/reports/samples.tar.gz -C "$recorded"
blood run bf_reports.main -- summary "$recorded"
```

## Recording what a run measured

Each manifest records the commit (`git_sha`) and, separately, the working-tree
state (`git_dirty`: `clean`, `dirty` or `unknown`) that the run script reads
from `git status --porcelain`. A commit names the sources only for an
unmodified tree, so the fields stay apart and the analyzer keeps both in the
report identity. A comparison lists a changed tree state as environment drift
and warns when either side was built from a modified or unrecorded tree, since
its numbers cannot be attributed to its SHA. The archived samples in this
directory predate the field, and so render as unrecorded, along with any run
whose script did not export the variable.

## Separate WAL allocation from steady-state writes

Run `BF_BENCH_WARM_WAL=1 make bench-matrix` to prepare reusable PostgreSQL
write-ahead log (WAL) segments on each disposable cluster. The default
run includes first-use segment allocation. Keep both results when diagnosing
slow writes. The optional run measures how much of the delay persists
after PostgreSQL has files available to recycle.

Before loading fixtures, the helper sets a 512 MiB minimum WAL retention
target, creates 24 restore points with segment switches and checkpoints
once. Allow roughly 400 MiB of extra temporary disk space per cluster.
The manifest records the number of preparatory switches in `wal_prepared`.
Larger workloads can still exhaust the recycled files. WAL zeroing, fsync,
synchronous commits, SQL, and performance limits stay unchanged. The
cluster and its settings are discarded after the run. Pipeline, load,
chaos and test invocations skip this preparation.

## What is timed

Five arms use a shared single-connection pool. The manifest records
`balanced-five-v1`. In every 20 timed iterations each arm occupies each
position four times and follows each other arm four times within a cell.
The seed and round determine the order. Warmup runs separately.
The runner buffers the five timed records for one cell, then writes them
in execution order. This keeps JSON encoding and output buffer growth
between cells. Live heap readings include any pending records. Earlier
runs rotated a fixed sequence, which kept most neighbors together.
The optional dynamic filter now alternates between NULL and a bound score
on successive appearances. Older samples always bound the score. These
changes limit direct timing comparisons with the archive.

For `dynamic_filters`, the top-level SQL and bind fields describe iteration
zero for compatibility. Use `variants[variant_cycle[iter % variant_cycle.length]]`
with the recorded sample's `iter` to recover the actual layout. The eight-step
cycle has four SQL forms and five bind layouts. The optional score uses
`null_positions: [1]` for SQL NULL and an empty list for a bound integer.
Positions are one-based. Fixed workloads have empty variant lists.
Archived manifests without these fields only provide an example.

Each cell shares one rendered plan and its measured planning cost.
`Stmt.ordered` takes ownership of the SQL and checks placeholder order
and arity in one scan. All arms read the same statement text. Independent
render validation through the SQL builder is
outside the timer. The raw and Borm paths both use automatic prepare,
the same statement hash, ordered wire values and typed row shapes.
The raw baseline converts each row into a vector of optional strings.
Borm reads the driver's text fields directly and updates the checksum
and payload size as it decodes each typed row. It consumes a single row
directly. For multiple rows it stores the entire typed result in a reusable
vector per projection, then clears the vector and retains its capacity.
The two raw paths and Borm reuse the worker's empty statement-results
vector after each successful measurement. Each arm still produces and
checks every statement outcome. Borm uses `bf_postgres.query`, `exec` and
`Batch.run_checked`. Each sequential worker reuses a
`bf_postgres.TextParams` buffer for non-pipelined statements. Reset and
encoding of every value run inside the timer. Storage retained from warmup
does not count as a fresh allocation. Pipelines own their parameters. The transaction case uses driver BEGIN and COMMIT on both sides. The SQL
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
at the [recorded sizes](pools/pool-profile.json), run
`BF_POOL_PROFILE=benchmarks/pools/pool-profile.json make pool-sweep`.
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

## Mixed reads and writes

Run `make pool-mixed` for new samples, or `make pool-mixed-verify` to replay
[the mixed defaults](pools/mixed-pools.json). The same local binaries
and environment variables as the read sweep are required. Each trial has
128 outstanding callers. Every fifth request writes in the 80/20 trial,
and every second request writes in the 50/50 trial. Reads use a stable
indexed key. Each write is a separate autocommit insert into a disposable
table. D1 inserts a user with a unique ID. The harness verifies the write
acknowledgement and checks the total persisted rows after the run.

Each candidate runs three trials of 1,000 operations per mix, followed by
three 4,000-operation trials per mix at the selected size. SQLite uses
200 and 800 operations respectively, and queues the mixed workload on one handle.
Trials with eight competing writers failed, and serializing writes alone
still produced errors with concurrent readers on separate handles. The read-only profile remains
separate. Include queue time when interpreting the recorded p95.

Keep each sweep's JSON files in a separate directory. Run
`node benchmarks/pools/mixed-profile.mjs build/mixed-first build/mixed` to
combine runs. Each size is scored by its worst throughput relative to the
peak for each mix and run, and its worst p95 relative to that mix's best
p95. Among sizes within 10% of the best throughput score, choose the
smallest within 15% of the best remaining latency score.

### Applying the limits

Use `bf_postgres.Pool.open_mixed(url, server_version, budget)` for the
native PostgreSQL pool. It retains full session resets. Existing explicit
pool configurations take precedence by continuing to use `Pool.open`.
For external connection managers, import `mixedLimit` from
[the adapter helper](pools/mixed-pools.mjs) and pass the adapter
key, exact version and available per-instance budget. It rejects untested
versions. Share one `sqliteWriter()` queue per file within the process.
The D1 limit is concurrent requests per instance on the measured workerd
build. It does not configure Cloudflare's internal pool.

Allocate the server budget across replicas and applications before using
these limits. The native benchmark uses one persistent connection per
process, with IPC and request queueing included. The five PostgreSQL arms
use sql.pg underneath, including the bf_postgres query path. Measurements
do not include the full reset cost of a shared native pool. These local
starting points assume independent inserts, without hot-row updates,
long transactions, remote network latency or production durability settings.

## Paired pipeline experiment

Run `BF_BENCH_ITERATIONS=300 make bench-pipeline` for eight rounds on
disposable PostgreSQL 17–19 clusters. Keep BF_BENCH_ROUNDS even to balance
which mode goes first for every input. See `build/pipeline/summary.md` and
the three adjacent CSV files. Every pair uses the same prebuilt plan and
checks each statement's rows, changes, byte count and checksum.

Nested reads and JSONB updates take one trip instead of two. Their batched
statements share an implicit transaction, which changes failure semantics.
The five-statement transaction keeps BEGIN and COMMIT separate and takes
three trips instead of seven. Use these paths only when every bind is
available before execution. The equal-trip matrix remains separate.

## Check for execution order effects

When a slow call recurs in the same round, iteration and position, use
`BF_BENCH_ARM_SHIFT` to move the adapters through that position. Values
0 through 4 preserve workload order, inputs and the within-run balancing
rules. The default is 0. Each manifest records `arm_shift`.

Run this from the workspace root with the desired PostgreSQL binaries on
`PATH`. Each invocation uses a fresh disposable cluster. The benchmark
writes to the usual per-version output directory, so archive any previous
results there first.

```sh
set -e
make bench-build
major=$(postgres --version | awk '{print int($3)}')
out=$(mktemp -d build/rotation.XXXXXX)
for shift in 0 1 2 3 4; do
  BF_BENCH_ARM_SHIFT=$shift BF_BENCH_ITERATIONS=300 tools/database/with-postgres --tcp benchmarks/scripts/benchmark
  mkdir "$out/$shift"
  cp "build/bench-$major/manifest.json" "build/bench-$major/samples.jsonl" "$out/$shift/"
done
python3 benchmarks/scripts/rotation-report "$out"
```

The report checks that each adapter occupied each execution slot once
across runs, then shows the slowest call in each run and the combined
throughput per workload. Keep each individual gate verdict. This diagnostic
cannot establish the cause of a stall or replace the performance contract.


## Compare recorded queries

Keep an accepted run and a candidate run in separate directories. Each must
contain `manifest.json` and `samples.jsonl`. Use the same host, PostgreSQL
version, toolchain, workload and schedule for both runs.

```sh
blood run bf_analysis.main -- regression --reference build/before --current build/after --json build/regression.json
```

The report separates extra statements and round trips from changes in SQL,
bind types, result shapes, variants, preparation and paired timing. To compare
database access paths, record a normalized `explain` array on each workload
in both manifests. Omit changing costs, timings and sensitive values. The
analyzer reads supplied plans and never runs EXPLAIN itself.

The [gates](analysis/gates.json) control tolerances. Exit 0 passes, 1 signals
a regression, 2 means inconclusive evidence, and 3 means comparison failed.
A timing comparison cannot establish parity with the direct driver.
