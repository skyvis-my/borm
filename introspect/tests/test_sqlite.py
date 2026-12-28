"""SQLite catalog reads against disposable local databases."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

import introspect

from . import fixtures as fx


class SQLiteTestCase(unittest.TestCase):
    """One disposable file database per test, removed on teardown."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = self._open("source.db", fx.SQLITE_DDL)
        self.addCleanup(self.conn.close)

    def _path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def _open(self, name: str, ddl: str | None = None) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path(name))
        self.addCleanup(conn.close)
        if ddl:
            conn.executescript(ddl)
            conn.commit()
        return conn

    def pull(self, **kwargs):
        return introspect.pull(self.conn, **kwargs)


class ShapeTestCase(SQLiteTestCase):
    def test_top_level_shape(self):
        schema = self.pull()
        self.assertEqual({"dialect", "tables"}, set(schema))
        self.assertEqual("sqlite", schema["dialect"])
        self.assertIsInstance(schema["tables"], list)
        self.assertTrue(schema["tables"])

    def test_table_and_child_keys(self):
        for entry in self.pull()["tables"]:
            self.assertEqual(fx.TABLE_KEYS, set(entry))
            self.assertEqual("main", entry["schema"])
            for column in entry["columns"]:
                self.assertEqual(fx.COLUMN_KEYS, set(column))
            for one in entry["indexes"]:
                self.assertEqual(fx.INDEX_KEYS, set(one))
            for key in entry["foreignKeys"]:
                self.assertEqual(fx.FOREIGN_KEY_KEYS, set(key))

    def test_tables_are_sorted_and_unique(self):
        names = [entry["name"] for entry in self.pull()["tables"]]
        self.assertEqual(sorted(names), names)
        self.assertEqual(len(names), len(set(names)))

    def test_schema_is_json_serialisable(self):
        import json

        round_tripped = json.loads(json.dumps(self.pull()))
        self.assertEqual(self.pull(), round_tripped)


class ExclusionTestCase(SQLiteTestCase):
    def test_migration_history_table_is_excluded(self):
        names = [entry["name"] for entry in self.pull()["tables"]]
        self.assertNotIn("_bloodflow_migrations", names)
        self.assertNotIn(introspect.MIGRATIONS_TABLE, names)

    def test_internal_and_temp_objects_are_excluded(self):
        self.conn.execute("INSERT INTO authors (name) VALUES ('ada')")  # creates sqlite_sequence
        self.conn.commit()
        self.assertTrue(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'"
            ).fetchone()
        )
        names = [entry["name"] for entry in self.pull()["tables"]]
        self.assertNotIn("sqlite_sequence", names)
        for entry in self.pull()["tables"]:
            self.assertFalse(entry["name"].startswith("sqlite_"))

    def test_views_are_not_reported_as_tables(self):
        names = [entry["name"] for entry in self.pull()["tables"]]
        self.assertNotIn("post_titles", names)

    def test_extra_exclusions(self):
        names = [entry["name"] for entry in self.pull(exclude={"tags", "plain"})["tables"]]
        self.assertNotIn("tags", names)
        self.assertIn("posts", names)

    def test_empty_database(self):
        empty = self._open("empty.db")
        self.assertEqual({"dialect": "sqlite", "tables": []}, introspect.pull(empty))


class ColumnTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        self.schema = self.pull()
        self.posts = fx.table(self.schema, "posts")

    def test_declared_types_and_nullability(self):
        self.assertEqual(
            {"name": "slug", "type": "TEXT", "nullable": False, "default": None,
             "generated": None, "identity": None, "sequence": None, "hidden": False},
            fx.column(self.posts, "slug"),
        )

    def test_literal_and_expression_defaults(self):
        self.assertEqual("'untitled'", fx.column(self.posts, "title")["default"])
        self.assertEqual("json_object('k', 1)", fx.column(self.posts, "meta")["default"])

    def test_generated_column(self):
        generated = fx.column(self.posts, "searches")["generated"]
        self.assertEqual({"mode": "virtual", "expression": None}, generated)

    def test_untyped_column_reports_an_empty_type(self):
        tags = fx.table(self.schema, "tags")
        self.assertEqual("", fx.column(tags, "name")["type"])

    def test_collation_is_not_modelled(self):
        nickname = fx.column(fx.table(self.schema, "authors"), "nickname")
        self.assertEqual("TEXT", nickname["type"])  # COLLATE NOCASE stays in the DDL text

    def test_column_order_matches_declaration(self):
        self.assertEqual(
            ["id", "slug", "author_id", "title", "meta", "searches"],
            [column["name"] for column in self.posts["columns"]],
        )


class KeyTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        self.schema = self.pull()
        self.posts = fx.table(self.schema, "posts")

    def test_composite_primary_key_order(self):
        self.assertEqual(["id", "slug"], self.posts["primaryKey"])

    def test_single_column_primary_key(self):
        self.assertEqual(["id"], fx.table(self.schema, "authors")["primaryKey"])

    def test_integer_primary_key_creates_no_index(self):
        authors = fx.table(self.schema, "authors")
        self.assertFalse([one for one in authors["indexes"] if one["primary"]])
        self.assertTrue(authors["indexes"])  # the UNIQUE column still has one

    def test_rowid_alias_pk_has_no_not_null_flag(self):
        self.assertTrue(fx.column(fx.table(self.schema, "authors"), "id")["nullable"])

    def test_without_rowid_primary_key_has_an_index(self):
        rowidless = fx.table(self.schema, "rowidless")
        primary = [one for one in rowidless["indexes"] if one["primary"]]
        self.assertEqual(["a"], primary[0]["columns"])
        self.assertEqual("primary", primary[0]["origin"])

    def test_check_constraints_are_not_structural_in_sqlite(self):
        self.assertIsNone(fx.table(self.schema, "authors")["checkConstraints"])
        self.assertIn("CHECK (length(name) > 0)", fx.table(self.schema, "authors")["definition"])


class IndexTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        self.posts = fx.table(self.pull(), "posts")

    def test_unique_constraint_origin(self):
        unique = [one for one in self.posts["indexes"] if one["origin"] == "unique"]
        self.assertEqual([["author_id", "slug"]], [one["columns"] for one in unique])
        self.assertTrue(unique[0]["unique"])
        self.assertFalse(unique[0]["primary"])

    def test_partial_index(self):
        partial = fx.index(self.posts, "px")
        self.assertTrue(partial["partial"])
        self.assertEqual("explicit", partial["origin"])
        self.assertIsNone(partial["predicate"])  # only sqlite_master keeps the WHERE text
        self.assertEqual("CREATE INDEX px ON posts (author_id) WHERE author_id > 5",
                         partial["definition"])

    def test_expression_index(self):
        expression = fx.index(self.posts, "pe")
        self.assertTrue(expression["expressions"])
        self.assertEqual(["author_id"], expression["columns"])

    def test_method_is_unknown_for_sqlite(self):
        self.assertIsNone(fx.index(self.posts, "px")["method"])


class ForeignKeyTestCase(SQLiteTestCase):
    def setUp(self):
        super().setUp()
        self.posts = fx.table(self.pull(), "posts")

    def test_inline_reference_action(self):
        cascades = [one for one in self.posts["foreignKeys"] if one["onDelete"] == "CASCADE"]
        self.assertEqual(1, len(cascades))
        self.assertEqual(["author_id"], cascades[0]["columns"])
        self.assertEqual("authors", cascades[0]["referencedTable"])
        self.assertEqual(["id"], cascades[0]["referencedColumns"])

    def test_named_reference_actions(self):
        named = [one for one in self.posts["foreignKeys"] if one["onUpdate"] == "SET NULL"]
        self.assertEqual(1, len(named))
        self.assertIsNone(named[0]["name"])  # pragma_foreign_key_list reports no name
        self.assertIsNone(named[0]["deferrable"])  # deferral is only in the table text
        self.assertIsNone(named[0]["definition"])

    def test_multi_column_foreign_key(self):
        tags = fx.table(self.pull(), "tags")
        key = tags["foreignKeys"][0]
        self.assertEqual(["post_id", "slug"], key["columns"])
        self.assertEqual(["id", "slug"], key["referencedColumns"])
        self.assertEqual("CASCADE", key["onDelete"])
        self.assertEqual("NO ACTION", key["onUpdate"])
        self.assertEqual("main", key["referencedSchema"])

    def test_foreign_key_parity_after_rebuild(self):
        rebuilt = self._rebuild(self.pull())
        self.assertEqual(self.posts["foreignKeys"], rebuilt["foreignKeys"])

    def _rebuild(self, schema):
        conn = self._open("rebuild-fk.db")
        for statement in introspect.render_statements(schema):
            conn.execute(statement)
        return fx.table(introspect.pull(conn), "posts")


