"""PostgreSQL catalog reads: offline replay of recorded rows, plus a live round trip.

The replay tests need no driver and no server. The live tests are skipped unless
run inside the disposable cluster created by ``tools/with-postgres``. They only
create and drop their own disposable databases.
"""

from __future__ import annotations

import os
import unittest
import uuid

import introspect

from . import fixtures as fx
from . import pg_catalog as pgcat


def replay_catalog():
    """Deep copy of the recorded rows so a test can mutate them freely."""
    return {name: [list(row) for row in rows] for name, rows in pgcat.CATALOG.items()}


class Replay:
    """A ``fetch=`` callable that serves :data:`pg_catalog.CATALOG`."""

    def __init__(self, catalog=None):
        self.catalog = replay_catalog() if catalog is None else catalog
        self.calls: list[tuple[str, str, tuple]] = []

    def __call__(self, sql, params):
        signature = pgcat.signature(sql)
        self.calls.append((signature, sql, tuple(params)))
        return [list(row) for row in self.catalog[signature]]

    def query(self, signature: str) -> str:
        for name, sql, _params in self.calls:
            if name == signature:
                return sql
        raise AssertionError(f"no {signature!r} query was issued: {[c[0] for c in self.calls]}")

    def params(self, signature: str) -> tuple:
        for name, _sql, params in self.calls:
            if name == signature:
                return params
        raise AssertionError(f"no {signature!r} query was issued")


class ReplayTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.replay = Replay()
        self.schema = introspect.pull(dialect="postgres", fetch=self.replay)
        self.issues = introspect.validate(self.schema)



class ShapeTestCase(ReplayTestCase):
    def test_no_errors_and_no_warnings(self):
        self.maxDiff = None
        self.assertEqual([], self.issues)

    def test_dialect_and_top_level_keys(self):
        self.assertEqual({"dialect", "tables"}, set(self.schema))
        self.assertEqual("postgres", self.schema["dialect"])

    def test_table_keys_and_order(self):
        names = [entry["name"] for entry in self.schema["tables"]]
        self.assertEqual(["authors", 'odd"name', "plain", "posts", "tags"], names)
        for entry in self.schema["tables"]:
            self.assertEqual(fx.TABLE_KEYS, set(entry))
            self.assertEqual("public", entry["schema"])
            self.assertEqual("table", entry["kind"])
            for column in entry["columns"]:
                self.assertEqual(fx.COLUMN_KEYS, set(column))
            for one in entry["indexes"]:
                self.assertEqual(fx.INDEX_KEYS, set(one))
            for key in entry["foreignKeys"]:
                self.assertEqual(fx.FOREIGN_KEY_KEYS, set(key))

    def test_migration_history_table_is_excluded_by_the_reader(self):
        recorded = [row[1] for row in pgcat.CATALOG["tables"]]
        self.assertIn(introspect.MIGRATIONS_TABLE, recorded)  # the catalog does report it
        self.assertNotIn(
            introspect.MIGRATIONS_TABLE, [entry["name"] for entry in self.schema["tables"]]
        )

    def test_extra_exclusion(self):
        schema = introspect.pull(dialect="postgres", fetch=Replay(), exclude={"plain"})
        self.assertNotIn("plain", [entry["name"] for entry in schema["tables"]])

    def test_definition_is_always_null_for_postgres(self):
        for entry in self.schema["tables"]:
            self.assertIsNone(entry["definition"])

    def test_schema_is_json_serialisable(self):
        import json

        self.assertEqual(self.schema, json.loads(json.dumps(self.schema)))


