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
same connection. Stored procedures with multiple result sets are outside this API.

## Error numbers

A server or client failure arrives as `Error.Database(code)`, where the code is
the number MySQL reported and nothing else. `Error.message()` renders a
diagnostic that names it — `ER_DUP_ENTRY (1062): the write would duplicate a
unique key` — and `Error.code()` hands back the number. Ask `fault_of(code)` for
the `Fault` a number names, `Fault.name()` for the symbol MySQL uses,
`Fault.message()` for the fixed words this package chose for it, and
`Fault.code()` for the number a name carries. A number this table does not name
keeps its number and gains no name, so a newer server code is still reportable.

The driver reads `mysql_errno` and never `mysql_error`, because the text MySQL
attaches to these failures quotes the account, host, socket path, database,
table, column, key or offending value. No message from this package carries any
of those, so a caller can log why a statement failed without logging what it was
connecting to. When you need the server's own wording, ask the server.

Run `blood test error_tests.blood` from this directory for the mapping and its
guarantees. It needs no server: only `make mysql-native` starts one.

Each read returns the name, type number and flags for every result column in
`columns`. The driver reads these after execution so the types reflect bound
parameters. Metadata is available even when the query returns no rows. Use it
to check whether a join made a column nullable or an aggregate returned a decimal.
Read a [`Column`](column.blood) with `label`, `code` and `flags`, `kind()` for the
type the number names, `describe()` for a diagnostic, and predicates such as
`not_null()`, `unsigned()` and `binary()` for the bits. A statement with no result
set reports no columns.

## Streaming rows

`Conn.stream` reads one statement through a callback, a row at a time, so peak
memory is a row rather than the result set. The callback borrows a
[`Row`](stream.blood) and answers `Flow.Next` for another row or `Flow.Stop` to
end the read. The call returns `StreamInfo { rows, stopped }`, where `rows`
counts the rows the callback saw — including the one a stop was taken on — and
`stopped` says whether the statement still had more to give.

```blood
let ids: Vec<i64> = []
let read = db.stream("SELECT `id`, `title` FROM notices ORDER BY `id`", [],
    bf_mysql.StreamConfig {},
    |row: view bf_mysql.Row| -> bf_mysql.Flow {
        ids.push(row.i64(0) ?? 0)
        if ids.len() >= 10 { .Stop } else { .Next }
    })?
```

`StreamConfig { prefetch }` chooses how the rows arrive. The default `0` runs
without a cursor: the server answers execution with the whole result in one
response, and the rows are read off it one at a time, so a read that runs to the
end pays no round trip per row. A stop then has to consume the rows the server
already sent, because they sit between here and the next reply. `prefetch` of 1
or more opens a read-only cursor that delivers that many rows per request, which
caps what is unread client side at one block and lets a stop tell the server to
drop the rest instead of reading it, at the cost of one round trip per block.
Choose a cursor for a read likely to stop before the end, or a result too large
to leave sitting on the wire.

A statement that reports no result set fails `Error.NoResultSet` *before* it
runs, from the prepared statement's own metadata. Streaming an `INSERT`,
`UPDATE` or `DELETE` therefore refuses instead of performing the write; use
`Conn.run` for a mutation.

The statement is released on every way out of a call — a stop, a decoder that
rejected a row, a server fault mid-read — so the same `Conn` takes another
`run` or `stream` immediately afterwards with nothing left open.

`Row.cells` is the shape one entry of `ResultSet.rows` already has, so a decoder
written against `Conn.run` reads a stream unchanged. Read a row with `cell`,
`bytes`, `text`, `i64`, `u64` and `f64`, each with an `opt_` form that reports
SQL NULL as `.None`, and `column` for the metadata MySQL gave that position.
`is_null` distinguishes a SQL NULL from an empty payload, and from an index past
the end, which the readers refuse as `Bad.Missing`. A reader that cannot parse
its cell refuses it as `Bad.Null`, `Bad.Utf8` or `Bad.Number` naming the column.
Nothing in a row outlives the call, so copy a value to keep it.

`Conn.stream_as<T, E>` puts a decoder in the middle: `decode` borrows the row and
answers a `T` or fails with the caller's own `E`, and `on_row` takes the `T` by
value. A row's bytes are dropped as soon as it decodes, so a read that keeps only
a key stays cheap whatever the result set holds, and a row `decode` refuses ends
the read with `E` coming back through the call after the unread remainder is
released.

```blood
let titles: Vec<str> = []
let typed = db.stream_as<str, bf_mysql.Bad>(
    "SELECT `title` FROM notices WHERE `id` > ?", [.Int(40)],
    bf_mysql.StreamConfig { prefetch: 64 },
    |row: view bf_mysql.Row| -> str { row.text(0)? },
    |move title: str| -> bf_mysql.Flow {
        titles.push(title)
        .Next
    })?
```

Both fetch shapes are exercised end to end in the example, over rows up to 48 KB
whose payloads straddle and exceed the driver's 64-byte fetch scratch, an empty
payload and a NULL, with further work on the same connection after every early
stop.

Run `make mysql-native` with MySQL 8.0 installed. The harness uses
`/opt/homebrew/opt/mysql@8.0/bin` by default. Set `MYSQL_80_BIN` for another
installation. It creates a private socket-only server, runs the
[example](../../../examples/mysql/main.blood) and removes its data directory.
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
the backtick-quoted `cursor` column of `_borm_backfill_progress`. A run that stops or
fails resumes from that cursor on the next `borm migrate` without a recovery
decision. See [migrations](../../../features/evolve-schema/migrate/README.md#mysql) for the directives and limits.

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
