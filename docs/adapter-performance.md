# Choosing an adapter execution path

Keep point reads on the ordinary prepared query path. Use the following opt-in APIs when the result, network latency or statement churn dominates. The driver can still buffer a single wide row. Collecting rows inside a callback also increases retained memory.

## PostgreSQL

- Open a `Cursor` on an idle connection for a large bound SELECT. Each fetch costs one round trip. Start with a batch of 1,000 and measure with realistic row widths. A slow reader holds the transaction and connection until it stops.
- Use `Cursor.read` with a decoder returning a Result. For generated rows, use `Cursor.read_described`. It maps the column metadata once per cursor, then presents each row's owned payloads to the decoder. Generate readers with `--pg-wire` or the group's `pg_wire` flag. The [live example](../examples/generated/main.blood) folds five records across three fetches and checks the returned connection. Decoding consumes cells, so retrying a different decoder on the same row is unsafe.
- Use `Pool.fold` for raw row processing on a leased connection. On a connection you own, inspect `is_usable` after cleanup, especially after transport errors. Early termination releases the cursor. A failed rollback can require discarding the connection.
- For exports, `export_table_stream` forwards borrowed text, CSV or binary payloads. `copy_out_binary_stream` assembles tuples across chunks. Binary COPY omits column OIDs. Supply the known projection when using `bf_postgres.binary` readers. Ordinary SELECT results still use the driver's text format.
- For imports, `copy_in_stream` calls a producer with an empty reusable buffer. Return true to send its contents, then false on the next call for EOF. `copy_rows` accepts an existing row collection and encodes chunks of about 64 KiB, finishing the last row in each chunk. Use the producer API when the input itself must be bounded.
- `auto_query_checked` and `auto_exec_checked` pipeline independent bind sets for one planned statement. Zero selects a window of 64. The window bounds requests in flight, while results accumulate across windows. Earlier windows can commit before later errors. Use a transaction when the group must commit together.
- Keep one `Adaptive` per connection for a mixed workload of hot and infrequent statements. `Adaptive.query` and `Adaptive.exec` decide when to admit a statement to the prepared cache. The ordinary query API remains available for known hot statements.

## Bulk writes

`bf_mutations.Insert.plan` returns a backend-specific plan. The caller dispatches the plan to its adapter and manages the transaction. Inspect `needs_transaction()` before executing chunks. Only use `split_plan` if separate commit boundaries are acceptable. For simple PostgreSQL table loads, `Bulk.insert` selects and executes COPY or bound VALUES directly. Check that triggers, defaults and permissions permit the chosen route.

## Other adapters

- **MySQL** — `Conn.stream` and `Conn.stream_as` deliver one row at a time. A zero prefetch uses unbuffered client reads. Positive prefetch requests a server cursor. Check the [driver guide](../mysql/README.md) for cleanup and connector behavior.
- **SQLite** — `Conn.stream_each` decodes and visits one row per step. `Conn.prepared` scopes a single compiled statement to repeated executions. Wrap related writes in a transaction if they must succeed together.
- **D1** — `bf_d1.repeated.Rows` validates repeated SQL and packs bind sets within the configured limits. Each atomic batch commits independently. For reads, create a `bf_d1.Keyset` with a lower bound, a positive limit and `done: false`. Call `request` with SQL such as `SELECT id, title FROM items WHERE id > ?1 ORDER BY id LIMIT ?2`. Send the statement in a session, then call `consume` on the response. Continue with the returned session until done. Use a unique, immutable, JS-safe integer key. Bookmarks maintain session ordering across pages and do not freeze a snapshot.

## Measuring reads

Run `make bench-stream-rss` with PostgreSQL tools on PATH. Override `STREAM_SIZES="1000 100000"` for a shorter run. The runner starts a disposable database and measures each client in a separate process. Process peak RSS includes startup and fixture setup. It excludes server memory. Compare time to first row, elapsed time, peak memory and equal-work checks before selecting a path.

For interleaved timing samples, use the same release binary as the RSS target.

```sh
BF_STREAM_ROWS=1000000 BF_STREAM_BATCH=8192 BF_STREAM_ITERATIONS=3 \
  BF_STREAM_ROUNDS=2 BF_STREAM_WARMUP=1 \
  tools/with-postgres --tcp benchmarks/scripts/bench-stream matrix
```

The matrix compares a raw cursor fold, a buffered query and text COPY over the same ordered projection. It checks row count, payload bytes, hash and sum. Timings include the consumer's work. COPY's text reader is specialized for this fixture's escape-free labels. The benchmark does not measure model construction, network latency outside loopback, or production concurrency. The output reports nearest-rank percentiles in `build/stream/all`. Use larger samples and a quiet host for release decisions.

## Streaming to an HTTP client

The optional Bloodline integration lives in the Bloodline checkout under
`integrations/bloodflow`. Run it from this checkout with PostgreSQL tools,
Python 3 and Blood 0.0.25 on PATH.

```sh
BLOODFLOW_ROOT="$PWD" "$BLOODLINE_ROOT/integrations/bloodflow/verify.sh" --bench
```

For a JSON export, open a read-only transaction and apply your verified role,
tenant and statement timeout on that same connection. Pass a trusted SELECT
with unique column names, positional binds, a positive batch size and a
fallible byte sink to `bf_postgres.stream_ndjson`. The sink gets one complete
newline-terminated record at a time. PostgreSQL converts each row to JSONB,
so field order can change and duplicate names collapse. The connection must
use UTF-8. A batch of wide JSON rows can still be large.

The producer closes its cursor and leaves the transaction with its caller.
Roll back on every exit and check connection health before returning a lease.
For CSV use `copy_out_stream` with application-owned COPY SQL. The driver
drains COPY on a sink error. Bound server work with a statement timeout.