class QueryHygieneTestCase(ReplayTestCase):
    """The psycopg3 adapter rewrites ``?`` to ``%s``, so no literal ``%`` may appear."""

    def test_all_statements_are_selects(self):
        self.assertTrue(self.replay.calls)
        for _signature, sql, _params in self.replay.calls:
            self.assertEqual("SELECT", sql.lstrip().split(None, 1)[0].upper())

    def test_no_percent_placeholders_or_wildcards(self):
        for _signature, sql, _params in self.replay.calls:
            self.assertNotIn("%", sql)

    def test_system_schemas_are_filtered_in_sql(self):
        for signature in ("tables", "columns", "indexes", "foreignKeys", "checks", "sequences"):
            sql = self.replay.query(signature)
            self.assertIn("!~ '^pg_'", sql)
            self.assertIn("<> 'information_schema'", sql)

    def test_child_queries_are_narrowed_to_the_kept_tables(self):
        kept = [(row[0], row[1]) for row in pgcat.CATALOG["tables"]]
        kept = [pair for pair in kept if pair[1] != introspect.MIGRATIONS_TABLE]
        expected = tuple(value for pair in kept for value in pair)
        for signature in ("columns", "indexes", "foreignKeys", "checks"):
            self.assertEqual(expected, self.replay.params(signature), signature)

    def test_five_child_queries_per_pull(self):
        signatures = [signature for signature, _sql, _params in self.replay.calls]
        self.assertEqual(
            ["tables", "columns", "indexes", "foreignKeys", "checks", "sequences"],
            signatures,
        )

    def test_empty_database_reads_no_child_queries(self):
        catalog = replay_catalog()
        catalog["tables"] = []
        replay = Replay(catalog)
        self.assertEqual({"dialect": "postgres", "tables": []},
                         introspect.pull(dialect="postgres", fetch=replay))
        self.assertEqual(["tables"], [call[0] for call in replay.calls])


class ColumnMappingTestCase(ReplayTestCase):
    def setUp(self):
        super().setUp()
        self.authors = fx.table(self.schema, "authors")
        self.posts = fx.table(self.schema, "posts")

    def test_identity_column(self):
        identity = fx.column(self.authors, "id")
        self.assertEqual("bigint", identity["type"])
        self.assertEqual("always", identity["identity"])
        self.assertIsNone(identity["default"])
        self.assertFalse(identity["nullable"])
        self.assertEqual(
            {"name": "authors_id_seq", "schema": "public", "owned": True, "start": 1,
             "increment": 1, "minimum": 1, "maximum": 9223372036854775807, "cycle": False,
             "cache": 1},
            identity["sequence"],
        )

    def test_serial_column_resolves_its_sequence_from_the_default(self):
        serial = fx.column(self.posts, "id")
        self.assertIsNone(serial["identity"])
        self.assertEqual("nextval('posts_id_seq'::regclass)", serial["default"])
        self.assertEqual("posts_id_seq", serial["sequence"]["name"])
        self.assertTrue(serial["sequence"]["owned"])
        self.assertEqual(2147483647, serial["sequence"]["maximum"])

    def test_generated_column_keeps_its_expression_and_clears_the_default(self):
        generated = fx.column(self.posts, "searches")
        self.assertEqual({"mode": "stored", "expression": "(slug || '!'::text)"},
                         generated["generated"])
        self.assertIsNone(generated["default"])
        self.assertTrue(generated["nullable"])

    def test_literal_and_expression_defaults(self):
        self.assertEqual("'untitled'::text", fx.column(self.posts, "title")["default"])
        self.assertEqual("'{}'::jsonb", fx.column(self.posts, "meta")["default"])
        self.assertEqual("0", fx.column(self.posts, "view_count")["default"])
        self.assertEqual("now()", fx.column(self.authors, "created_at")["default"])
        self.assertIsNone(fx.column(self.posts, "author_id")["default"])

    def test_normalized_type_names(self):
        self.assertEqual("character varying(255)", fx.column(self.authors, "email")["type"])
        self.assertEqual("timestamp with time zone", fx.column(self.authors, "created_at")["type"])

    def test_column_order_follows_attnum(self):
        self.assertEqual(
            ["id", "author_id", "slug", "title", "view_count", "meta", "searches"],
            [column["name"] for column in self.posts["columns"]],
        )

    def test_quoted_identifiers_survive(self):
        odd = fx.table(self.schema, 'odd"name')
        self.assertEqual(["a b"], odd["primaryKey"])
        self.assertEqual("text", fx.column(odd, "a b")["type"])

    def test_sequence_outside_the_read_scope_is_reported_as_unresolved(self):
        catalog = replay_catalog()
        for row in catalog["columns"]:
            if row[2] == "id" and row[1] == "posts":
                row[5] = "nextval('reporting.posts_id_seq'::regclass)"
        catalog["sequences"] = [
            row for row in catalog["sequences"] if row[1] != "posts_id_seq"
        ]
        posts = fx.table(self.reseed_with(catalog), "posts")
        self.assertEqual(
            {"name": "reporting.posts_id_seq", "schema": None, "owned": False, "start": None,
             "increment": None, "minimum": None, "maximum": None, "cycle": None, "cache": None},
            fx.column(posts, "id")["sequence"],
        )

    def reseed_with(self, catalog):
        return introspect.pull(dialect="postgres", fetch=Replay(catalog))


