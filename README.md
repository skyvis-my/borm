# Bloodflow

Bloodflow is an experimental toolkit for typed PostgreSQL and Cloudflare D1 queries
in Blood. The [acceptance plan](PLAN.md) tracks the intended surface. The
[compatibility notes](docs/compatibility.md) distinguish tested behavior from targets.
Blood cryptography and TLS are pre-alpha. Use synthetic data and disposable databases.

## Run a typed query

Install Blood 0.0.25, Clang 16 or later and PostgreSQL with `initdb`, `psql`
and `pg_ctl` on PATH. Run as a regular user with Python 3 available.

```sh
blood pkg fetch
make catalog
```

This builds [the native example](examples/catalog/main.blood), creates a fresh
loopback PostgreSQL cluster with a random password, applies the Drizzle Kit
fixture, inserts a row with the [mutation builder](mutations/README.md), reads it back with the [SELECT builder](select/README.md) through the Blood SQL pool and removes the cluster.
Expect `{"id":42,"title":"Welcome","detail":null}`. The example exercises
the underlying driver and derived decoder directly.

## Local verification

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install 'psycopg[binary]==3.3.11'
make check
make compat
```

Use Python 3.13 for the reference checks. The last command also needs Blood
0.0.23 installed. The negative compiler test prints an expected type error.
The PostgreSQL and SQLite reference tests execute checked-in migrations from
both Drizzle versions. No Cloudflare credentials are required for those tests.

## PostgreSQL versions

Run `make pg-matrix` to test PostgreSQL 17, 18 and 19. The runner finds
Homebrew and Debian installations or accepts `PG17_BIN`, `PG18_BIN` and
`PG19_BIN`. Each variable names the directory containing that major's
server and client binaries. See [version-aware queries](docs/postgres.md)
for the native API, fallback behavior and concurrency limits.
