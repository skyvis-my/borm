# Version-aware PostgreSQL queries

The optional `bf_pg_versions` adapter reads `server_version` from the driver's
startup parameters. Call it once for each physical connection. Rebuild the
plans after reconnecting or switching servers. A pool can share plans across
connections with the same profile and schema. For a proxy that multiplexes
different majors, pin the oldest known profile or choose `.Portable`.

```blood
let profile = bf_pg_versions.detect(conn)
let table = bf_mutations.Table { name: "notices", schema: .Some("public") }
let plan = bf_pg_versions.plans(profile, table, "id", "title")?
let result = bf_pg_versions.get_or_insert(mut conn, plan, [
    pg.Param.text("42"), pg.Param.text("Welcome")
])?
```

The plan holds SQL strings built once. Supply exactly two parameters in key,
value order. Use a non-null, immutable unique key and a distinct writable
value column. The [native example](../examples/versions/main.blood) runs
all three operations. It passes the chosen update and merge SQL to
[`bf_postgres.plan`](../packages/runtime/postgres/queries/exec.blood) once and reuses the prepared merge
for both branches. The probe verifies that only two cache entries remain. The adapter leaves ordinary inserts and upserts alone.

| Operation | 17 | 18 | 19 |
| --- | --- | --- | --- |
| Return merge action and value | MERGE RETURNING | Same | Same |
| Update and return previous and current values | Lock prior row in a CTE | RETURNING old and new | Same as 18 |
| Insert or return existing value | DO NOTHING and lookup on conflict | Same | DO SELECT RETURNING |

Unknown and prerelease versions use the portable paths in the 17 column
with merge disabled. The matrix checks the major against the running server,
executes both merge branches, verifies the before and after values, and
checks that a conflict leaves the original value intact.

The merge operation is explicit. A concurrent insertion can still raise a
unique violation. Use an ordinary ON CONFLICT upsert when that guarantee
is required. On the two-statement lookup path a concurrent delete, visibility
policy or transaction snapshot can produce no row. Handle that outcome and
serialization failures at the transaction boundary. No automatic retry occurs.

The local matrix passed on 17.12, 18.7 and 19.0 with Blood 0.0.25. This
establishes behavior. Benchmark each major separately before claiming a
latency improvement or compliance with the p95 budget.

See the PostgreSQL release notes for [17](https://www.postgresql.org/docs/17/release-17.html),
[18](https://www.postgresql.org/docs/18/release-18.html) and
[19](https://www.postgresql.org/docs/19/release-19.html).