class IndexMappingTestCase(ReplayTestCase):
    def setUp(self):
        super().setUp()
        self.posts = fx.table(self.schema, "posts")
        self.authors = fx.table(self.schema, "authors")

    def test_primary_key_index(self):
        primary = fx.index(self.posts, "posts_pkey")
        self.assertEqual(["id", "slug"], primary["columns"])
        self.assertEqual("primary", primary["origin"])
        self.assertTrue(primary["primary"])
        self.assertTrue(primary["unique"])
        self.assertEqual("posts_pkey", primary["constraint"])
        self.assertEqual("btree", primary["method"])
        self.assertFalse(primary["expressions"])
        self.assertEqual(
            "CREATE UNIQUE INDEX posts_pkey ON public.posts USING btree (id, slug)",
            primary["definition"],
        )

    def test_unique_constraint_origin(self):
        unique = fx.index(self.posts, "posts_author_uq")
        self.assertEqual("unique", unique["origin"])
        self.assertFalse(unique["primary"])
        self.assertTrue(unique["unique"])

    def test_bare_unique_index_stays_explicit(self):
        explicit = fx.index(self.posts, "pu")
        self.assertEqual("explicit", explicit["origin"])
        self.assertTrue(explicit["unique"])
        self.assertIsNone(explicit["constraint"])

    def test_partial_index_keeps_the_predicate(self):
        partial = fx.index(self.posts, "px")
        self.assertTrue(partial["partial"])
        self.assertEqual("(view_count > 5)", partial["predicate"])
        self.assertEqual("explicit", partial["origin"])

    def test_expression_indexes_are_flagged(self):
        self.assertTrue(fx.index(self.posts, "pe")["expressions"])
        self.assertEqual(["md5(slug)"], fx.index(self.posts, "pe")["columns"])
        self.assertEqual("hash", fx.index(self.posts, "pe")["method"])
        self.assertTrue(fx.index(self.posts, "pu")["expressions"])

    def test_quoted_index_columns_are_unquoted(self):
        odd = fx.table(self.schema, 'odd"name')
        self.assertEqual(["a b"], fx.index(odd, "odd_pkey")["columns"])

    def test_plain_table_has_no_indexes(self):
        self.assertEqual([], fx.table(self.schema, "plain")["indexes"])

    def test_primary_index_matches_the_primary_key(self):
        for entry in self.schema["tables"]:
            primary = [one for one in entry["indexes"] if one["primary"]]
            if primary:
                self.assertEqual(entry["primaryKey"], primary[0]["columns"])
            else:
                self.assertEqual([], entry["primaryKey"])


