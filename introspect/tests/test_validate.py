"""Offline validation: the checks run without a connection, over any schema dict."""

from __future__ import annotations

import unittest

import introspect

from . import fixtures as fx
from .fixtures import (
    make_column as column,
    make_foreign_key as foreign_key,
    make_index as index,
    make_schema as schema,
    make_table as table,
)


class ValidateTestCase(unittest.TestCase):
    def base(self):
        return schema(
            "sqlite",
            [
                table(
                    "authors",
                    [column("id", type="INTEGER", nullable=False), column("name")],
                    schema_name="main",
                    primaryKey=["id"],
                    indexes=[
                        index("authors_name_uq", ["name"], unique=True, origin="unique"),
                        index("authors_pkey", ["id"], unique=True, primary=True, origin="primary"),
                    ],
                ),
                table(
                    "posts",
                    [column("id", type="INTEGER", nullable=False), column("author_id")],
                    schema_name="main",
                    primaryKey=["id"],
                    indexes=[index("posts_pkey", ["id"], unique=True, primary=True, origin="primary")],
                    foreignKeys=[foreign_key(["author_id"], "authors", ["id"])],
                ),
            ],
        )

    def check(self, document):
        return introspect.validate(document)

    def paths(self, document, level="error"):
        """Unique offending paths, sorted (one check can report a path twice)."""
        return sorted(
            {issue["path"] for issue in self.check(document) if issue["level"] == level}
        )

    def messages(self, document, level="error"):
        return " ".join(
            issue["message"] for issue in self.check(document) if issue["level"] == level
        )

    def test_valid_document_has_no_issues(self):
        self.assertEqual([], self.check(self.base()))

    def test_issue_shape(self):
        issues = self.check({"dialect": "oracle", "tables": []})
        self.assertEqual([{"level", "path", "message"}], [set(issue) for issue in issues])
        self.assertEqual("error", issues[0]["level"])
        self.assertEqual("$.dialect", issues[0]["path"])

    # -- top level ---------------------------------------------------------

    def test_non_dict_input(self):
        self.assertEqual(["$"], self.paths(None))
        self.assertIn("schema must be a dict", self.messages(None))

    def test_unknown_dialect(self):
        self.assertEqual(["$.dialect"], self.paths(schema("mysql", [])))

    def test_tables_must_be_a_list(self):
        self.assertEqual(["$.tables"], self.paths({"dialect": "sqlite", "tables": {}}))
        self.assertEqual(["$.tables"], self.paths({"dialect": "sqlite"}))

    def test_table_must_be_a_dict(self):
        self.assertEqual(["$.tables[0]"], self.paths(schema("sqlite", ["posts"])))

    def test_postgres_and_sqlite_share_one_validator(self):
        document = schema("postgres", [table("t", [column("a")])])
        self.assertEqual([], self.check(document))

    # -- tables ------------------------------------------------------------

    def test_missing_required_keys(self):
        document = schema("sqlite", [{"name": "t"}])
        self.assertEqual(
            [
                "$.tables[0].columns",
                "$.tables[0].foreignKeys",
                "$.tables[0].indexes",
                "$.tables[0].primaryKey",
                "$.tables[0].schema",
            ],
            self.paths(document),
        )

    def test_name_and_schema_types(self):
        self.assertEqual(
            ["$.tables[0].name"], self.paths(schema("sqlite", [table("", [column("a")])]))
        )
        self.assertEqual(
            ["$.tables[0].name"],
            self.paths(schema("sqlite", [{"name": None, "schema": "main", "columns": [column("a")],
                                          "primaryKey": [], "indexes": [], "foreignKeys": []}])),
        )
        self.assertEqual(
            ["$.tables[0].schema"], self.paths(schema("sqlite", [table("t", [column("a")], schema_name=7)]))
        )

    def test_duplicate_tables(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main"), table("t", [column("a")], schema_name="main")],
        )
        self.assertEqual(["$.tables[1].name"], self.paths(document))
        self.assertIn("duplicate table", self.messages(document))

    def test_same_name_in_two_schemas_is_allowed(self):
        document = schema(
            "postgres",
            [table("t", [column("a")], schema_name="app"), table("t", [column("a")], schema_name="report")],
        )
        self.assertEqual([], self.check(document))

    def test_migration_table_is_a_warning_not_an_error(self):
        document = schema(
            "sqlite",
            [table(introspect.MIGRATIONS_TABLE, [column("id")], schema_name="main")],
        )
        self.assertEqual(["$.tables[0].name"], self.paths(document, "warning"))
        self.assertEqual([], self.paths(document))

    def test_columns_must_be_a_non_empty_list(self):
        self.assertEqual(["$.tables[0].columns"], self.paths(schema("sqlite", [table("t", [])])))
        self.assertEqual(
            ["$.tables[0].columns"], self.paths(schema("sqlite", [table("t", "a")]))
        )

    def test_column_must_be_a_dict(self):
        self.assertEqual(
            ["$.tables[0].columns[0]"], self.paths(schema("sqlite", [table("t", ["id"])]))
        )

    # -- columns -----------------------------------------------------------

    def test_missing_column_keys(self):
        document = schema("sqlite", [table("t", [{"name": "a"}], schema_name="main")])
        self.assertEqual(
            [
                "$.tables[0].columns[0].default",
                "$.tables[0].columns[0].nullable",
                "$.tables[0].columns[0].type",
            ],
            self.paths(document),
        )

    def test_column_field_types(self):
        self.assertEqual(
            ["$.tables[0].columns[0].name"],
            self.paths(schema("sqlite", [table("t", [column("")])])),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].type"],
            self.paths(schema("sqlite", [table("t", [column("a", type=5)])])),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].nullable"],
            self.paths(schema("sqlite", [table("t", [column("a", nullable="yes")])])),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].default"],
            self.paths(schema("sqlite", [table("t", [column("a", default=7)])])),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].hidden"],
            self.paths(schema("sqlite", [table("t", [column("a", hidden=1)])])),
        )

    def test_generated_column_shape(self):
        self.assertEqual(
            ["$.tables[0].columns[0].generated"],
            self.paths(schema("sqlite", [table("t", [column("a", generated="virtual")])])),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].generated.mode"],
            self.paths(
                schema("sqlite", [table("t", [column("a", generated={"mode": "always"})])])
            ),
        )
        self.assertEqual(
            ["$.tables[0].columns[0].default"],
            self.paths(
                schema(
                    "sqlite",
                    [table("t", [column("a", default="0", generated={"mode": "virtual"})])],
                )
            ),
        )
        self.assertIn("generated columns must not set a default", self.messages(
            schema("sqlite", [table("t", [column("a", default="0", generated={"mode": "virtual"})])])
        ))

    def test_identity_vocabulary(self):
        bad = schema("sqlite", [table("t", [column("a", identity="yes")])])
        self.assertEqual(["$.tables[0].columns[0].identity"], self.paths(bad))
        good = schema("postgres", [table("t", [column("a", identity="always")])])
        self.assertEqual([], self.check(good))
        conflict = schema(
            "postgres",
            [table("t", [column("a", identity="by-default", default="nextval('s'::regclass)")])],
        )
        self.assertEqual(["$.tables[0].columns[0].default"], self.paths(conflict))

    def test_sequence_shape(self):
        bad = schema("postgres", [table("t", [column("a", sequence="s")])])
        self.assertEqual(["$.tables[0].columns[0].sequence"], self.paths(bad))
        anonymous = schema("postgres", [table("t", [column("a", sequence={})])])
        self.assertEqual(["$.tables[0].columns[0].sequence"], self.paths(anonymous))
        lonely = schema("postgres", [table("t", [column("a", sequence={"name": "s"})])])
        self.assertEqual(["$.tables[0].columns[0].sequence"], self.paths(lonely, "warning"))
        self.assertEqual([], self.paths(lonely))

    # -- primary key and indexes -------------------------------------------

    def test_primary_key_must_name_known_columns(self):
        unknown = schema("sqlite", [table("t", [column("a")], schema_name="main", primaryKey=["z"])])
        self.assertEqual(["$.tables[0].primaryKey"], self.paths(unknown))
        self.assertIn("unknown column 'z'", self.messages(unknown))
        typed = schema("sqlite", [table("t", [column("a")], schema_name="main", primaryKey=[3])])
        self.assertEqual(["$.tables[0].primaryKey"], self.paths(typed))
        self.assertIn("expected a list of column names", self.messages(typed))

    def test_primary_key_duplicates(self):
        document = schema(
            "sqlite", [table("t", [column("a")], schema_name="main", primaryKey=["a", "a"])]
        )
        self.assertEqual(["$.tables[0].primaryKey"], self.paths(document))
        self.assertIn("duplicate column names", self.messages(document))

    def test_indexes_must_be_a_list(self):
        document = schema("sqlite", [{"name": "t", "schema": "main", "columns": [column("a")],
                                      "primaryKey": [], "indexes": None, "foreignKeys": []}])
        self.assertEqual(["$.tables[0].indexes"], self.paths(document))

    def test_index_names(self):
        document = schema(
            "sqlite",
            [
                table(
                    "t",
                    [column("a")],
                    schema_name="main",
                    indexes=[index("i", ["a"]), index("i", ["a"])],
                )
            ],
        )
        self.assertEqual(["$.tables[0].indexes[1].name"], self.paths(document))
        self.assertEqual(
            ["$.tables[0].indexes[0].name"],
            self.paths(
                schema("sqlite", [table("t", [column("a")], schema_name="main", indexes=[index("")])])
            ),
        )

    def test_index_origin_vocabulary(self):
        document = schema(
            "sqlite", [table("t", [column("a")], schema_name="main", indexes=[index("i", ["a"], origin="pk")])]
        )
        self.assertEqual(["$.tables[0].indexes[0].origin"], self.paths(document))

    def test_index_columns_reference_the_table(self):
        document = schema(
            "sqlite", [table("t", [column("a")], schema_name="main", indexes=[index("i", ["z"])])]
        )
        self.assertEqual(["$.tables[0].indexes[0].columns"], self.paths(document))
        self.assertIn("unknown column 'z'", self.messages(document))

    def test_index_columns_must_be_names(self):
        document = schema(
            "sqlite", [table("t", [column("a")], schema_name="main", indexes=[index("i", [7])])]
        )
        self.assertEqual(["$.tables[0].indexes[0].columns"], self.paths(document))

    def test_expression_indexes_may_reference_nothing(self):
        document = schema(
            "sqlite",
            [
                table(
                    "t",
                    [column("a")],
                    schema_name="main",
                    indexes=[index("i", ["lower(a)"], expressions=True)],
                )
            ],
        )
        self.assertEqual([], self.check(document))
        naked = schema(
            "postgres",
            [table("t", [column("a")], indexes=[index("i", [], expressions=True)])],
        )
        self.assertEqual(["$.tables[0].indexes[0].columns"], self.paths(naked, "warning"))

    def test_index_flags_are_boolean(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main", indexes=[index("i", ["a"], unique=1)])],
        )
        self.assertEqual(["$.tables[0].indexes[0].unique"], self.paths(document))

    def test_primary_index_must_match_the_primary_key(self):
        document = schema(
            "sqlite",
            [
                table(
                    "t",
                    [column("a"), column("b")],
                    schema_name="main",
                    primaryKey=["a"],
                    indexes=[index("t_pkey", ["b"], primary=True, unique=True, origin="primary")],
                )
            ],
        )
        self.assertEqual(["$.tables[0].indexes[0].columns"], self.paths(document))
        self.assertIn("primary index must match primaryKey", self.messages(document))

    def test_partial_index_without_any_text_is_a_warning(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main", indexes=[index("i", ["a"], partial=True)])],
        )
        self.assertEqual(["$.tables[0].indexes[0].predicate"], self.paths(document, "warning"))
        self.assertEqual([], self.paths(document))
        with_definition = schema(
            "sqlite",
            [
                table(
                    "t",
                    [column("a")],
                    schema_name="main",
                    indexes=[index("i", ["a"], partial=True, definition="CREATE INDEX i ON t (a)")],
                )
            ],
        )
        self.assertEqual([], self.check(with_definition))

    # -- foreign keys ------------------------------------------------------

    def test_foreign_keys_must_be_a_list_of_dicts(self):
        document = schema("sqlite", [table("t", [column("a")], schema_name="main", foreignKeys=["fk"])])
        self.assertEqual(["$.tables[0].foreignKeys[0]"], self.paths(document))

    def test_foreign_key_columns(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main", foreignKeys=[foreign_key(["z"], "u")])],
        )
        self.assertEqual(["$.tables[0].foreignKeys[0].columns"], self.paths(document))
        self.assertEqual(
            ["$.tables[0].foreignKeys[0].columns"],
            self.paths(schema("sqlite", [table("t", [column("a")], schema_name="main",
                                                foreignKeys=[foreign_key([], "u")])])),
        )

    def test_referenced_table_must_be_named(self):
        document = schema(
            "sqlite",
            [
                table("t", [column("a")], schema_name="main",
                      foreignKeys=[foreign_key(["a"], None)])
            ],
        )
        self.assertEqual(["$.tables[0].foreignKeys[0].referencedTable"], self.paths(document))

    def test_referenced_column_count(self):
        document = schema(
            "sqlite",
            [
                table("t", [column("a"), column("b")], schema_name="main",
                      foreignKeys=[foreign_key(["a", "b"], "u", ["id"])])
            ],
        )
        self.assertEqual(["$.tables[0].foreignKeys[0].referencedColumns"], self.paths(document))
        self.assertEqual(
            ["$.tables[0].foreignKeys[0].referencedColumns"],
            self.paths(
                schema("sqlite", [table("t", [column("a")], schema_name="main",
                                        foreignKeys=[foreign_key(["a"], "u", referencedColumns=None)])])
            ),
        )

    def test_referential_action_vocabulary(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main",
                   foreignKeys=[foreign_key(["a"], "u", onDelete="cascade")])],
        )
        self.assertEqual(["$.tables[0].foreignKeys[0]"], self.paths(document))
        self.assertIn("referential actions", self.messages(document))
        for action in ("NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT"):
            ok = schema("postgres", [table("t", [column("a")],
                                           foreignKeys=[foreign_key(["a"], "u", onDelete=action)])])
            self.assertEqual([], self.paths(ok), action)

    def test_match_vocabulary(self):
        for match in (None, "NONE", "SIMPLE", "PARTIAL", "FULL"):
            self.assertEqual(
                [],
                self.paths(schema("postgres", [table("t", [column("a")],
                                                    foreignKeys=[foreign_key(["a"], "u", match=match)])])),
                match,
            )
        self.assertEqual(
            ["$.tables[0].foreignKeys[0].match"],
            self.paths(schema("postgres", [table("t", [column("a")],
                                                 foreignKeys=[foreign_key(["a"], "u", match="FUUL")])])),
        )

    def test_foreign_key_to_a_table_outside_the_read_is_a_warning(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main",
                   foreignKeys=[foreign_key(["a"], "authors", ["id"])])],
        )
        self.assertEqual([], self.paths(document))
        self.assertEqual(["$.tables[0].foreignKeys[0]"], self.paths(document, "warning"))
        self.assertIn("excluded from the read", self.messages(document, "warning"))

    def test_foreign_key_across_schemas(self):
        document = schema(
            "postgres",
            [
                table("authors", [column("id", nullable=False)], schema_name="report"),
                table("t", [column("a")],
                      foreignKeys=[foreign_key(["a"], "authors", ["id"], referencedSchema="report")]),
            ],
        )
        self.assertEqual([], self.check(document))

    def test_referenced_column_must_exist(self):
        document = schema(
            "sqlite",
            [
                table("t", [column("a")], schema_name="main",
                      foreignKeys=[foreign_key(["a"], "u", ["missing"], referencedSchema="main")]),
                table("u", [column("id")], schema_name="main"),
            ],
        )
        self.assertEqual(["$.tables[0].foreignKeys[0].referencedColumns"], self.paths(document))

    def test_check_constraints_must_be_a_list_or_null(self):
        document = schema("sqlite", [table("t", [column("a")], schema_name="main",
                                           checkConstraints={"ck": 1})])
        self.assertEqual(["$.tables[0].checkConstraints"], self.paths(document))


