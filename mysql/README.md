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
let result = db.run(query.sql, bloodflow.sql_driver.select_params(query)?)?
```

`Conn.run` prepares one statement per call and accepts `sql.Val` nulls,
integers, booleans, reals, text and bytes. For a mutation use
`bloodflow.sql_driver.params(query)`. A write reports `changes` and
`insert_id`. A read buffers all rows in projection order. Each cell is
`Option<Vec<u8>>` with SQL NULL represented by `.None`, binary data as
bytes, and numbers as text. Use `begin()`, `commit()` and `rollback()` on the
same connection. Errors include the server or client error number when
available. Stored procedures with multiple result sets are outside this API.

Run `make mysql-native` with MySQL 8.0 installed. The harness uses
`/opt/homebrew/opt/mysql@8.0/bin` by default. Set `MYSQL_80_BIN` for another
installation. It creates a private socket-only server, runs the
[example](../examples/mysql/main.blood) and removes its data directory.
The example uses synthetic data and requires no existing database account.

MySQL support covers builders, creation DDL and prepared execution.
The migration, snapshot and introspection tools retain their existing targets.
