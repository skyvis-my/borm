# Bloodflow implementation and acceptance

Target Blood 0.0.25. Verify compatibility with 0.0.23 for SkyConnect and document any differences. Reuse Blood sql, sql.pg, pg, bsqlite and pool when suitable. Keep the public API small and use idiomatic, compiler-tested Blood. Prove derive, type inference, static code generation and asynchronous Workers binding feasibility early. Document compiler limits and provide generated APIs when needed. No external runtime service. Keep any necessary D1 host glue minimal and explicit.

Target functional parity with drizzle-orm 0.45.4 and drizzle-kit 0.31.11 for PostgreSQL and D1. Track 1.0.0-rc.6 compatibility separately. Inventory upstream APIs and keep a feature matrix backed by runnable positive and negative fixtures. Consult drizzle-team/drizzle-orm, themixednuts/drizzle-rs, cloudflare/workers-rs, anomalyco/blood, sqlc-dev/sqlc, SQLx, Diesel, Kysely, Atlas and pgx. Respect licenses. Do not claim untested compatibility.

## Independent initial ownership

Each entry owns a separate directory and its tests. Agree on interfaces before integrating. The coordinator owns shared manifests, public exports and integration. These are work areas, not mandatory public packages.

1. schema — single source for tables, schemas, columns, defaults, keys, indexes, constraints, views, sequences, enums and dialect metadata.
2. expressions — typed predicates, operators, aliases, parameters, functions, order, safe raw SQL interpolation and identifier quoting.
3. select — inferred projections and nullability, joins, grouping, aggregates, CTEs, subqueries, set operations, dynamic filters and keyset pagination.
4. mutations — typed insert, update, patch, delete, conflict handling, returning and bulk writes.
5. relations — typed one/many and nested loading, explicit eager plans, query counts and N+1 checks.
6. codegen — static query compilation, specialized binders and row decoders, generated model types, offline metadata, incremental generation and helpful diagnostics.
7. postgres — native pg execution, pool and existing connection support, prepared cache, cancellation, deadlines, streaming, COPY and pipelining.
8. codecs — exact decimals, strong IDs, integers, UUIDs, timestamps, nulls, JSON/JSONB, arrays, enums, blobs, validated positional decoding and binary codecs where supported.
9. sqlite — shared SQLite dialect and native local execution with explicit D1 differences.
10. d1 — real Worker Wasm binding, prepare/bind/raw results, sessions, bookmarks, atomic batches, limits, host-call minimization and D1 integration harness.
11. transactions — typed scopes, nested savepoints, isolation, locks, batch composition and compile-time capabilities. D1 has no interactive transaction.
12. snapshots — deterministic schema serialization, Drizzle journal and snapshot import for 0.x and 1.x, compatibility fixtures.
13. diff — schema comparison, rename disambiguation, dependency ordering, destructive changes, expand/contract and SQLite rebuilds.
14. migrate — checksummed history, baseline, locking, concurrency, drift, recovery, PostgreSQL transactional policies, concurrent indexes, timeouts and resumable backfills.
15. introspect — PostgreSQL and SQLite/D1 catalog reads, pull, schema round trips and offline validation.
16. d1kit — D1 HTTP administration, local and remote migration planning, managed files versus application-owned history, atomic failure handling.
17. cli — bloodflow init, generate, plan, migrate, status, check, pull, push, diff, drift, baseline, verify, export, explain and benchmark. Include local Studio schema and query inspection.
18. integration — optional Bloodline integration, request scopes, tenancy, tracing and cancellation. SkyConnect compatibility harness using synthetic data, its ordered SQL baseline, typed notice and CRUD examples and complex SQL parity. Leave other repositories unchanged.
19. benchmarks — repeatable runtime and build measurements, raw driver and sql.pg baselines, static and dynamic paths and regression gates.
20. testing — public fixture helpers, disposable databases, parity and negative compile tests, real D1 vs SQLite distinction, sample app and developer onboarding.

## Performance contract

Generate static SQL and placeholders at build time. No runtime schema reflection, static builder allocations, extra SQL string allocations, extra round trips or D1 host calls over equivalent driver operations. Decode directly where feasible. No implicit lazy loads, mandatory caches or global singleton. Keep unused adapters, introspection and migration generation out of runtime binaries. Preserve typed SQL escape hatches on the same connection and transaction.

Measure PostgreSQL p50 overhead ≤0.5%, p95 ≤1%, p99 ≤2%, throughput ≥99% of direct driver. Compare equal work including binds, decoding, pool state, transaction scope and returned values. Interleave repeated trials, record confidence intervals and raw results, flag inconclusive runs. Cover SELECT 1, key lookup, 10/1000 rows, inserts and bulk, joins, nested relations, five-statement transaction, JSONB, dynamic filters and D1 batch. Track allocations, memory, binary/Wasm size, cold starts, clean and incremental build times. No performance claims from estimates.

## Completion

Build and exercise the CLI and library, run Blood tests/check/lint/build, integration tests and benchmarks. Verify migration bootstrap, upgrade, replay, drift, failure and recovery. Keep CI, docs, supported version matrix, release evidence and gaps accurate. Use synthetic disposable databases. No production access or publishing. Blood crypto/TLS remains pre-alpha. Use Blood Browser for any browser tests.
