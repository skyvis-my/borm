"""Canonical schema model: dialects, normalization, validation, comparison."""

from __future__ import annotations

import json
import unittest

from cli import schema
from cli.errors import SchemaError
from cli.tests import mocks


class DialectTests(unittest.TestCase):
    def test_aliases_map_to_the_three_supported_dialects(self):
        self.assertEqual("sqlite", schema.normalize_dialect("SQLite"))
        self.assertEqual("sqlite", schema.normalize_dialect("libsql"))
        self.assertEqual("postgresql", schema.normalize_dialect("postgres"))
        self.assertEqual("postgresql", schema.normalize_dialect("PG"))
        self.assertEqual("d1", schema.normalize_dialect("cloudflare-d1"))

    def test_unknown_dialect_raises_with_a_hint(self):
        with self.assertRaises(SchemaError) as caught:
            schema.normalize_dialect("mysql", "bloodflow.json")
        self.assertIn("unsupported dialect", str(caught.exception))
        self.assertEqual(3, caught.exception.exit_code)
        self.assertIn("sqlite", caught.exception.hint)

    def test_d1_is_recognised(self):
        self.assertTrue(schema.is_d1("d1"))
        self.assertFalse(schema.is_d1("sqlite"))

    def test_empty_schema(self):
        self.assertEqual({"dialect": "sqlite", "tables": []}, schema.empty("sqlite3"))


