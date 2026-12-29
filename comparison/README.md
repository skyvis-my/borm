# Prepared reads on pgbench data

Run `make compare-pg` from the repository root with Blood 0.0.25, Bun
and PostgreSQL 17, 18 and 19 including pgbench. Set `PG17_BIN`, `PG18_BIN` and
`PG19_BIN` to override Homebrew or Debian paths. The runner creates a fresh
loopback cluster per version and removes it on exit. It does not use a project
database. Results, raw nanosecond samples and an HTML chart go in
`build/comparison/`. Copy this directory before repeating a run.

## Recorded run

The December 29, 2026 [results](measurements/results.md) were measured on Apple M4 Pro with Bun 1.5.0, Drizzle ORM 0.45.4
using its Bun SQL adapter, and a Blood 0.0.25 release binary. The
[compressed samples](measurements/samples.tar.gz) contain exact SQL, trial order, client
and server versions and all 324,000 timings. To regenerate the tables from
the repository root, run

```sh
mkdir -p build/comparison
tar -xzf comparison/measurements/samples.tar.gz -C build/comparison
blood build compare_pg.report.main --release -o build/compare-report
./build/compare-report
```

- The standard scale-one pgbench dataset has 100,000 accounts, ten tellers
  and one branch. Balances use `(aid * 31) % 100000` followed by vacuum and
  analyze. The join reads the single branch, so this is a small join test.
- Drizzle generates the SQL once. All arms use that text and the same
  deterministic account sequence. Each arm starts a new process with one
  local connection, one outstanding query and prepared statement reuse.
  Each of six client orderings runs twice. Each workload warms for 200 reads
  before 1,000 measured reads per trial. Workload order is fixed.
  New sample files record the client sequence in each trial's `order` field.
- Timing covers bind construction through result delivery. Every row and
  balance is checked after timing. PostgreSQL returns text. Blood reads
  native driver rows and Drizzle materializes JavaScript objects. This
  compares client stacks, not just ORM dispatch. The raw and Borm
  paths share the same connection setup, parameter type and cache key.
  Borm uses a planned statement. SQL generation, startup and connection
  establishment are outside the measurement.
- Each latency is the median of 12 nearest-rank trial percentiles. For
  the overhead gate, calculate the p95 ratio within each trial before
  taking the median. This can differ from dividing the two latency columns.
  Resample the 12 paired changes 10,000 times with a fixed seed to get a
  percentile 95% interval. A pass requires the upper bound to be at most
  +1%. An interval crossing +1% is inconclusive.
- Runs use a shared development machine, warm local data and no TLS.
  Rates are latency-derived estimates. This run does not qualify concurrent
  throughput, writes, large results or the full performance contract.

## Isolating the prepared query wrapper

Run `make parity-pg` to measure just raw Blood pg and Borm. It exits
unsuccessfully if any p95 interval fails to establish the +1% budget.
[Paired results](measurements/parity.md) use the same SQL, binds and pgbench data as the
three-client run. Use the [paired samples](measurements/paired.tar.gz) to reproduce
the statistics without PostgreSQL.

```sh
mkdir -p build/comparison
tar -xzf comparison/measurements/paired.tar.gz -C build/comparison
blood build compare_pg.parity.main --release -o build/compare-parity
./build/compare-parity --gate
```

For a larger independent run, set `BLOCKS` in [stats.blood](analysis/stats.blood)
to 800 before running `make parity-pg`. Keep each run’s output separate.
Restore 200 before replaying the archived samples. The runner and report
use the same block count. Only p95 determines the exit status.

In an earlier run, the raw pg client alone varied substantially between processes.
For example, PostgreSQL 19 branch join p95 spanned 36.792–59.791 µs over
12 raw trials. The median absolute change between consecutive raw p95s
was 9.18%, comparable to the apparent +9.05% Borm change. Those trials
cannot isolate the cost of the wrapper. The exact source of individual
scheduling or server delays was not measured.

In the paired run, one release binary shares one connection and statement
cache between both arms. Every key runs twice. Order alternates AB, BA,
reversing the initial arm on alternate blocks. Both arms pay for parameter
construction and driver decoding. Every balance and row count is checked
outside the timer. Each workload warms 200 pairs then collects 200 blocks
of 1,000 pairs. The gate uses the median of the within-block percentile
changes and a 10,000-resample paired block bootstrap with seed 271828.
Intervals are per comparison, assuming representative blocks. Rate is
the reciprocal of mean timed latency, excluding validation. Thresholds
are +0.5% p50, +1% p95, +2% p99 and −1% rate. Rounding is for display only.
The Blood reports use Blood's seeded random stream for the bootstrap.
Archived confidence bounds can differ slightly when regenerated.

The prepared `bf_postgres.query` passes the SQL and precomputed hash directly
to `pg.Conn.query`. On this Apple Silicon host, compiling the original
Blood 0.0.25 release IR shard containing `compare_pg.main` with Clang
`-O3 -S` showed both branches calling the same `pg.run_extended` symbol
directly. Adding an explicit inline hint produced identical assembly, so
no hint was retained. This does not cover `query_sql`, which scans and
hashes SQL on each call, or higher-level builders, pools and hydration.
