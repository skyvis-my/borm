# MySQL 8

Use `.Mysql` to render a query with backtick-quoted identifiers and one
anonymous `?` per bind. Keep the parameters in emission order. The builders
can be used without a native client.

For native execution, install the MySQL client development headers and
`libmysqlclient` (or the compatible MariaDB Connector/C). Add
`Dep { name: "bf_mysql", caps: [.Clock], allow_ffi: true }` to your package.
Provide `bf_mysql.Client` at the entry point alongside any host services.
Pass a `bf_mysql.Config` with a user, password and database, plus either
a socket path or a host and port. The defaults are 127.0.0.1 and 3306.
Treat the client library as trusted native code. Use a disposable database.

```blood
let db = bf_mysql.Conn.open(config)?
defer db.close()
let query = bf_select.Select.new(bf_select.row1(bf_select.column<str>("title")))
    .from_table("notices")
    .r#where(bf_select.compare(bf_select.column<i64>("id"), .Eq, .I64(42)))
    .render(.Mysql)?
let result = db.run(query.sql, borm.sql_driver.select_params(query)?)?
```

`Conn.run` prepares one statement per call and accepts `sql.Val` nulls,
integers, booleans, reals, text and bytes. For a mutation use
`borm.sql_driver.params(query)`. A write reports `changes` and
`insert_id`. A read buffers all rows in projection order. Each cell is
`Option<Vec<u8>>` with SQL NULL represented by `.None`, binary data as
bytes, and numbers as text. Use `begin()`, `commit()` and `rollback()` on the
same connection. Errors include the server or client error number when
available. Stored procedures with multiple result sets are outside this API.

Each read returns the name, type number and flags for every result column in
`columns`. The driver reads these after execution so the types reflect bound
parameters. Metadata is available even when the query returns no rows. Use it
to check whether a join made a column nullable or an aggregate returned a decimal.
Read a [`Column`](column.blood) with `label`, `code` and `flags`, `kind()` for the
type the number names, `describe()` for a diagnostic, and predicates such as
`not_null()`, `unsigned()` and `binary()` for the bits. A statement with no result
set reports no columns.

Run `make mysql-native` with MySQL 8.0 installed. The harness uses
`/opt/homebrew/opt/mysql@8.0/bin` by default. Set `MYSQL_80_BIN` for another
installation. It creates a private socket-only server, runs the
[example](../examples/mysql/main.blood) and removes its data directory.
The example uses synthetic data and requires no existing database account.

## Migrations and introspection

Use MySQL 8.0.16 or newer and put the `mysql` client on PATH. Supply
credentials through client configuration. Passwords in URLs are rejected.
For a project with an existing database, use this `borm.json` configuration.

```json
{
  "dialect": "mysql",
  "db": "mysql://user@host:3306/database",
  "schema": "schema.json",
  "out": "migrations"
}
```

Put ordered SQL files such as `0001_accounts.sql` in migrations/. Run
`borm status`, `borm migrate --dry-run`, then `borm migrate`.
MySQL DDL implicitly commits. Inspect partial changes after a failure and
repair the database before using
`borm recover --migration-id 0001_accounts --action retry --yes`.
Run `borm migrate` again after clearing the failed attempt.

Use `borm diff --from old.json --to new.json` to compare two documents.
`borm plan` compares the latest snapshot to the configured schema.
`borm generate --name change` writes the migration and the next snapshot. `borm pull --out schema.json`
reads the catalog and `borm export --format sql --out schema.sql` renders creation
SQL. Use `borm migrate` to apply ordered files, or [Direct push](#direct-push) to sync a
live database without files.

A `-- borm: resumable` file backfills in batches. On MySQL it has to be DML over
InnoDB tables, because only a transactional engine can commit a batch and its cursor
together. The SQL refers to `:cursor` and `:migration_id`, and writes its next position to
the backtick-quoted `cursor` column of `_bloodflow_backfill_progress`. A run that stops or
fails resumes from that cursor on the next `borm migrate` without a recovery
decision. See [migrations](../migrate/README.md#mysql) for the directives and limits.

Run `make mysql-migrations` to exercise this workflow on a disposable server.

## Direct push

`borm push` syncs a live MySQL database to the configured schema with no migration files
or history table, under the same advisory lock as `borm migrate`. It applies the diff
directly, so MySQL's implicit per-statement commits make the push non-transactional: if a
later statement fails, the earlier ones stay applied.

Run `borm push --dry-run` to inspect the plan without writing to the database.
If the plan includes destructive changes, the entire push is blocked unless you
pass `--allow-destructive` or set `allowDestructive`. Use `--fail-on-destructive`
to reject those plans even when the configuration permits them.

After a partial failure, inspect the database and rerun the dry run before retrying.
The CLI aborts if the catalog changed while waiting for the lock. After applying
the plan, it reads the schema again to verify the result unless you pass
`--no-verify`. A failed apply or verification leaves `--snapshot-out PATH` untouched.
Run `make mysql-push` to exercise this workflow on disposable MySQL 8 servers.