class RoundTripTestCase(SQLiteTestCase):
    def _apply(self, name: str, schema) -> sqlite3.Connection:
        conn = self._open(name)
        for statement in introspect.render_statements(schema):
            conn.execute(statement)
        conn.commit()
        return conn

    def test_pull_render_pull_is_exact(self):
        first = self.pull()
        second = introspect.pull(self._apply("rebuilt.db", first))
        self.maxDiff = None
        self.assertEqual(first, second)

    def test_round_trip_is_idempotent(self):
        first = self.pull()
        second = introspect.pull(self._apply("once.db", first))
        third = introspect.pull(self._apply("twice.db", second))
        self.assertEqual(second, third)

    def test_rendered_schema_validates(self):
        self.assertEqual([], introspect.validate(self.pull()))

    def test_rebuilt_database_enforces_the_same_constraints(self):
        rebuilt = self._apply("rows.db", self.pull())
        rebuilt.execute("PRAGMA foreign_keys = ON")
        rebuilt.execute("INSERT INTO authors (name) VALUES ('grace')")
        rebuilt.execute("INSERT INTO posts (id, slug, author_id) VALUES (2, 'b', 1)")
        with self.assertRaises(sqlite3.IntegrityError):
            rebuilt.execute("INSERT INTO posts (id, slug, author_id) VALUES (3, 'b', 1)")
        with self.assertRaises(sqlite3.IntegrityError):
            rebuilt.execute("INSERT INTO posts (id, slug, author_id) VALUES (4, 'c', 99)")
        with self.assertRaises(sqlite3.IntegrityError):
            rebuilt.execute("INSERT INTO authors (name) VALUES ('')")
        with self.assertRaises(sqlite3.IntegrityError):
            rebuilt.execute("INSERT INTO rowidless (a) VALUES (NULL)")
        self.assertEqual(1, rebuilt.execute("SELECT count(*) FROM posts").fetchone()[0])


