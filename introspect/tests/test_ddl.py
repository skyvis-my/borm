"""DDL rendering: what round-trips, and what the renderer refuses instead of dropping."""

from __future__ import annotations

import unittest

import introspect

from .fixtures import (
    make_column as column,
    make_foreign_key as foreign_key,
    make_index as index,
    make_schema as schema,
    make_table as table,
)


class InputTestCase(unittest.TestCase):
    def test_non_dict_schema(self):
        for bad in (None, [], "sqlite", 7):
            with self.subTest(bad=bad):
                with self.assertRaises(introspect.RenderError):
                    introspect.render_statements(bad)

    def test_unknown_dialect(self):
        with self.assertRaises(introspect.RenderError):
            introspect.render_statements(schema("mysql", []))

    def test_missing_tables_key(self):
        self.assertEqual([], introspect.render_statements({"dialect": "sqlite"}))
        self.assertEqual("", introspect.render({"dialect": "postgres", "tables": []}))

    def test_render_is_the_script_form(self):
        tables = [table("t", [column("a")])]
        statements = introspect.render_statements(schema("sqlite", tables))
        self.assertEqual(";\n".join(statements) + ";\n", introspect.render(schema("sqlite", tables)))


class SQLiteRenderingTestCase(unittest.TestCase):
    def render(self, tables):
        return introspect.render_statements(schema("sqlite", tables))

    def test_stored_definition_is_replayed_verbatim(self):
        text = 'CREATE TABLE t ( a INTEGER PRIMARY KEY AUTOINCREMENT )'
        statements = self.render([table("t", [column("a")], definition=text)])
        self.assertEqual([text], statements)

    def test_trailing_semicolons_are_removed(self):
        statements = self.render([table("t", [column("a")], definition="CREATE TABLE t (a);;")])
        self.assertEqual(["CREATE TABLE t (a)"], statements)

    def test_quoting_of_names_needing_escapes(self):
        statements = self.render(
            [table('od"d', [column("a b")], primaryKey=["a b"], schema_name="side")]
        )
        self.assertIn('CREATE TABLE "side"."od""d"', statements[0])
        self.assertIn('"a b" text', statements[0])

    def test_untyped_and_not_null_columns(self):
        statements = self.render(
            [table("t", [column("a", type=""), column("b", type="TEXT", nullable=False)])]
        )
        self.assertIn('"a"', statements[0])
        self.assertIn('"b" TEXT NOT NULL', statements[0])

    def test_default_expression_parentheses(self):
        rendered = {}
        for value in ("json_object('k', 1)", "'text'", "0", "-1", "CURRENT_TIMESTAMP", "(1+2)"):
            statements = self.render([table("t", [column("a", default=value)])])
            rendered[value] = statements[0]
        self.assertIn('DEFAULT (json_object(\'k\', 1))', rendered["json_object('k', 1)"])
        self.assertIn("DEFAULT 'text'", rendered["'text'"])
        self.assertIn("DEFAULT 0", rendered["0"])
        self.assertIn("DEFAULT -1", rendered["-1"])
        self.assertIn("DEFAULT CURRENT_TIMESTAMP", rendered["CURRENT_TIMESTAMP"])
        self.assertIn("DEFAULT (1+2)", rendered["(1+2)"])

    def test_hidden_columns_are_skipped(self):
        statements = self.render([table("t", [column("a"), column("_rowid_", hidden=True)])])
        self.assertNotIn("_rowid_", statements[0])

    def test_primary_key_and_unique_clauses(self):
        statements = self.render(
            [
                table(
                    "t",
                    [column("a"), column("b"), column("c")],
                    primaryKey=["a", "b"],
                    indexes=[
                        index("sqlite_autoindex_t_1", ["c"], unique=True, origin="unique"),
                        index("i", ["b"]),
                    ],
                )
            ]
        )
        self.assertEqual(2, len(statements))
        self.assertIn('PRIMARY KEY ("a", "b")', statements[0])
        self.assertIn('UNIQUE ("c")', statements[0])
        self.assertEqual('CREATE INDEX "i" ON "t" ("b")', statements[1])

    def test_index_target_is_never_schema_qualified(self):
        statements = self.render(
            [table("t", [column("a")], schema_name="side", indexes=[index("i", ["a"])])]
        )
        self.assertEqual('CREATE INDEX "i" ON "t" ("a")', statements[1])

    def test_unique_index_definition_is_used_when_partial(self):
        definition = "CREATE UNIQUE INDEX i ON t (a) WHERE a IS NOT NULL"
        statements = self.render(
            [
                table(
                    "t",
                    [column("a")],
                    indexes=[
                        index("i", ["a"], unique=True, origin="unique", partial=True,
                              definition=definition)
                    ],
                )
            ]
        )
        self.assertEqual(2, len(statements))
        self.assertEqual(definition, statements[1])

    def test_foreign_key_clause_details(self):
        statements = self.render(
            [
                table(
                    "t",
                    [column("a"), column("b")],
                    foreignKeys=[
                        foreign_key(["a"], "u"),
                        foreign_key(["b"], "v", ["id"], onDelete="CASCADE", match="NONE"),
                        foreign_key(["a", "b"], "w", ["x", "y"], onUpdate="SET DEFAULT",
                                    match="FULL"),
                    ],
                )
            ]
        )
        self.assertIn('FOREIGN KEY ("a") REFERENCES "u"', statements[0])
        self.assertIn('FOREIGN KEY ("b") REFERENCES "v" ("id") ON DELETE CASCADE', statements[0])
        self.assertIn(
            'FOREIGN KEY ("a", "b") REFERENCES "w" ("x", "y") MATCH FULL ON UPDATE SET DEFAULT',
            statements[0],
        )
        self.assertNotIn("MATCH NONE", statements[0])
        self.assertNotIn("NO ACTION", statements[0])

    def test_tables_render_in_a_stable_order(self):
        statements = self.render(
            [table("z", [column("a")], schema_name="main"), table("a", [column("b")], schema_name="main")]
        )
        self.assertIn('"a"', statements[0])
        self.assertIn('"z"', statements[1])

    def test_generated_column_needs_its_expression(self):
        with self.assertRaises(introspect.RenderError):
            self.render([table("t", [column("g", generated={"mode": "virtual", "expression": None})])])
        statements = self.render(
            [table("t", [column("g", generated={"mode": "stored", "expression": "1 + 1"})])]
        )
        self.assertIn('"g" text GENERATED ALWAYS AS (1 + 1) STORED', statements[0])

    def test_empty_table_list(self):
        self.assertEqual([], self.render([]))


