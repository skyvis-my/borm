# Request scopes and ordered SQL

`bf_integration` is an optional Blood 0.0.26 workspace library. It depends
on the native PostgreSQL driver. It does not import Bloodline or require
a running SkyConnect application.

## PostgreSQL tenant policy

In a migration transaction, execute the SQL returned by
`tenant_policy_sql("public", "orders", "tenant_id")` for each table with a text
tenant key. This enables and forces row-level security. The restrictive policy
checks existing rows and new values for every role subject to RLS. A missing or
empty transaction setting matches no rows. Duplicate installation raises an error.
Grant table privileges and define a permissive policy for each intended role
separately. Without a permissive policy PostgreSQL denies access.

Use an unprivileged runtime role without superuser or BYPASSRLS privileges.
The host must control the identity and session settings. A caller allowed to
execute arbitrary SQL can change a custom setting. Keep migration privileges
and role changes outside request code. `make host-check` exercises unfiltered
reads, updates, deletes, inserts, failed tenant changes and rollback.

## Request lifecycle

1. Build a `RequestScope` with named tenant, workspace, actor,
   correlation ID and monotonic deadline fields. Pass it to
   `RequestScope.checked` to validate the values.
2. Construct a `Tenancy` and `TraceContext`. `Request.begin` rejects
   a tenant mismatch. The caller owns the request and its bounded recorder.
3. Begin a database transaction. Bind `ScopePlan.install` on the same
   connection and use `ScopePlan.verify` to read back the four local
   settings. Apply the validated role with `Db.assume_role`.
4. Call `Request.admit` before each statement. Set a transaction-local
   statement timeout using the remaining budget. Record completion with
   `Request.note`. Hand the resulting span fields to the host exporter.
5. Commit or roll back before releasing the connection. The integration
   fixture checks that rollback restores both the role and tenant setting.

Application-side tenant checks complement a database policy. The example
creates a transaction-local test role and a table with row-level security
inside a disposable cluster. It verifies that the restricted role sees
only its own tenant even when a query requests another tenant explicitly.
Applications must provision their own roles and policies. The
application-side counterpart is `borm`'s typed scope: bind a `Tenant` from
this request's tenant, take `Policy.visible` for the rows the request may
touch, and hand the one `Scope` to the read, the write and each eager level.
See the [scope guide](../../typed-queries/borm/scope/README.md).

## SQL contract

`Ordered.parse` requires dense first appearances of numbered PostgreSQL
parameters and permits reuse. For example, `$1, $2, $1` needs two binds.
The binding helpers check arity and reject embedded NULs. Use
`Db.plan_query` and `Db.plan_exec` for checked statements. The baseline
`Db.query` accepts raw SQL and positional text parameters on the same
connection. Results preserve SQL NULL as `.None`. Server failures retain
their SQLSTATE. A statement digest is a diagnostic label and can collide.

The [native probe](../../../examples/host/main.blood) compares a Borm
SELECT against the equivalent ordered SQL projection. It also exercises
CRUD, a multivalue outbox write, a CTE with JSONB operators, guest notice
decoding, PostgreSQL notices, LISTEN and NOTIFY, timeout recovery, a
supervisor cancellation request and parameter and transaction errors.

## Run the checks

- `blood test` runs the service-free fixtures.
- `make host-check` compiles and runs the live probe on a disposable
  loopback PostgreSQL cluster. The probe requires the URL supplied by
  the harness. Missing configuration fails the run.
- `make pg-matrix` repeats the probe on PostgreSQL 17, 18 and 19.

The fixture compares synthetic behavior with SkyConnect's ordered SQL
contract. It does not run the application or access its data. The host
interface carries trace context and flat span fields without an exporter.
The timeout test interrupts a running query. The separate supervisor
check verifies that PostgreSQL accepts a cancellation request for a
connected backend. Neither check covers cancellation during COPY,
connection pool reuse, failover or client disconnects.

For handlers that should have only tenant-scoped database access, use the
[request-bound facade](../../typed-queries/borm/context/README.md).
