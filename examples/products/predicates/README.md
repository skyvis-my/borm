# ORM predicate regressions

Run `blood test product_example.local` from the checkout root. The [tests](orm_tests.blood)
render Borm predicates, bind their parameters through the SQLite adapter and
compare ordered row IDs in a fresh in-memory database.

These ten open-source projects were selected for public, reproducible SQL
predicate cases across typed ORM ecosystems. The order follows the tests.
Each link pins the source revision. These are independent Blood implementations.

| Upstream test | Behavior exercised in Borm |
| --- | --- |
| [Drizzle](https://github.com/drizzle-team/drizzle-orm/blob/3bcb6a27ec1f4f1602aeeb0af2f5aec61010d72d/integration-tests/tests/sqlite/sqlite-common.ts#L437) | Empty IN matches no rows, including rows with a null operand. |
| [Sequelize](https://github.com/sequelize/sequelize/blob/a68aa8af2f0ab9e5839b2becd99752784e7e9e9f/packages/core/test/unit/sql/where.test.ts#L137) | Empty NOT IN leaves the surrounding tenant restriction intact. |
| [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy/blob/1e3fd2fecf1c359ac61f583ee1f5869fad0b37ae/test/sql/test_operators.py#L2787) | Combine empty membership with its own negation under AND and OR. |
| [TypeORM](https://github.com/typeorm/typeorm/blob/908d33f52c3d0f214fad71bb3e0f32da2401a20b/packages/typeorm/test/functional/query-builder/isolated-where/query-builder-isolated-where.test.ts#L23) | A tenant filter applies to both sides of an OR search. |
| [GORM](https://github.com/go-gorm/gorm/blob/ead4e04ba7c6a49654649131e587133b1d9f3eca/clause/where_test.go#L129) | Negation covers the entire nested boolean group. |
| [Prisma](https://github.com/prisma/prisma/blob/8fe5cb86a9976420ec90ef9ba009481a652dd88a/test/integration/test/sql-builder/where.test.ts#L54) | Prisma rewrites null comparisons. Borm requires explicit null tests and preserves SQL unknown for bound nulls. |
| [EF Core](https://github.com/dotnet/efcore/blob/3ee9c3f6a895da5e9888d8c44b5710d9d2761f9e/test/EFCore.Relational.Specification.Tests/Query/NullSemanticsQueryTestBase.cs#L200) | Use explicit null-safe operators for equality and its complement on nullable columns. |
| [Diesel](https://github.com/diesel-rs/diesel/blob/7002bf31addd707e7ce82d40f3ac4c93aa5ef608/diesel_tests/tests/filter_operators.rs#L131) | Exercise inclusive endpoints and reversed bounds. |
| [MikroORM](https://github.com/mikro-orm/mikro-orm/blob/b093249b06701d5339bd51e4ec3168e9d02b6bcd/tests/features/native-query-builder/NativeQueryBuilder.test.ts#L227) | Adapt inner-before-outer CTE parameter ordering to a membership subquery and a LIKE pattern. |
| [Ent](https://github.com/ent/ent/blob/44e8b621c9d26d4ee8fb23be59f845376e5f9342/dialect/sql/builder_test.go#L507) | Check correlated EXISTS and NOT EXISTS separately using a child table with duplicate matches. |

## Earlier rows in the same tenant

The self-join executes `EXISTS` and `NOT EXISTS` with
`peer.tenant = item.tenant AND peer.id < item.id`. Each tenant's first row
has no earlier peer. In particular, ID 3 must be returned by `NOT EXISTS`
even though IDs 1 and 2 precede it in another tenant. See the
[native engine patch](../../../drivers/sqlite/engine/README.md).