class NormalizeTests(unittest.TestCase):
    def test_canonical_document_is_preserved(self):
        raw = mocks.core_schema(tables=[
            mocks.make_table("users", columns=[mocks.column("id", "text", nullable=False)], primary_key=["id"]),
        ])
        result = schema.normalize(raw, "test")
        self.assertEqual([{
            "name": "id", "type": "text", "nullable": False, "default": None,
        }], result["tables"][0]["columns"])
        self.assertEqual({"name": "", "columns": ["id"]}, result["tables"][0]["primaryKey"])

    def test_drizzle_flavours_are_widened(self):
        raw = {
            "dialect": "sqlite",
            "tables": [{
                "name": "posts",
                "columns": [
                    {"name": "id", "type": "integer", "notNull": True, "primaryKey": True},
                    {"name": "title", "dataType": "text", "nullable": "false", "default": ""},
                    {"name": "authorId", "type": "integer", "notNull": True},
                ],
                "indexes": {"posts_title_unique": ["title"], "posts_author_idx": {"columns": ["authorId"]}},
                "foreignKeys": [{
                    "columns": "authorId",
                    "references": {"table": "users", "columns": ["id"]},
                    "onDelete": "cascade",
                }],
            }],
        }
        result = schema.normalize(raw, "drizzle")
        table = result["tables"][0]
        self.assertEqual(False, table["columns"][0]["nullable"])
        self.assertEqual(False, table["columns"][1]["nullable"])
        self.assertEqual(["id"], table["primaryKey"]["columns"])
        self.assertEqual({"name": "posts_title_unique", "columns": ["title"], "unique": False}, table["indexes"][0])
        self.assertEqual({"name": "posts_author_idx", "columns": ["authorId"], "unique": False}, table["indexes"][1])
        self.assertEqual("users", table["foreignKeys"][0]["table"])
        self.assertEqual(["authorId"], table["foreignKeys"][0]["columns"])
        self.assertEqual("CASCADE", table["foreignKeys"][0]["onDelete"])
        self.assertEqual("fk_posts_authorId", table["foreignKeys"][0]["name"])

    def test_nullable_string_flavours(self):
        def nullable_of(value):
            raw = {"dialect": "sqlite", "tables": [{"name": "t", "columns": [
                {"name": "c", "type": "text", "nullable": value}]}]}
            return schema.normalize(raw, "t")["tables"][0]["columns"][0]["nullable"]

        self.assertTrue(nullable_of("true"))
        self.assertFalse(nullable_of("false"))
        self.assertTrue(nullable_of(None))
        self.assertFalse(nullable_of(False))

    def test_inline_primary_key_columns_come_first_in_order(self):
        raw = {"dialect": "sqlite", "tables": [{"name": "t", "columns": [
            {"name": "b", "type": "text", "primaryKey": True},
            {"name": "a", "type": "text", "primaryKey": True},
        ]}]}
        table = schema.normalize(raw, "t")["tables"][0]
        self.assertEqual(["b", "a"], table["primaryKey"]["columns"])
        self.assertEqual([False, False], [column["nullable"] for column in table["columns"]])

    def test_extra_column_attributes_survive(self):
        raw = {"dialect": "sqlite", "tables": [{"name": "t", "columns": [
            {"name": "id", "type": "integer", "autoIncrement": True, "comment": "pk"}]}]}
        column = schema.normalize(raw, "t")["tables"][0]["columns"][0]
        self.assertEqual(True, column["autoIncrement"])
        self.assertEqual("pk", column["comment"])

    def test_hard_errors(self):
        cases = [
            ({"dialect": "sqlite"}, 'missing required key "tables"'),
            ({"dialect": "sqlite", "tables": {"a": 1}}, '"tables" must be a list'),
            ({"dialect": "sqlite", "tables": [{"columns": []}]}, "table name"),
            ({"dialect": "sqlite", "tables": [{"name": "t", "columns": [{"name": "c"}]}]}, "column type"),
            ({"dialect": "sqlite", "tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}],
                                               "indexes": [{"name": "i"}]}]}, "index needs"),
            ({"dialect": "sqlite", "tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}],
                                               "foreignKeys": [{"columns": ["c"]}]}]}, "referenced table"),
            ({"dialect": "nope", "tables": []}, "unsupported dialect"),
        ]
        for raw, fragment in cases:
            with self.subTest(raw=str(raw)):
                with self.assertRaises(SchemaError) as caught:
                    schema.normalize(raw, "case")
                self.assertIn(fragment, str(caught.exception).lower())

    def test_validate_catches_dangling_key_references(self):
        raw = {"dialect": "sqlite", "tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}],
                                               "primaryKey": ["nope"],
                                               "foreignKeys": [{"name": "fk", "columns": ["ghost"],
                                                               "table": "u", "foreignColumns": ["id"]}]}]}
        with self.assertRaises(SchemaError) as caught:
            schema.validate(raw, "case")
        self.assertIn("unknown column", str(caught.exception))

    def test_iter_issues_separates_warnings_from_errors(self):
        raw = {"tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}], "extraKey": 1},
                          {"name": "t", "columns": [{"name": "c", "type": "text"}]}]}
        issues = schema.iter_issues(raw, "f.json")
        severities = {issue.severity for issue in issues}
        self.assertIn("warning", severities)
        self.assertIn("error", severities)
        messages = " ".join(issue.message for issue in issues)
        self.assertIn("dialect is missing", messages)
        self.assertIn("duplicate table name", messages)
        self.assertIn("unsupported table key", messages)

    def test_validate_strict_rejects_warnings(self):
        raw = {"tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}]}]}
        self.assertEqual(1, len(schema.validate(raw, "x", strict=False)["tables"]))
        with self.assertRaises(SchemaError):
            schema.validate(raw, "x", strict=True)

    def test_unwrap_snapshot_strips_the_envelope(self):
        envelope = {"version": "7", "dialect": "postgresql", "id": "abc", "prevId": "def",
                    "data": {"tables": [{"name": "t", "columns": [{"name": "c", "type": "text"}]}]}}
        unwrapped = schema.unwrap_snapshot(envelope, "snap")
        self.assertEqual("postgresql", unwrapped["dialect"])
        self.assertEqual(1, len(unwrapped["tables"]))
        self.assertEqual("7", unwrapped["_version"])
        self.assertEqual("abc", unwrapped["_id"])
        plain = {"dialect": "sqlite", "tables": []}
        self.assertIs(plain, schema.unwrap_snapshot(plain, "snap"))


class FileTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory(prefix="bloodflow-schema-")
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name, document):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = document if isinstance(document, str) else json.dumps(document)
        path.write_text(text, encoding="utf-8")
        return path

    def test_load_file_missing_and_invalid(self):
        with self.assertRaises(SchemaError):
            schema.load_file(self.root / "nope.json")
        self.write("bad.json", "{not json")
        with self.assertRaises(SchemaError) as caught:
            schema.load_file(self.root / "bad.json")
        self.assertIn("invalid JSON", str(caught.exception))

    def test_load_file_unwraps_snapshot(self):
        self.write("snap.json", {"version": "7", "dialect": "sqlite",
                                 "data": {"tables": [{"name": "t", "columns": []}]}})
        loaded = schema.load_file(self.root / "snap.json")
        self.assertEqual([{"name": "t", "columns": []}], loaded["tables"])

    def test_expand_paths_directory_and_dedupe(self):
        self.write("schema/b.json", mocks.core_schema(tables=[]))
        self.write("schema/a.json", mocks.core_schema(tables=[]))
        single = self.write("solo.json", mocks.core_schema(tables=[]))
        files = schema.expand_paths(self.root, ["schema", "schema", str(single)])
        self.assertEqual(["a.json", "b.json", "solo.json"], [p.name for p in files])

    def test_expand_paths_missing(self):
        with self.assertRaises(SchemaError):
            schema.expand_paths(self.root, ["nowhere"])
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(SchemaError):
            schema.expand_paths(self.root, ["empty"])

    def test_merge_parts_rejects_duplicate_tables_and_dialect_mix(self):
        one = mocks.core_schema(tables=[mocks.make_table("users", columns=[mocks.column("id")])])
        with self.assertRaises(SchemaError) as caught:
            schema.merge_parts([("a.json", one), ("b.json", one)])
        self.assertIn("already declared", str(caught.exception))
        other = mocks.core_schema("postgresql", tables=[mocks.make_table("posts", columns=[mocks.column("id")])])
        with self.assertRaises(SchemaError):
            schema.merge_parts([("a.json", one), ("b.json", other)], dialect="sqlite")

    def test_merge_parts_keeps_declaration_order_and_dialect(self):
        a = mocks.core_schema(tables=[mocks.make_table("users", columns=[mocks.column("id")])])
        b = mocks.core_schema(tables=[mocks.make_table("posts", columns=[mocks.column("id")])])
        merged = schema.merge_parts([("a.json", a), ("b.json", b)])
        self.assertEqual(["users", "posts"], [t["name"] for t in merged["tables"]])
        self.assertEqual("sqlite", merged["dialect"])

    def test_load_paths_end_to_end(self):
        self.write("schema/01.json", mocks.core_schema(tables=[mocks.make_table("users",
                                                                                columns=[mocks.column("id")])]))
        self.write("schema/02.json", mocks.core_schema(tables=[mocks.make_table("posts",
                                                                                columns=[mocks.column("id")])]))
        merged = schema.load_paths(self.root, ["schema"], dialect="sqlite")
        self.assertEqual({"posts", "users"}, {t["name"] for t in merged["tables"]})