class PostgresRenderingTestCase(unittest.TestCase):
    def render(self, tables):
        return introspect.render_statements(schema("postgres", tables))

    def test_by_default_identity(self):
        statements = self.render(
            [table("t", [column("id", type="integer", nullable=False, identity="by-default")],
                   primaryKey=["id"])]
        )
        self.assertIn('"id" integer NOT NULL GENERATED BY DEFAULT AS IDENTITY', statements[0])

    def test_unknown_sequence_emits_no_create_statement(self):
        statements = self.render(
            [
                table(
                    "t",
                    [
                        column(
                            "id",
                            type="integer",
                            nullable=False,
                            default="nextval('other.t_id_seq'::regclass)",
                            sequence={
                                "name": "other.t_id_seq", "schema": None, "owned": False,
                                "start": None, "increment": None, "minimum": None,
                                "maximum": None, "cycle": None, "cache": None,
                            },
                        )
                    ],
                )
            ]
        )
        self.assertEqual(1, len(statements))
        self.assertIn("DEFAULT nextval('other.t_id_seq'::regclass)", statements[0])

    def test_shared_sequence_is_created_once(self):
        shared = {
            "name": "s", "schema": "public", "owned": True, "start": 1, "increment": 1,
            "minimum": 1, "maximum": 100, "cycle": True, "cache": 5,
        }
        statements = self.render(
            [
                table("a", [column("x", nullable=False, type="integer", sequence=shared)]),
                table("b", [column("y", nullable=False, type="integer", sequence=shared)]),
            ]
        )
        self.assertEqual(1, len([sql for sql in statements if sql.startswith("CREATE SEQUENCE")]))
        # A sequence can only be OWNED BY one column, so the claim is emitted once.
        self.assertEqual(1, len([sql for sql in statements if "OWNED BY" in sql]))
        self.assertIn("CYCLE", statements[0])
        self.assertIn("CACHE 5", statements[0])

    def test_check_constraint_clauses(self):
        statements = self.render(
            [
                table(
                    "t",
                    [column("a", type="integer")],
                    checkConstraints=[{"name": "ck", "definition": "CHECK ((a > 0))",
                                       "validated": True}],
                )
            ]
        )
        self.assertIn('CONSTRAINT "ck" CHECK ((a > 0))', statements[0])

    def test_index_without_a_definition_is_refused(self):
        with self.assertRaises(introspect.RenderError):
            self.render(
                [table("t", [column("a")], indexes=[index("i", ["a"])])]
            )

    def test_primary_index_without_a_constraint_name_is_refused(self):
        entry = index("t_pkey", ["a"], unique=True, primary=True, origin="primary",
                      definition="CREATE UNIQUE INDEX t_pkey ON public.t USING btree (a)")
        with self.assertRaises(introspect.RenderError):
            self.render([table("t", [column("a")], primaryKey=["a"], indexes=[entry])])

    def test_tables_are_ordered_by_schema_then_name(self):
        statements = self.render(
            [table("z", [column("a")], schema_name="public"), table("a", [column("b")], schema_name="app")]
        )
        self.assertIn('CREATE TABLE "app"."a"', statements[0])
        self.assertIn('CREATE TABLE "public"."z"', statements[1])

    def test_generated_column_without_an_expression_is_refused(self):
        with self.assertRaises(introspect.RenderError):
            self.render([table("t", [column("g", generated={"mode": "stored", "expression": None})])])

    def test_column_type_is_emitted_verbatim(self):
        statements = self.render([table("t", [column("a", type="double precision", nullable=False)])])
        self.assertIn('"a" double precision NOT NULL', statements[0])


if __name__ == "__main__":
    unittest.main()