class ForeignKeyMappingTestCase(ReplayTestCase):
    def test_named_foreign_key(self):
        key = fx.table(self.schema, "posts")["foreignKeys"][0]
        self.assertEqual("fk_author", key["name"])
        self.assertEqual(["author_id"], key["columns"])
        self.assertEqual("public", key["referencedSchema"])
        self.assertEqual("authors", key["referencedTable"])
        self.assertEqual(["id"], key["referencedColumns"])
        self.assertEqual("NO ACTION", key["onDelete"])
        self.assertEqual("SET NULL", key["onUpdate"])
        self.assertEqual("SIMPLE", key["match"])
        self.assertFalse(key["deferrable"])
        self.assertFalse(key["deferred"])
        self.assertEqual(
            "FOREIGN KEY (author_id) REFERENCES authors(id) ON UPDATE SET NULL",
            key["definition"],
        )

    def test_multi_column_foreign_key(self):
        key = fx.table(self.schema, "tags")["foreignKeys"][0]
        self.assertEqual(["post_id", "slug"], key["columns"])
        self.assertEqual(["id", "slug"], key["referencedColumns"])
        self.assertEqual("CASCADE", key["onDelete"])
        self.assertEqual("NO ACTION", key["onUpdate"])

    def test_table_without_references(self):
        self.assertEqual([], fx.table(self.schema, "authors")["foreignKeys"])


class CheckMappingTestCase(ReplayTestCase):
    def test_check_constraints(self):
        authors = fx.table(self.schema, "authors")
        self.assertEqual(
            [{"name": "authors_name_len", "definition": "CHECK ((length(name) > 0))",
              "validated": True}],
            authors["checkConstraints"],
        )
        self.assertEqual(1, len(fx.table(self.schema, "posts")["checkConstraints"]))

    def test_tables_without_checks_are_empty_not_null(self):
        self.assertEqual([], fx.table(self.schema, "tags")["checkConstraints"])


class CatalogDeferralTestCase(ReplayTestCase):
    def test_deferral_uses_the_catalog_field_without_a_version_query(self):
        self.assertIn("con.condeferred,", self.replay.query("foreignKeys"))
        self.assertFalse(any("server_version_num" in sql for _, sql, _ in self.replay.calls))


