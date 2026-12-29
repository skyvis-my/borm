# Bind one request to one tenant

Single-tenant applications can use the ordinary generated models and `sql.Db`.
These APIs require Borm v0.3.0. For a runnable example see
[the request handler and its tests](../../../../tools/verify/bloodline/probe.in).

## Start a Bloodline application

Use the matching Bloodline checkout on PATH. If the two checkouts are not
siblings, run `bin/borm link-bloodline /path/to/bloodline` once from Borm.
This creates a local symlink in Bloodline's ignored bin directory. Set
`BORM_ROOT` to override it for one build.

```sh
bloodline-cli new shop --with-borm --tenant
cd shop
blood pkg fetch --frozen
bloodline-cli doctor
bloodline-cli policy check
bloodline-cli explain Projects.find
blood test hp
```

Omit `--tenant` for an ordinary application. Both variants generate the same
`hp/handler.blood` using `Projects.find(id)` with only `needs { Projects }`.
The handler receives the repository through its service declaration. Neither
profile grants anonymous access. Implement the verifier in `hp/main.blood`.
Use separate migration and runtime roles and follow the generated README.

The tenant profile installs the request provider, a five-second request budget
and a startup check for the expected PostgreSQL policy. To group operations,
declare `needs { Projects, Savepoints }` and call
`nested(|| { Projects.find(id)? })?` inside the request. An uncaught failure
rolls back the request. Catching a failure after successful savepoint cleanup
allows the enclosing transaction to continue. Keep nested work sequential.

Run `bloodline-cli test isolation` with `HP_TEST_DATABASE_URL` pointing to a
disposable server with privileges to create roles and databases. To verify both
profiles from Borm, run `tools/verify/bloodline/starters /path/to/bloodline`
with local PostgreSQL tools available. This harness provisions its own cluster.

## At the application boundary

1. Authenticate the caller and authorize workspace membership. Resolve one tenant
   from that membership. Reject missing or ambiguous membership before opening
   a transaction. Never accept a tenant from a path, payload or header alone.
2. Construct [App and its table allowlist](../app/README.md#wire-once-per-request)
   in trusted wiring. Generate models with a [checked-in policy](../../../../apps/cli/README.md#generate-tenant-models).
   Each binding uses one tenant column and one optional deletion marker.
3. Give handlers only `needs { borm.TenantDb, borm.RequestMeta }`. Generated
   lookups and patches check the model policy against the binding. Read the
   actor and trace through `borm.RequestMeta.current()`. Keep pool, raw SQL,
   policy construction and transaction control outside handler dependencies.
4. Treat user permissions within a tenant separately. Include ownership and
   authorization predicates wherever membership alone is insufficient.

## PostgreSQL and Bloodline

Use Bloodline's `extensions/borm/context/adapter.in` with the matching local
runtime. The adapter binds metadata, opens a transaction, provides
`borm.Pinned`, calls `borm.install_request` and then provides `TenantDb.For`.
It commits 200–399 responses and rolls back handler errors and other statuses.
Providing `TenantDb.For` alone does not install PostgreSQL settings.

Migrate every listed table with a non-null text tenant, tenant-aware unique
keys and composite foreign keys. Enable and force row-level security. Give a
non-owner runtime role only required privileges. Apply both USING and WITH CHECK
against `NULLIF(current_setting('app.tenant_id', true), '')`. Review all
permissive policies, triggers and views. The adapter checks active RLS on every
listed table and rejects bypass roles. It cannot prove that a policy expresses
your intended rule. See the [migration and audit trigger](../../../../tools/verify/bloodline/fixture).

For custom transaction wiring, follow the [savepoint example](transaction_tests.blood).
Provide `Pinned(tx.id())` inside the transaction callback before calling helpers.
The pin routes ordinary operations to the same transaction. Keep that binding
inside its callback. Audit settings and statement timeout are transaction-local.
A monotonic deadline gates dispatch and commit. It cannot cancel every operation
already in flight. Check the dropped count when collecting bounded observations.

Use the [metadata key helpers](metadata.blood) with the same trusted App.
Keys separate cache and idempotency operations. Apply expiry, storage and replay
rules in the application. For jobs, authorize membership again on resume and
set a fresh deadline. Never persist a live transaction or connection.

## Run the integration test

From Borm with PostgreSQL tools installed and both checkouts available, run
`tools/verify/bloodline/run /path/to/bloodline`. It builds an isolated workspace
and exercises generated models through guarded HTTP routes on a one-slot pool.
It leaves both dependency locks unchanged.
