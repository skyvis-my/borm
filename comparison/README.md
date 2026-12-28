# Prepared reads on pgbench data

Run `make compare-pg` from the repository root with Blood 0.0.25, Bun, Python 3.13
and PostgreSQL 17, 18 and 19 including pgbench. Set `PG17_BIN`, `PG18_BIN` and
`PG19_BIN` to override Homebrew or Debian paths. The runner creates a fresh
loopback cluster per version and removes it on exit. It does not use a project
database. Results, raw nanosecond samples and an HTML chart go in
`build/comparison/`. Copy this directory before repeating a run.

## Recorded run

[Results](results.md) on Apple M4 Pro with Bun 1.5.0, Drizzle ORM 0.45.4
using its Bun SQL adapter, and a Blood 0.0.25 release binary. The
[compressed samples](samples.tar.gz) contain exact SQL, trial order, client
and server versions and all 324,000 timings. To regenerate the tables,
extract the archive into `build/comparison` and run `python3 comparison/report.py`.

- The standard scale-one pgbench dataset has 100,000 accounts, ten tellers
  and one branch. Balances use `(aid * 31) % 100000` followed by vacuum and
  analyze. The join reads the single branch, so this is a small join test.
- Drizzle generates the SQL once. All arms use that text and the same
  deterministic account sequence. Each arm starts a new process with one
  local connection, one outstanding query and prepared statement reuse.
  Each of six client orderings runs twice. Each workload warms for 200 reads
  before 1,000 measured reads per trial. Workload order is fixed.
- Timing covers bind construction through result delivery. Every row and
  balance is checked after timing. PostgreSQL returns text. Blood reads
  native driver rows and Drizzle materializes JavaScript objects. This
  compares client stacks, not just ORM dispatch. The raw and Bloodflow
  paths share the same connection setup, parameter type and cache key.
  Bloodflow uses a planned statement. SQL generation, startup and connection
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