class RenderingTestCase(ReplayTestCase):
    def setUp(self):
        super().setUp()
        self.statements = introspect.render_statements(self.schema)
        self.joined = "\n".join(self.statements)

    def test_sequences_are_created_before_tables(self):
        first_sequence = next(i for i, sql in enumerate(self.statements) if "CREATE SEQUENCE" in sql)
        first_table = next(i for i, sql in enumerate(self.statements) if "CREATE TABLE" in sql)
        self.assertLess(first_sequence, first_table)
        self.assertIn("CREATE SEQUENCE \"public\".\"posts_id_seq\"", self.joined)
        self.assertIn("INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 START WITH 1 CACHE 1 NO CYCLE",
                      self.joined)

    def test_ownership_is_set_after_the_tables_exist(self):
        owned = next(i for i, sql in enumerate(self.statements) if "OWNED BY" in sql)
        last_table = max(i for i, sql in enumerate(self.statements) if "CREATE TABLE" in sql)
        self.assertLess(last_table, owned)
        self.assertIn("ALTER SEQUENCE \"public\".\"posts_id_seq\" OWNED BY \"public\".\"posts\".\"id\"",
                      self.joined)

    def test_identity_columns_render_inline(self):
        self.assertIn(
            '"id" bigint NOT NULL GENERATED ALWAYS AS IDENTITY (INCREMENT BY 1 MINVALUE 1 '
            'MAXVALUE 9223372036854775807 START WITH 1 CACHE 1 NO CYCLE)',
            self.joined,
        )
        self.assertNotIn("CREATE SEQUENCE \"public\".\"authors_id_seq\"", self.joined)
        self.assertIn('"created_at" timestamp with time zone NOT NULL DEFAULT now()', self.joined)
        self.assertIn(
            '"searches" text GENERATED ALWAYS AS ((slug || \'!\'::text)) STORED', self.joined
        )
        self.assertIn('"meta" jsonb NOT NULL DEFAULT \'{}\'::jsonb', self.joined)

    def test_constraints_render_as_table_clauses(self):
        self.assertIn('CONSTRAINT "posts_pkey" PRIMARY KEY ("id", "slug")', self.joined)
        self.assertIn('CONSTRAINT "posts_author_uq" UNIQUE ("author_id", "slug")', self.joined)
        self.assertIn('CONSTRAINT "ck_views" CHECK ((view_count >= 0))', self.joined)
        self.assertIn('CREATE TABLE "public"."posts"', self.joined)

    def test_foreign_keys_are_added_after_table_creation(self):
        added = [i for i, sql in enumerate(self.statements) if sql.startswith("ALTER TABLE")]
        last_table = max(i for i, sql in enumerate(self.statements) if "CREATE TABLE" in sql)
        self.assertTrue(added)
        self.assertLess(last_table, min(added))
        self.assertIn(
            'ALTER TABLE "public"."tags" ADD CONSTRAINT "tags_to_posts" FOREIGN KEY '
            '(post_id, slug) REFERENCES posts(id, slug) ON DELETE CASCADE',
            self.joined,
        )

    def test_explicit_indexes_replay_the_catalog_definition(self):
        self.assertIn(
            "CREATE INDEX px ON public.posts USING btree (author_id) WHERE (view_count > 5)",
            self.joined,
        )
        self.assertIn("CREATE INDEX pe ON public.posts USING hash (md5(slug))", self.joined)
        self.assertIn(
            "CREATE UNIQUE INDEX pu ON public.posts USING btree (lower(title) text_pattern_ops)",
            self.joined,
        )

    def test_constraint_indexes_are_not_repeated_as_index_statements(self):
        self.assertEqual(
            [], [sql for sql in self.statements if sql.startswith("CREATE UNIQUE INDEX")
                 and "posts_pkey" in sql]
        )
        self.assertEqual(
            [], [sql for sql in self.statements if sql.startswith("CREATE UNIQUE INDEX")
                 and "posts_author_uq" in sql]
        )

    def test_migration_table_is_not_rendered(self):
        self.assertNotIn("_bloodflow_migrations", self.joined)

    def test_render_returns_one_script(self):
        self.assertTrue(introspect.render(self.schema).endswith(";\n"))
        self.assertEqual(";\n".join(self.statements) + ";\n", introspect.render(self.schema))

    def test_partitioned_tables_are_refused(self):
        catalog = replay_catalog()
        catalog["tables"].append(["public", "parts", "p"])
        schema = introspect.pull(dialect="postgres", fetch=Replay(catalog))
        self.assertEqual("partitioned", fx.table(schema, "parts")["kind"])
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema)

    def test_foreign_key_without_a_definition_is_refused(self):
        catalog = replay_catalog()
        for row in catalog["foreignKeys"]:
            row[-1] = None
        schema = introspect.pull(dialect="postgres", fetch=Replay(catalog))
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema)

    def test_index_backed_by_an_unmodelled_constraint_is_refused(self):
        catalog = replay_catalog()
        catalog["indexes"].append(
            ["public", "plain", "excl", False, False, False, None, "gist", ["a"],
             "excl_con", "x", "CREATE INDEX excl ON public.plain USING gist (int4range(a, a))"]
        )
        schema = introspect.pull(dialect="postgres", fetch=Replay(catalog))
        with self.assertRaises(introspect.RenderError) as caught:
            introspect.render_statements(schema)
        self.assertIn("EXCLUDE", str(caught.exception))


class SchemaScopeTestCase(ReplayTestCase):
    def test_schema_filter_is_pushed_into_the_query(self):
        replay = Replay()
        introspect.pull(dialect="postgres", fetch=replay, schema="app")
        self.assertIn("AND n.nspname = ?", replay.query("tables"))
        self.assertEqual(("app",), replay.params("tables"))

    def test_schema_filter_is_a_predicate_not_a_suffix(self):
        replay = Replay()
        introspect.pull(dialect="postgres", fetch=replay, schema="app")
        sql = replay.query("tables")
        self.assertIn("WHERE c.relkind IN ('r', 'p') AND n.nspname !~ '^pg_'", sql)
        self.assertTrue(sql.rstrip().endswith("ORDER BY n.nspname, c.relname"))

    def test_no_schema_filter_by_default(self):
        self.assertNotIn("n.nspname = ?", self.replay.query("tables"))
        self.assertEqual((), self.replay.params("tables"))


# --------------------------------------------------------------------------
# Live server: disposable databases only.
# --------------------------------------------------------------------------


