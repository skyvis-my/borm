# Local dialect and performance checks

Use Blood 0.0.27 and Python 3.10+ from the checkout root. Fetch locked
dependencies with `blood pkg fetch`. The full run needs PostgreSQL 17, 18 and
19, MySQL 8.0, SQLite, jq, Node.js, workerd and wasm-ld. Select the PostgreSQL
binaries with PG17_BIN, PG18_BIN and PG19_BIN. Set MYSQL_80_BIN for MySQL and
BLOOD_WASM_LD for the Wasm linker when they are outside the usual locations.
Keep workerd and the default PostgreSQL tools on PATH.

For the complete run, use `make certify-local`. It runs the matrix tests,
certification and both benchmark suites in sequence, then writes
`build/local-certification.md` and `build/local-evidence.tar.gz`. The archive
contains the matrix, the raw measurements, the thresholds and the performance
reports. The measurements use the current checkout, including uncommitted
edits. The recorded Git SHA identifies the base commit.

## Coverage

```sh
make matrix-tests
make dialect-matrix MATRIX_FLAGS='--plan --out-dir build/planned'
make dialect-matrix
```

The last command writes JSON and Markdown to `build/dialect-matrix`. Each
invocation is reused for every cell it supports. Check each cell's subject,
command, exit code and output. A shared target failure affects every cell that
depends on it. The script exits nonzero on a failed or unverified applicable
cell or a toolchain mismatch. Plan mode lists commands without running them.

The matrix covers 18 capabilities across four dialects. Seven runtime
combinations are inapplicable. Only D1 targets a Worker and a Wasm build.
D1 has no native executable. The other 65 cells distinguish the following
evidence.

- **live-target** means the named project command succeeded. Scope follows
  the subject. Rendering, compiler rejection tests and a live server query
  each prove different things.
- **engine-only** means a disposable SQL fixture verified database behavior.
  It cannot certify a typed adapter. In particular, a join probe exercises
  relationship SQL independently of Borm's loader.
- **unverified** means there was no qualifying result. A SQLite stand-in
  cannot verify D1. A failed command remains a failure.

`make cert-d1` starts a loopback Worker with temporary storage, applies a
Borm CLI migration, captures and compares schema SQL on replay, runs generated
SQLite SQL against the binding, checks the catalog and exercises the Wasm
harness. Some workerd releases deny sqlite_version(). The probe records
that exact restriction separately from the workerd version. This local
exercise makes no hosted calls. The D1 and MySQL generated-query probes
check the same expected row for a bound email lookup. Run `make mysql-native`
to exercise the generated typed decoder against MySQL and check that it
rejects reordered columns, incompatible types and unexpected nullability.

## Release measurements

Run these commands sequentially on an otherwise idle machine. Both use
disposable local databases. They replace the corresponding build outputs.

```sh
make bench-matrix
make bench-d1
```

The PostgreSQL run builds the release benchmark, checks the analyzer against
synthetic fixtures and writes individual performance verdicts in
`build/bench-{17,18,19}/report.json`. Inspect the verdict in each report. A
successful measurement command means analysis completed, and can coexist
with a performance FAIL. To enforce a gate, run
`build/analysis --dir build/bench-19` for the selected major. It exits 1 on
failure and 2 on an inconclusive result. The same comparisons can be rebuilt
from saved samples with `benchmarks/scripts/bench-reports`.

The paired-round table in `build/workloads.md` and individual request
overheads in the JSON reports use different estimators. Read the
[benchmark methodology](../../benchmarks/README.md) before comparing them.
`build/d1-summary.json` describes the local Worker batch, including loopback
HTTP. None of these numbers estimates production service latency.

For a longer local run, use `BF_BENCH_ITERATIONS=300 make bench-matrix`.
This keeps the seven rounds, ten warmups, workload definitions and thresholds
unchanged. The default is 60 measured calls per arm per workload per round.
Avoid running builds alongside the timed phase. More samples cannot correct
for a busy host.

The local evidence report also lists median allocations and heap byte
deltas per call for the typed raw driver and Borm. These execution counters
exclude shared planning. A smaller heap delta does not establish a lower
peak RSS or a latency pass.
