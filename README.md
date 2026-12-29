# Borm

[Guides](docs/README.md) · [Compatibility](docs/development/compatibility.md) · [Benchmarks](https://skyvis-my.github.io/borm/guides.html#docs-performance) · [Online documentation](https://skyvis-my.github.io/borm/guides.html)

Borm is an experimental database toolkit for **Blood 0.0.26**. Build
typed queries for PostgreSQL, [MySQL 8](drivers/mysql/native/README.md), SQLite and Cloudflare D1, generate binders
and decoders, and review migrations before applying them.

Blood cryptography and TLS are pre-alpha. Use synthetic data and disposable databases.

## Set up with an agent

Paste this instruction into your coding agent or read the [Borm skill](.agents/skills/borm/SKILL.md).

> Set up Borm from https://github.com/skyvis-my/borm and read its Borm skill.

## Run a typed query

Declare a Blood model and [query it directly](features/typed-queries/borm/README.md#read-a-blood-model).
Reuse the [table declaration](examples/products/ddl.blood) for its name and primary key. The model supplies the SELECT list and decoder. No generator is required.

```blood
@derive(sql.Row)
pub struct Product {
    pub id: i64
    pub title: str
    pub detail: Option<str>
}

pub fn find_product(id: i64) -> Product needs { sql.Db } fails { borm.Error } {
    borm.find(product_example.ddl.products(), id)?
}
```

For direct column access, [generate typed table handles](apps/cli/README.md#generate-typed-table-handles)
from a single [Notice model](examples/products/notices/table.blood). Run
these commands from the checkout root with Python 3.

```sh
make toolchain
blood pkg fetch
bin/borm codegen examples/products/notices/table.blood
bin/borm codegen examples/products/notices/table.blood --check
blood run product_example.board.main
```

The [generated bindings](examples/products/notices/table_borm.blood) expose
`notices` in the model's namespace. You can also [write the handles by hand](features/typed-queries/borm/README.md#use-named-columns).

```blood
let saved = notices.insert(.{ id: 42, title: "O'Brien", published: false })?
let edited = notices.patch(saved.id, .{ published: .Some(true) })?
let notice = notices.find(edited.id)?
let latest = notices.select().filter(notices.published.eq(true))
    .order_by(notices.id.desc()).limit(20).all()?
```

Run `bin/borm quickstart` with Blood 0.0.26, Clang 16 or later, Python 3 and Make.
It fetches dependencies and runs the [native example](examples/products/quickstart/main.blood)
in memory on SQLite. Expect product 42. Use `bin/borm quickstart --generated`
to check the optional [generated workflow](examples/generated/reads.blood).
See [generated writes](apps/cli/README.md#insert-patch-and-delete) for nullable
fields, keyed deletion and the PostgreSQL and SQLite requirements. Add
`--read-only` to both codegen commands to omit mutations.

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

This builds [the native example](examples/products/main.blood), creates a fresh
loopback PostgreSQL cluster with a random password, applies DDL from the [Blood schema](examples/products/ddl.blood), inserts a row with the [product insert](examples/products/main.blood), reads it back with the [model lookup](features/typed-queries/borm/README.md#read-a-blood-model) through the Blood SQL pool and removes the cluster.
It also runs a [parameterized range lookup](examples/products/expressions.blood)
with [typed expressions](features/typed-queries/expressions/README.md).
Expect `{"id":42,"title":"Welcome","detail":null}` from `make catalog`.

The shared `find_product` lookup uses the `sql.Db` chosen at setup. Borm
renders for that database, binds the ID and decodes a `Product`. The
projection declares the nullable detail as `Option<str>`. For dynamic projections, use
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