class LivePostgresTestCase(unittest.TestCase):
    """Pull → render → rebuild → pull against a disposable PostgreSQL cluster."""

    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("BLOODFLOW_TEST_DSN", "")
        if not cls.dsn.startswith("host=/tmp/bloodflow-pg."):
            raise unittest.SkipTest("Run under tools/with-postgres for live tests")
        import psycopg
        cls.psycopg = psycopg
        cls.databases = []
        cls.addClassCleanup(cls._drop)
        with psycopg.connect(cls.dsn, autocommit=True) as admin:
            for _ in range(2):
                name = f"bf_test_{uuid.uuid4().hex}"
                admin.execute(f'CREATE DATABASE "{name}"')
                cls.databases.append(name)
        with psycopg.connect(cls.dsn, dbname=cls.databases[0]) as source:
            source.execute(fx.POSTGRES_DDL)

    @classmethod
    def _drop(cls):
        with cls.psycopg.connect(cls.dsn, autocommit=True) as admin:
            for name in cls.databases:
                admin.execute(f'DROP DATABASE IF EXISTS "{name}"')

    def connect(self, which: int = 0):
        return self.psycopg.connect(self.dsn, dbname=self.databases[which])

    def test_live_pull_render_pull_is_exact(self):
        with self.connect(0) as conn:
            first = introspect.pull(conn)
        self.assertEqual([], introspect.validate(first))
        self.assertEqual(["authors", 'odd"name', "plain", "posts", "tags"],
                         [entry["name"] for entry in first["tables"]])
        statements = introspect.render_statements(first)
        with self.connect(1) as conn:
            for statement in statements:
                conn.execute(statement)
            conn.commit()
            second = introspect.pull(conn)
        self.maxDiff = None
        self.assertEqual(first, second)

    def test_generated_mode_roundtrip(self):
        with self.connect() as conn:
            try:
                mode = "virtual" if conn.info.server_version >= 180000 else "stored"
                conn.execute("CREATE SCHEMA generated_test")
                conn.execute(f"CREATE TABLE generated_test.t (n int, twice int GENERATED ALWAYS AS (n*2) {mode})")
                first = introspect.pull(conn, schema="generated_test")
                self.assertEqual(first["tables"][0]["columns"][1]["generated"]["mode"], mode)
                conn.execute("DROP TABLE generated_test.t")
                for statement in introspect.render_statements(first):
                    conn.execute(statement)
                self.assertEqual(introspect.pull(conn, schema="generated_test"), first)
                conn.execute("INSERT INTO generated_test.t(n) VALUES (21)")
                self.assertEqual(conn.execute("SELECT twice FROM generated_test.t").fetchone(), (42,))
            finally:
                conn.rollback()

    def test_live_reader_only_reads(self):
        with self.connect(0) as conn:
            seen = []

            def fetch(sql, params):
                seen.append(sql)
                # A host executor receives the dialect-neutral "?" placeholders and
                # binds them the way its own driver expects.
                cursor = conn.execute(sql.replace("?", "%s"), tuple(params))
                return cursor.fetchall()

            introspect.pull(fetch=fetch, dialect="postgres")
        self.assertTrue(seen)
        for sql in seen:
            self.assertEqual("SELECT", sql.lstrip().split(None, 1)[0].upper())

    def test_live_schema_filter(self):
        with self.connect(0) as conn:
            self.assertEqual(
                [entry["name"] for entry in introspect.pull(conn)["tables"]],
                [entry["name"] for entry in introspect.pull(conn, schema="public")["tables"]],
            )
            self.assertEqual(
                {"dialect": "postgres", "tables": []}, introspect.pull(conn, schema="pg_catalog")
            )

    def test_recorded_rows_match_the_live_catalog(self):
        with self.connect(0) as conn:
            live = introspect.pull(conn)
        replayed = introspect.pull(dialect="postgres", fetch=Replay())
        self.maxDiff = None
        self.assertEqual(live["tables"], replayed["tables"])


if __name__ == "__main__":
    unittest.main()
