"""Supply missing context around verbatim Blood fragments in an isolated workspace."""

from pathlib import Path


def prepare(blocks, sqlite_ddl):
    def take(path, count):
        parts = blocks.pop(path)
        if len(parts) != count:
            raise ValueError(
                f"{path}: expected {count} Blood examples, got {len(parts)}"
            )
        return parts

    def read(directory, count=1):
        return take(directory + "/README.md", count)

    def guide(section, count=1):
        return take("guide/" + section, count)

    def write(directory, name, ns, *parts):
        path = Path(directory, "docs_" + name + ".blood")
        path.write_text("\n".join(["namespace " + ns, *parts, ""]))

    cases = set()

    def case(name, *parts):
        cases.add(name)
        return "\n".join(['test "doc-example ' + name + '" {', *parts, "}"])

    def memory(*parts):
        return "\n".join(
            ["provide { std.sys.Host, bf_sqlite_layer.Memory } {", *parts, "}"]
        )

    products = "examples/products"
    generated = "examples/generated"
    schema, ddl, shaky, insert, patch, conflict, update = guide("schema", 7)
    model, lookup = guide("select", 2)
    setup = "sql.Db.exec_script(\"CREATE TABLE products(id INTEGER PRIMARY KEY,title TEXT,detail TEXT); INSERT INTO products VALUES(42,'Welcome',NULL)\")?"
    if lookup.startswith("pub fn"):
        product = [
            model,
            lookup,
            case("lookup", memory(setup, "assert find_product(42)?.id == 42")),
        ]
    else:
        product = [
            model,
            case("lookup", memory(setup, schema, lookup, "assert product.id == 42")),
        ]
    built, expression = read("features/typed-queries/expressions", 2)
    write(
        products,
        "queries",
        "product_example.docs",
        *product,
        case(
            "schema", schema, ddl, conflict, update,
            'assert updated.binds == [.Text("Reviewed"), .Null, .Int(42)]',
        ),
        case("invalid schema", shaky, "assert found.len() == 3"),
        case("schema readme", *read("features/define-schema/schema")),
        case(
            "expressions",
            'let first: i64 = 42\nlet last: i64 = 41\nlet title = "Welcome"',
            *guide("expressions"),
        ),
        case("expression API", expression),
        case("pagination", *guide("pagination", 2)),
        case("select", *read("features/typed-queries/select")),
        case(
            "relations",
            memory(
                'sql.Db.exec_script("""\n'
                + Path(products, "relations/relations.sql").read_text()
                + '""")?',
                *guide("relations", 2),
            ),
        ),
        case("sqlite", *guide("sqlite")),
    )
    write(products, "built", "product_example.built", built)
    root_model, crud = take("README.md", 2)
    write(
        products,
        "root",
        "product_example.root",
        root_model,
        case("root lookup", memory(setup, "assert find_product(42)?.id == 42")),
    )
    cli_model, cli_read, cli_write = read("apps/cli", 3)
    notice = 'sql.Db.exec_script("CREATE TABLE notices(id INTEGER PRIMARY KEY,title TEXT,detail TEXT,published BOOLEAN)")?'
    api = blocks.pop("features/typed-queries/borm/README.md")
    if len(api) in (9, 10):
        extra = [case("schema lookup", memory(setup, schema, api.pop(0)))]
    else:
        extra = []
    if len(api) == 9:
        extra.append(
            case(
                "range",
                memory(
                    setup,
                    'let first: i64 = 42\nlet last: i64 = 41\nlet title = "Welcome"',
                    "let products = product_example.products",
                    api.pop(1),
                    "assert rows.len() == 1",
                ),
            )
        )
    keyed, handles, find, page, filtered, writes, static, signature = api
    write(
        products,
        "manual",
        "product_example.manual",
        model,
        cli_model.split("\n", 1)[1],
        handles,
        *extra,
        case("keyed", memory(setup, keyed)),
        case(
            "handwritten",
            memory(
                notice,
                "sql.Db.exec_script(\"INSERT INTO notices VALUES(42,'Welcome',NULL,true)\")?",
                find,
                page,
            ),
        ),
        case(
            "filtered",
            memory(
                notice,
                "sql.Db.exec_script(\"INSERT INTO notices VALUES(42,'Welcome',NULL,true)\")?",
                filtered,
            ),
        ),
    )
    if " ".join(signature.split()) not in " ".join(
        Path("features/typed-queries/borm/lib.blood").read_text().split()
    ):
        raise ValueError("documented fetch signature differs from implementation")
    path = Path(products, "docs_models.blood")
    path.write_text(cli_model)
    write(
        products,
        "cli",
        "board",
        cli_read,
        *read("features/typed-queries/borm/app", 3),
        case(
            "request boundary",
            memory(
                notice,
                '''sql.Db.exec_script("ALTER TABLE notices ADD COLUMN tenant_id TEXT; INSERT INTO notices VALUES(42, 'News', NULL, false, 'a')")?''',
                'let app = borm.App.of("tenant_id", .Text("a"))?',
                'provide { borm.TenantDb.For(app, ["notices"]) } { assert publish(42)?.published }',
                'assert lookup_for_request("a", 42)?.is_some()',
                'assert lookup_for_request("b", 42)?.is_none()',
            ),
        ),
        case("root crud", memory(notice, crud, "assert latest.len() == 1")),
        case("cli crud", memory(notice, cli_write, "assert removed.id == 42")),
        case("model writes", memory(notice, writes)),
    )
    write(
        generated,
        "static",
        "generated_probe.docs",
        case(
            "shop",
            memory('sql.Db.exec_script("""\n' + sqlite_ddl + '\n""")?', insert, patch),
        ),
        case(
            "static lookup",
            memory(
                notice,
                "sql.Db.exec_script(\"INSERT INTO notices VALUES(42,'Welcome',NULL,true)\")?",
                static,
            ),
        ),
        case(
            "lite",
            "provide { std.sys.MemFs } {",
            "let db = bf_sqlite.Conn.open_memory()?\ndefer db.close()",
            "db.script(\"CREATE TABLE users(id bigint, email text); INSERT INTO users VALUES(42, 'o''brien@example.test')\")?",
            *guide("codegen"),
            "}",
        ),
    )
    codecs = guide("codecs", 5)
    enum, body = codecs[1].split("let key", 1)
    standalone, plan = read("shared/codecs", 2)
    write(
        generated,
        "codecs",
        "generated_probe.codecs",
        enum,
        case("row", codecs[0], "let key" + body),
        case("numbers", codecs[2]),
        case("arrays", codecs[3]),
        case("binary", codecs[4]),
        case("decoder", standalone),
        case(
            "plan",
            """let columns: Vec<bf_codecs.Column> = [
              .{ label: "id", oid: 23, format_code: 0 },
              .{ label: "email", oid: 25, format_code: 0 },
              .{ label: "title", oid: 25, format_code: 0 }]
              let values: Vec<Option<Vec<u8>>> = [.Some(b"42"), .Some(b"test"), .None]""",
            plan,
        ),
    )
    write(
        "drivers/sqlite/native",
        "sqlite",
        "bf_sqlite",
        case(
            "native sqlite",
            "provide { std.sys.MemFs } {",
            *read("drivers/sqlite/native"),
            "}",
        ),
    )
    write(
        "drivers/d1/src", "d1", "bf_d1",
        case(
            "batch", *guide("d1", 2),
            "assert !batch.stmts[0].wants_rows() && batch.stmts[1].wants_rows()",
        ),
    )
    query, cte = read("features/write-records/mutations", 2)
    write(
        products,
        "query",
        "product_example.query",
        query.replace("Vec<Value>", "Vec<bf_mutations.Value>"),
    )
    write(
        "features/write-records/mutations",
        "cte_tests",
        "bf_mutations",
        case("cte", "let _ = " + cte),
    )
    for i, main in enumerate(read("features/evolve-schema/d1", 2)):
        write(products, f"d1_{i}", f"product_example.admin{i}", main)
    write(
        "examples/versions",
        "pg",
        "version_probe",
        case(
            "profiles",
            "provide { std.sys.Host } {",
            'let conn = bf_postgres.connect(std.os.env("BORM_TEST_URL")?)?\ndefer conn.close()',
            "let _ = bf_postgres.raw(mut conn, \"CREATE TEMP TABLE products(id bigint primary key, title text); INSERT INTO products VALUES(100,'first')\")?",
            *guide("postgres", 3),
            "}",
        ),
        case(
            "pg readme",
            "provide { std.sys.Host } {",
            'let conn = bf_postgres.connect(std.os.env("BORM_TEST_URL")?)?\ndefer conn.close()',
            'let _ = bf_postgres.raw(mut conn, "CREATE TABLE notices(id bigint primary key, title text)")?',
            *take("docs/postgres.md", 1),
            "}",
        ),
    )
    tx = guide("transactions", 3)
    write(
        "features/run-transactions/transactions",
        "tx_tests",
        "bf_transactions",
        case(
            "transactions",
            """provide { std.sys.Host } {
            let pool = sql.pg.Pool.open_url(std.os.env("BORM_TEST_URL")?)?
            defer pool.close()
            provide { TxState.Live, sql.pg.Pooled(pool), InteractiveTx.ForDialect(.Postgres) } {
            sql.Db.exec_script("CREATE TEMP TABLE products(id bigint primary key, title text)")?""",
            *tx,
            """assert kept == 1
            let title = Sql.literal("SELECT title FROM products WHERE id = 42")
            assert Scope.conn().scalar<str>(move title)? == "Draft"
            }
            }""",
        ),
    )
    write(
        "examples/mysql",
        "mysql",
        "mysql_example",
        case(
            "mysql",
            """provide { std.sys.Host, bf_mysql.Client } {
        let config = bf_mysql.Config { socket: std.os.env("MYSQL_UNIX_PORT")?, user: "root", password: "", database: "borm" }""",
            *read("drivers/mysql/native", 3),
            "}",
        ),
    )
    write(
        "tests/acceptance/src",
        "admin",
        "bf_acceptance.docs",
        case(
            "diff",
            'let before = r#"{"dialect":"sqlite","tables":[{"name":"user","columns":[{"name":"id","type":"integer"}]}]}"#\nlet after = before.replace("user", "users")',
            *read("features/evolve-schema/diff"),
        ),
        case(
            "migration",
            "provide { std.sys.Host } {",
            *read("features/evolve-schema/migrate"),
            "}",
        ),
        case(
            "snapshots",
            "provide { std.sys.Host } {",
            *read("features/inspect-schema/snapshots"),
            "}",
        ),
        case(
            "inspect",
            "provide { std.sys.Host } {",
            read("features/inspect-schema/introspect")[0].replace(
                "/path/to/database.sqlite", "docs.sqlite"
            ),
            "}",
        ),
    )
    if blocks:
        raise ValueError(f"unassigned Blood examples: {list(blocks)}")
    return len(cases)