class CompareTests(unittest.TestCase):
    def test_fingerprint_ignores_declaration_order(self):
        def build(tables):
            return mocks.core_schema(tables=tables)

        def table(name, columns, pk="id"):
            return mocks.make_table(name, columns=[mocks.column(c, "text", nullable=False) for c in columns],
                                    primary_key=[pk])

        one = build([table("b", ["id", "x"]), table("a", ["id"])])
        two = build([table("a", ["id"]), table("b", ["x", "id"])])
        self.assertEqual(schema.fingerprint(one), schema.fingerprint(two))
        three = build([table("a", ["id"]), table("b", ["id", "x", "y"])])
        self.assertNotEqual(schema.fingerprint(one), schema.fingerprint(three))
        four = build([table("b", ["id", "x"], pk="x"), table("a", ["id"])])
        self.assertNotEqual(schema.fingerprint(one), schema.fingerprint(four))

    def test_compare_reports_names_and_changes(self):
        before = mocks.core_schema(tables=[
            mocks.make_table("users", columns=[mocks.column("id", "text", nullable=False),
                                               mocks.column("name", "text")], primary_key=["id"],
                             indexes=[{"name": "i1", "columns": ["name"]}]),
            mocks.make_table("gone", columns=[mocks.column("id")]),
        ])
        after = mocks.core_schema(tables=[
            mocks.make_table("users", columns=[mocks.column("id", "text", nullable=False),
                                               mocks.column("name", "integer")], primary_key=["id"],
                             indexes=[{"name": "i2", "columns": ["name"]}],
                             foreign_keys=[{"name": "fk1", "columns": ["id"], "table": "other",
                                            "foreignColumns": ["id"]}]),
            mocks.make_table("fresh", columns=[mocks.column("id")]),
        ])
        summary = schema.compare(before, after)
        self.assertEqual(["fresh"], summary["tables"]["added"])
        self.assertEqual(["gone"], summary["tables"]["removed"])
        entry = summary["tables"]["changed"][0]
        self.assertEqual("users", entry["table"])
        self.assertEqual(["name"], [c["name"] for c in entry["columns"]["changed"]])
        self.assertEqual(["i1"], entry["indexes"]["removed"])
        self.assertEqual(["i2"], entry["indexes"]["added"])
        self.assertEqual(["fk1"], entry["foreignKeys"]["added"])
        self.assertTrue(schema.has_changes(summary))
        lines = schema.describe_compare(summary)
        self.assertIn("+ table fresh", lines)
        self.assertIn("- table gone", lines)
        self.assertTrue(any(line.startswith("users:") and "~name" in line for line in lines))

    def test_identical_documents_have_no_changes(self):
        document = mocks.core_schema()
        self.assertFalse(schema.has_changes(schema.compare(document, document)))
        self.assertEqual([], schema.describe_compare(schema.compare(document, document)))

    def test_summarize_counts(self):
        summary = schema.summarize(mocks.core_schema())
        self.assertEqual(2, summary["tables"])
        self.assertEqual(6, summary["columns"])
        self.assertEqual(2, summary["indexes"])
        self.assertEqual(1, summary["foreignKeys"])
        self.assertEqual(2, summary["primaryKeys"])
        self.assertEqual(64, len(summary["fingerprint"]))

    def test_summarize_accepts_raw_documents(self):
        raw = {"dialect": "sqlite", "tables": [
            {"name": "users", "columns": [{"name": "id", "type": "text"}], "primaryKey": ["id"]},
            {"name": "posts", "columns": [{"name": "id", "type": "text"}], "primaryKey": {"name": "pk", "columns": ["id"]}},
            {"name": "logs", "columns": [{"name": "id", "type": "text"}]},
        ]}
        counts = schema.summarize(raw)
        self.assertEqual([3, 3, 0, 0, 2],
                         [counts[key] for key in ("tables", "columns", "indexes", "foreignKeys", "primaryKeys")])
        self.assertEqual(schema.fingerprint(raw), counts["fingerprint"])

    def test_maps(self):
        document = mocks.core_schema()
        self.assertEqual({"orders", "users"}, set(schema.table_map(document)))
        self.assertEqual({"id", "userId", "total"}, set(schema.column_map(document, "orders")))
        self.assertEqual({}, schema.column_map(document, "missing"))


if __name__ == "__main__":
    unittest.main()
