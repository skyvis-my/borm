# Typed SQL workflows

Run `bin/borm quickstart` with Blood 0.0.26 to try a
[native model lookup](../features/typed-queries/borm/README.md#read-a-blood-model)
on an in-memory SQLite database. For generated inserts, patches and static SQL,
run `bin/borm quickstart --generated`.

Start with [typed inserts and patches](../features/typed-queries/borm/README.md#write-a-generated-row).
The board and shop groups enable table methods with `"reads": true`.
To refresh the optional shop fixture after editing its schema, run `make ddl`,
copy `build/products.json` to `features/generate-queries/codegen/fixtures/reads/products.json`,
then regenerate below. The verification target compares the export with that fixture.

## Generate and verify

Use a simple tables list or a versioned schema exported by `bf_schema`. The generator
checks the schema version before emitting files. It accepts [annotated SQL files](../features/generate-queries/codegen/tool/README.md#annotated-sql-query-inputs)
alongside JSON. It infers supported recursive CTEs, derived tables, outer joins,
arithmetic, CASE expressions, aggregates and window functions,
and keeps explicit result declarations for expressions it cannot infer. For dynamic
SQL, `bf_select.row1` through `row12` preserve the projected types in order.
`bf_expressions.Filters` collects optional predicates before rendering.

The [blog group](../features/generate-queries/codegen/fixtures/codegen.json) enables `pg_codecs`, `pg_wire` and
`write_models` with typed columns and repositories. The `ids` group demonstrates
distinct primary keys and compatible foreign-key references. Run the following after editing its SQL or schema.

```sh
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json
make generated-check
bin/borm prepare --config features/generate-queries/codegen/fixtures/codegen.json \
  --group blog --group lite --schema features/generate-queries/codegen/fixtures/blog.pg.sql --out build/blog.prepared.json
```

The `ids` group uses a different schema with overlapping table names. Run the same command with
`--group ids`, [ids.pg.sql](../features/generate-queries/codegen/fixtures/ids.pg.sql) and a separate
output file. Omitting `--group` verifies every group against one schema.

The checkout launcher uses Python 3, with pg_config and libpq for PostgreSQL. It runs trusted
schema DDL on a disposable local cluster. It prepares and describes the generated
statements without executing them, checks parameter and result types, labels, and
available source-column nullability, and writes the cache only after all checks pass.
Repeat the command with `--check` for live comparison or `--offline` for an input
and cache consistency check without a database. Offline checks still build the Blood
generator. Expression nullability and the behavior of joins need integration tests.
`--engine sqlite` and `--engine mysql` repeat the check on a disposable SQLite file or MySQL 8.0
instance. Add `--migrate` to rehearse migrations there, then `--manifest` to re-check the queries
of a previous cache against the migrated schema without writing one. Each engine confirms a
different set of facts, listed in [tools/database](../tools/database/README.md).

The [native probe](../examples/generated/main.blood) executes a twelve-column read
and an update with RETURNING. It uses `codec_columns` and `Row.described` to pass wire
types to generated readers. Native readers preserve integer widths, UUIDs, dates,
timestamps, JSON, array element nullability and exact decimals as text.
`Row.adopt` also checks the expected kinds before consuming any cell.

For a dynamic SELECT, pass the rendered typed statement, expected projection and
ordered database kinds to `borm.sql_driver.decoder_plan`. Its `bridge` checks the
driver description and required fields before consuming values. Alias expressions
explicitly when a label must be checked.

## Write and migrate

Static queries support INSERT VALUES, a subset of ON CONFLICT, UPDATE, DELETE and
RETURNING. An unfiltered static UPDATE or DELETE or a recognized tautology
requires `"all_rows": true`. Predicate analysis is conservative. For dynamic mutations use `build_strict`
and call `confirm_all_rows` only for a deliberate table-wide operation. Generated
patches use an outer Option for omission and an inner Option for SQL NULL.
Use `InsertSelect` with builder-generated sources, `BulkUpdate.chunks_upto` for
bind limits, and `Update.bump_version` with `Versioned.verify` on the affected count
to detect concurrent changes. Execute dependent chunks in a transaction.
For other row-count constraints use `expect_rows`, `build_bounded` and
`Bounded.verify` inside the transaction before commit. See [write CTEs](../features/write-records/mutations/README.md#write-cte-chains)
for PostgreSQL write composition and dialect limits.

```sh
bin/borm diff --from before.json --to after.json --json --fail-on-backfill
```

The impact report groups estimated locks, required backfills, destructive actions
and verification steps by phase. The flag also works with plan, generate and push.
Exit code 5 signals a confirmation requirement. The planner estimates risk from SQL
and schema changes. It does not inspect live data or perform the backfill.

## Load related rows and stream results

For tenant-bound requests, construct [`borm.App`](../features/typed-queries/borm/app/README.md)
with the authenticated identity. Use its render methods for reads, updates, deletes and
complete eager plans. Pass only this interface to request handlers that require the guard.
Low-level builders remain available for trusted global operations.

For a configurable [tenant policy](../features/typed-queries/borm/scope/README.md),
follow the visibility rules below.
Use `visible()` for ordinary reads, `including_deleted()` for an explicit override and
`restoring` for a restore. Apply `Scope.to_plan` after adding every eager level and
before loading. A missing policy column rejects the graph. Calling an unscoped
builder directly bypasses these opt-in policies.

The [joined strategy](../features/load-relations/relations/README.md#choosing-a-strategy)
trades repeated column values for fewer statements. Use batched plans for per-parent limits.

`borm.schema.derive_relations` converts canonical foreign keys and unique keys into
forward and reverse edges. Qualify ambiguous table names. Use `Plan.eager_junction`
and `Plan.junction_rows` for two-hop loads. Include a unique key in the sort order
when limiting children per parent. For nested writes, `bf_transactions.Graph`
passes generated integer keys into child bind slots, checks affected counts, and
rolls back the unit on failure. Supply `TxState.Live` alongside the database and
interactive transaction layers. See [graph tests](../features/run-transactions/transactions/scope/graph_tests.blood).

PostgreSQL `Cursor.fold` visits bounded batches. A callback can stop early, and a
row cap of zero allows the full result. Check `Lease.health` after cancellation
and use `Lease.recover` or discard a damaged lease. SQLite `Conn.stream` visits
one row at a time and releases the statement on `Flow.Stop`. Callback stops
are cooperative. Keep the accumulator bounded for bounded memory.

## Collect evidence

```sh
make prepare-check matrix-tests
tools/verify/test-prepare-dialects
make dialect-matrix MATRIX_FLAGS=--plan
make dialect-matrix MATRIX_FLAGS='--only postgres:generated_codegen --only sqlite:generated_codegen'
```

The matrix writes Markdown and JSON under build/dialect-matrix. Check the command
and evidence type for each cell. A stand-in, a build or an unverified cell cannot
establish production compatibility. The D1 Worker harness is local.

[Benchmark gates](../benchmarks/analysis/gates.json) support per-workload budgets
and a minimum number of usable rounds. Insufficient rounds are inconclusive.
`bf_integration.otlp_export` returns OTLP JSON for a caller-supplied transport.
Provide trace context and wall-clock timestamps. Call `Span.as_child` with a fresh
span ID for each statement recorded under the request context. The exporter rejects
duplicate span IDs within a trace in the same batch. It filters sensitive
attributes and does not contact a collector.

See [local certification](development/local-certification.md) for matrix scope, required binaries,
release measurements and performance verdicts.
