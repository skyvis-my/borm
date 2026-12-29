# Typed SQL workflows

Run these commands from a checkout with Blood 0.0.25 and the locked packages fetched.

## Generate and verify

Use a simple tables list or a versioned schema exported by `bf_schema`. The generator
checks the schema version before emitting files. It infers columns from simple
nonrecursive CTEs and derived tables, resolves aliases and common aggregate expressions,
and keeps explicit result declarations for expressions it cannot infer. For dynamic
SQL, `bf_select.row1` through `row12` preserve the projected types in order.
`bf_expressions.Filters` collects optional predicates before rendering.

The [blog group](../features/generate-queries/codegen/fixtures/codegen.json) enables `pg_codecs`, `pg_wire` and
`write_models`. Run the following after editing its SQL or schema.

```sh
blood run bf_gen.main -- generate --config features/generate-queries/codegen/fixtures/codegen.json
make generated-check
bin/borm prepare --config features/generate-queries/codegen/fixtures/codegen.json \
  --schema features/generate-queries/codegen/fixtures/blog.pg.sql --out build/blog.prepared.json
```

The checkout launcher uses Python 3, pg_config and libpq. It runs trusted schema DDL
on a disposable local PostgreSQL cluster. It prepares and describes the generated
statements without executing them, checks parameter and result types, labels, and
available source-column nullability, and writes the cache only after all checks pass.
Repeat the command with `--check` for live comparison or `--offline` for an input
and cache consistency check without PostgreSQL. Offline checks still build the Blood
generator. Expression nullability and the behavior of joins need integration tests.
This command checks PostgreSQL SQL only.

The [native probe](../examples/generated/main.blood) executes a twelve-column read
and an update with RETURNING. It uses `codec_columns` and `Row.described` to pass wire
types to generated readers. Native readers preserve integer widths, UUIDs, dates,
timestamps, JSON, array element nullability and exact decimals as text.
`Row.adopt` also checks the expected kinds before consuming any cell.

## Write and migrate

Static queries support INSERT VALUES, a subset of ON CONFLICT, UPDATE, DELETE and
RETURNING. A static UPDATE or DELETE needs a WHERE clause. This is a syntactic
guard and cannot detect every tautology. For dynamic mutations use `build_strict`
and call `confirm_all_rows` only for a deliberate table-wide operation. Generated
patches use an outer Option for omission and an inner Option for SQL NULL.
Use `InsertSelect` with builder-generated sources, `BulkUpdate.chunks_upto` for
bind limits, and `Update.bump_version` with `Versioned.verify` on the affected count
to detect concurrent changes. Execute dependent chunks in a transaction.

```sh
bin/borm diff --from before.json --to after.json --json --fail-on-backfill
```

The impact report groups estimated locks, required backfills, destructive actions
and verification steps by phase. The flag also works with plan, generate and push.
Exit code 5 signals a confirmation requirement. The planner estimates risk from SQL
and schema changes. It does not inspect live data or perform the backfill.

## Load related rows and stream results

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
