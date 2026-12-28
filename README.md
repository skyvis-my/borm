# Borm

[Guides](docs/README.md) · [Compatibility](docs/compatibility.md) · [Playground](https://skyvis-my.github.io/borm/#playground) · [Interactive benchmarks](https://skyvis-my.github.io/borm/overview.html#benchmarks) · [Online documentation](https://skyvis-my.github.io/borm/guides.html)

Borm is an experimental database toolkit for **Blood 0.0.25**. Build
typed queries for PostgreSQL, [MySQL 8](mysql/README.md), SQLite and Cloudflare D1, generate binders
and decoders, and review migrations before applying them.

Blood cryptography and TLS are pre-alpha. Use synthetic data and disposable databases.

## Run a typed query

Borm supports only Blood 0.0.25. Install it with Clang 16 or later and PostgreSQL with `initdb`, `psql`
and `pg_ctl` on PATH. Run as a regular user. The disposable PostgreSQL harness uses OpenSSL to generate a temporary password.

```sh
blood pkg fetch
make catalog
```

This builds [the native example](examples/catalog/main.blood), creates a fresh
loopback PostgreSQL cluster with a random password, applies DDL from the [Blood schema](examples/catalog/ddl.blood), inserts a row with the [mutation builder](mutations/README.md), reads it back with the [SELECT builder](select/README.md) through the Blood SQL pool and removes the cluster.
It also runs a [parameterized range lookup](examples/catalog/expressions.blood)
with [typed expressions](expressions/README.md). Run `make compound` to execute
the same lookup with SQLite numbered parameters.
Expect `{"id":42,"title":"Welcome","detail":null}`. The example exercises
the underlying driver and derived decoder directly.

## Next steps

- [Use the CLI](cli/README.md#use-the-checkout-cli) to create and verify a temporary SQLite project.
- [Plan a migration](docs/schema-workflow.md) or [write typed SQL](docs/typed-workflows.md).
- [Run local checks](docs/verification.md) with `make check` or select a focused target from the [agent guide](AGENTS.md).
- [Browse the documentation](docs/README.md) for package references, performance results and maintenance workflows.

## Upgrading from Bloodflow

Use `bin/borm` and change package references from `bloodflow` to `borm`,
including `bloodflow_codegen` to `borm_codegen`. New projects use `borm.json`
and `BORM_DB_URL`. Existing projects can keep `bloodflow.json` or
`bloodflow.config.json` and their configured `dbEnv`. Borm prefers the new
filenames when both are present in the same directory.

Borm reads legacy snapshots and writes `borm.snapshot`. Upgrade readers before
sharing new snapshots. Keep existing migration tables and SQLite lock files
in place so migration history and locking continue to work.