class StructuralFallbackTestCase(unittest.TestCase):
    """Hosts such as D1 may expose the pragmas but not ``sqlite_master`` text."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = self._open("structural.db", fx.SQLITE_STRUCTURAL_DDL)

    def _open(self, name, ddl=None):
        conn = sqlite3.connect(os.path.join(self.tmp.name, name))
        self.addCleanup(conn.close)
        if ddl:
            conn.executescript(ddl)
        return conn

    def _stripped(self, schema):
        for entry in schema["tables"]:
            entry["definition"] = None
            for one in entry["indexes"]:
                one["definition"] = None
        return schema

    def test_structural_render_recreates_the_contract(self):
        original = fx.contract_view(introspect.pull(self.conn))
        rebuilt = self._open("rebuilt.db")
        for statement in introspect.render_statements(self._stripped(introspect.pull(self.conn))):
            rebuilt.execute(statement)
        self.maxDiff = None
        self.assertEqual(original, fx.contract_view(introspect.pull(rebuilt)))

    def test_structural_render_keeps_names_actions_and_predicates(self):
        joined = "\n".join(
            introspect.render_statements(self._stripped(introspect.pull(self.conn)))
        )
        self.assertIn('CREATE TABLE "main"."posts"', joined)
        self.assertIn('PRIMARY KEY ("id", "slug")', joined)
        self.assertIn('UNIQUE ("author_id", "slug")', joined)
        self.assertIn('DEFAULT \'untitled\'', joined)
        self.assertIn(
            'FOREIGN KEY ("post_id", "slug") REFERENCES "posts" ("id", "slug") '
            'ON DELETE CASCADE ON UPDATE SET NULL',
            joined,
        )
        self.assertIn('CREATE INDEX "pa" ON "posts" ("author_id", "title")', joined)
        self.assertIn('CREATE UNIQUE INDEX "ps" ON "posts" ("slug")', joined)
        self.assertNotIn("_bloodflow_migrations", joined)

    def test_generated_column_without_a_definition_is_refused(self):
        rich = sqlite3.connect(os.path.join(self.tmp.name, "source.db"))
        rich.executescript(fx.SQLITE_DDL)
        schema = self._stripped(introspect.pull(rich))
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema)

    def test_partial_index_without_a_definition_is_refused(self):
        schema = self._stripped(introspect.pull(self.conn))
        posts = fx.table(schema, "posts")
        posts["indexes"].append(
            {
                "name": "partial",
                "columns": ["slug"],
                "unique": False,
                "primary": False,
                "origin": "explicit",
                "partial": True,
                "predicate": None,
                "method": None,
                "expressions": False,
                "constraint": None,
                "definition": None,
            }
        )
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema)

    def test_expression_index_without_a_definition_is_refused(self):
        schema = self._stripped(introspect.pull(self.conn))
        posts = fx.table(schema, "posts")
        posts["indexes"].append(
            {
                "name": "expr",
                "columns": [],
                "unique": False,
                "primary": False,
                "origin": "explicit",
                "partial": False,
                "predicate": None,
                "method": None,
                "expressions": True,
                "constraint": None,
                "definition": None,
            }
        )
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema)


class HostAdapterTestCase(SQLiteTestCase):
    def test_pull_through_a_fetch_callable(self):
        def fetch(sql, params):
            self.assertTrue(sql.lstrip().upper().startswith("WITH"))
            return self.conn.execute(sql, params).fetchall()

        schema = introspect.pull(dialect="sqlite", fetch=fetch)
        self.assertEqual(self.pull(), schema)

    def test_fetch_rows_may_be_mappings(self):
        def fetch(sql, params):
            cursor = self.conn.execute(sql, params)
            columns = [description[0] for description in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

        schema = introspect.pull(dialect="sqlite", fetch=fetch)
        self.assertEqual([entry["name"] for entry in self.pull()["tables"]],
                         [entry["name"] for entry in schema["tables"]])

    def test_reader_is_read_only(self):
        seen = []

        def fetch(sql, params):
            seen.append(sql)
            return self.conn.execute(sql, params).fetchall()

        introspect.pull(dialect="sqlite", fetch=fetch)
        self.assertTrue(seen)
        for sql in seen:
            words = sql.lstrip().upper().split(None, 1)
            self.assertIn(words[0], {"WITH", "SELECT"})

    def test_old_sqlite_falls_back_to_table_info_and_index_info(self):
        def fetch(sql, params):
            if "pragma_table_xinfo" in sql or "pragma_index_xinfo" in sql:
                raise sqlite3.OperationalError("no such table function: 'pragma_table_xinfo'")
            return self.conn.execute(sql, params).fetchall()

        schema = introspect.pull(dialect="sqlite", fetch=fetch)
        posts = fx.table(schema, "posts")
        self.assertNotIn("searches", [column["name"] for column in posts["columns"]])
        self.assertEqual(["id", "slug"], posts["primaryKey"])
        named = {one["name"] for one in posts["indexes"] if not one["name"].startswith("sqlite_")}
        self.assertEqual({"px", "pe"}, named)

    def test_generated_columns_survive_when_xinfo_is_available(self):
        posts = fx.table(self.pull(), "posts")
        self.assertIn("searches", [column["name"] for column in posts["columns"]])


class SchemaScopeTestCase(SQLiteTestCase):
    def test_default_schema_is_main(self):
        self.assertEqual("main", self.pull()["tables"][0]["schema"])

    def test_attached_schema(self):
        side = self._path("side.db")
        self.conn.execute("ATTACH DATABASE ? AS side", (side,))
        self.conn.execute("CREATE TABLE side.side_t (x INTEGER PRIMARY KEY, y TEXT UNIQUE)")
        self.conn.execute("CREATE TABLE main.only_main (z TEXT)")
        attached = introspect.pull(self.conn, schema="side")
        self.assertEqual(["side_t"], [entry["name"] for entry in attached["tables"]])
        self.assertEqual("side", attached["tables"][0]["schema"])
        self.assertIn("CREATE TABLE side_t", fx.table(attached, "side_t")["definition"])
        self.assertIn("only_main", [entry["name"] for entry in self.pull()["tables"]])

    def test_unknown_schema_raises(self):
        with self.assertRaises(introspect.CatalogReadError):
            self.pull(schema="nope")

    def test_cursor_is_accepted(self):
        schema = introspect.pull(self.conn.cursor())
        self.assertEqual([entry["name"] for entry in self.pull()["tables"]],
                         [entry["name"] for entry in schema["tables"]])


if __name__ == "__main__":
    unittest.main()