class AssertValidTestCase(unittest.TestCase):
    def test_returns_the_document(self):
        document = schema("postgres", [table("t", [column("a")])])
        self.assertIs(document, introspect.assert_valid(document))

    def test_raises_with_the_offending_paths(self):
        document = schema("mysql", [table("t", [column("a")])])
        with self.assertRaises(introspect.InvalidSchemaError) as caught:
            introspect.assert_valid(document)
        self.assertIn("$.dialect", str(caught.exception))

    def test_warnings_do_not_raise(self):
        document = schema(
            "sqlite",
            [table("t", [column("a")], schema_name="main",
                   foreignKeys=[foreign_key(["a"], "missing", ["id"])])],
        )
        self.assertIs(document, introspect.assert_valid(document))

    def test_error_hierarchy(self):
        for error in (
            introspect.UnsupportedConnectionError,
            introspect.CatalogReadError,
            introspect.InvalidSchemaError,
            introspect.RenderError,
        ):
            self.assertTrue(issubclass(error, introspect.IntrospectionError))


class RealSchemaTestCase(unittest.TestCase):
    """The validator accepts what the readers actually produce."""

    def test_sqlite_pull_validates_clean(self):
        import os
        import sqlite3
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = sqlite3.connect(os.path.join(tmp.name, "validate.db"))
        self.addCleanup(conn.close)
        conn.executescript(fx.SQLITE_DDL)
        conn.commit()
        pulled = introspect.pull(conn)
        self.assertEqual([], introspect.validate(pulled))
        self.assertEqual([], introspect.validate(introspect.pull(conn, dialect="sqlite")))

    def test_postgres_pull_validates_clean(self):
        from .test_postgres import Replay

        pulled = introspect.pull(dialect="postgres", fetch=Replay())
        self.assertEqual([], introspect.validate(pulled))

    def test_empty_schema_is_valid(self):
        self.assertEqual([], introspect.validate({"dialect": "sqlite", "tables": []}))


if __name__ == "__main__":
    unittest.main()
