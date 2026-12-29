# Borm

[Guides](docs/README.md) · [Compatibility](docs/development/compatibility.md) · [Playground](https://skyvis-my.github.io/borm/#playground) · [Interactive benchmarks](https://skyvis-my.github.io/borm/overview.html#benchmarks) · [Online documentation](https://skyvis-my.github.io/borm/guides.html)

Borm is an experimental database toolkit for **Blood 0.0.25**. Build
typed queries for PostgreSQL, [MySQL 8](drivers/mysql/native/README.md), SQLite and Cloudflare D1, generate binders
and decoders, and review migrations before applying them.

Blood cryptography and TLS are pre-alpha. Use synthetic data and disposable databases.

## Run a typed query

Install Blood 0.0.25 and Clang 16 or later. With Python 3 and Make, run
`bin/borm quickstart` from the checkout root. It fetches dependencies,
generates the SQLite example in a temporary directory, checks the generated
files against the checkout and runs a bound lookup in an in-memory database.
Expect user 42. No database server is required.

For a rendering-only example, try the
[public API](examples/facade/main.blood) without a database.

```sh
make toolchain
blood pkg fetch
blood run facade_example.main
```

This renders a SELECT and sends it to a stand-in executor. Expect JSON with
`"binds":1`. Copy the [example dependencies](examples/facade/package.blood)
when setting up your own package.

For a real database round trip, put PostgreSQL's `initdb`, `psql`, `createdb`,
`pg_ctl` and OpenSSL on PATH. Run as a regular user.

```sh
make catalog
```

This builds [the native example](examples/catalog/main.blood), creates a fresh
loopback PostgreSQL cluster with a random password, applies DDL from the [Blood schema](examples/catalog/ddl.blood), inserts a row with the [mutation builder](features/write-records/mutations/README.md), reads it back with the [SELECT builder](features/typed-queries/select/README.md) through the Blood SQL pool and removes the cluster.
It also runs a [parameterized range lookup](examples/catalog/expressions.blood)
with [typed expressions](features/typed-queries/expressions/README.md).
Expect `{"id":42,"title":"Welcome","detail":null}` from `make catalog`.

The catalog passes a typed statement to `read_notice`, which requires
`(i64, str, Option<str>)`. Removing `.nulled()` from the detail projection
makes that call fail to compile. The derived `Notice` decoder still relies on
the database round trip to verify field names. For dynamic projections, use
[`matches` to check width and nullability](features/typed-queries/select/statements/select_tests.blood).

Run `make compound` to check the rendered range lookup and UNION ALL SQL
with numbered SQLite placeholders. These checks run without a database.

| Value | [SELECT bind](features/typed-queries/select/statements/value.blood) | [Mutation bind](features/write-records/mutations/statements/value.blood) |
| --- | --- | --- |
| Null, boolean, text | `.Null`, `.Bool`, `.Text` | `.Null`, `.Bool`, `.Text` |
| Unsigned integer | `.U64` | — |
| Decimal, JSON | — | `.Decimal`, `.Json` |
| Signed integer | `.I64` | `.Int` |
| Floating point | `.F64` | `.Float` |
| Binary | `.Bytes` | `.Blob` |

`select_params` also checks that an unsigned `.U64` fits a signed SQL integer.

## Next steps

- [Use the CLI](apps/cli/README.md#use-the-checkout-cli) to create and verify a temporary SQLite project.
- [Plan a migration](docs/schema-workflow.md) or [write typed SQL](docs/typed-workflows.md).
- [Run local checks](docs/development/verification.md) with `make check` or select a focused target from the [agent guide](AGENTS.md).
- [Find your way around the repository](docs/development/architecture.md#repository-map).
- [Browse the documentation](docs/README.md) for package references, performance results and maintenance workflows.
