"""Statement lexing: the splitter decides what "one statement" means everywhere."""

from __future__ import annotations

import unittest

from d1kit import (
    check_d1_compatibility,
    is_transaction_control,
    leading_keyword,
    normalize_line_endings,
    object_names,
    split_statements,
)
from d1kit.sqlsplit import is_blocked_on_d1, render_statements


class SplitStatementsTest(unittest.TestCase):
    def test_plain_statements(self) -> None:
        sql = "CREATE TABLE a (x INTEGER);\nCREATE TABLE b (y TEXT);"
        self.assertEqual(
            split_statements(sql),
            ["CREATE TABLE a (x INTEGER)", "CREATE TABLE b (y TEXT)"],
        )

    def test_trigger_body_keeps_its_semicolons(self) -> None:
        sql = (
            "CREATE TRIGGER t AFTER INSERT ON a BEGIN\n"
            "  INSERT INTO b (y) VALUES (NEW.x);\n"
            "  UPDATE b SET y = y;\n"
            "END;\n"
            "CREATE INDEX i ON a (x);"
        )
        parts = split_statements(sql)
        self.assertEqual(len(parts), 2, parts)
        self.assertTrue(parts[0].startswith("CREATE TRIGGER"))
        self.assertIn("UPDATE b SET y = y;", parts[0])
        self.assertTrue(parts[1].startswith("CREATE INDEX"))

    def test_case_expression_is_not_a_block(self) -> None:
        sql = (
            "SELECT CASE WHEN x = 1 THEN 'a;b' ELSE 'c' END FROM t;\n"
            "SELECT 2;"
        )
        parts = split_statements(sql)
        self.assertEqual(len(parts), 2, parts)

    def test_quoted_and_comment_text_is_preserved(self) -> None:
        sql = (
            "-- a comment; with a semicolon\n"
            "/* block; comment */\n"
            "INSERT INTO a VALUES ('it''s; here', \"col;name\", `back;tick`, [brack;et]);"
        )
        parts = split_statements(sql)
        self.assertEqual(len(parts), 1, parts)
        self.assertIn("'it''s; here'", parts[0])
        self.assertIn('"col;name"', parts[0])
        self.assertIn("[brack;et]", parts[0])

    def test_trailing_comments_and_blank_lines_drop(self) -> None:
        self.assertEqual(split_statements("SELECT 1;\n\n-- done\n"), ["SELECT 1"])

    def test_statement_without_trailing_semicolon(self) -> None:
        self.assertEqual(split_statements("SELECT 1"), ["SELECT 1"])

    def test_round_trip_keeps_every_byte(self) -> None:
        sql = "CREATE TABLE a (x INTEGER);\nINSERT INTO a VALUES (1);\n"
        rendered = render_statements(split_statements(sql))
        self.assertEqual(normalize_line_endings(rendered).strip(), sql.strip())


class InspectionTest(unittest.TestCase):
    def test_leading_keyword_skips_comments(self) -> None:
        self.assertEqual(leading_keyword("-- note\n  /* x */   SELECT 1"), "select")
        self.assertEqual(leading_keyword("BEGIN;"), "begin")

    def test_transaction_control_detection(self) -> None:
        for sql in ("BEGIN;", "COMMIT", "ROLLBACK;", "SAVEPOINT s1", "RELEASE s1", "END;"):
            self.assertTrue(is_transaction_control(sql), sql)
        self.assertTrue(is_transaction_control("BEGIN TRANSACTION;"))
        self.assertFalse(is_transaction_control("SELECT begin FROM t"))
        self.assertFalse(
            is_transaction_control("CREATE TRIGGER t BEGIN INSERT INTO a VALUES (1); END;")
        )

    def test_blocked_statements(self) -> None:
        for sql in ("ATTACH 'x' AS y;", "VACUUM;", "DETACH y;", "REINDEX a;"):
            self.assertTrue(is_blocked_on_d1(sql), sql)

    def test_object_names(self) -> None:
        statements = split_statements(
            "CREATE TABLE IF NOT EXISTS \"orders\" (id INTEGER);\n"
            "CREATE INDEX idx_orders ON orders (id);\n"
            "CREATE TRIGGER trg AFTER INSERT ON orders BEGIN SELECT 1; END;\n"
            "INSERT INTO orders VALUES (1);\n"
            "ALTER TABLE users RENAME TO members;"
        )
        self.assertEqual(
            object_names(statements),
            [("table", "orders"), ("index", "idx_orders"), ("trigger", "trg"),
             ("table", "users")],
        )

    def test_crlf_is_normalised(self) -> None:
        self.assertEqual(
            normalize_line_endings("SELECT 1 \r\nFROM t;\r\n"), "SELECT 1\nFROM t;\n"
        )


class PolicyTest(unittest.TestCase):
    def test_transaction_control_is_an_error(self) -> None:
        violations = check_d1_compatibility(["BEGIN;", "SELECT 1"])
        self.assertEqual([v.code for v in violations], ["transaction_control"])
        self.assertEqual(violations[0].severity, "error")

    def test_unsupported_statements(self) -> None:
        codes = [
            v.code
            for v in check_d1_compatibility(["ATTACH 'a' AS b;", "VACUUM;", "REINDEX;"])
        ]
        self.assertEqual(codes, ["unsupported_attach", "unsupported_vacuum", "unsupported_reindex"])

    def test_pragma_allowlist(self) -> None:
        violations = check_d1_compatibility(
            ["PRAGMA foreign_keys = ON;", "PRAGMA journal_mode = WAL;"]
        )
        self.assertEqual([v.code for v in violations], ["pragma_unsupported"])
        self.assertEqual(violations[0].severity, "warning")

    def test_statement_size_cap(self) -> None:
        violations = check_d1_compatibility(["SELECT 'x'"], max_statement_bytes=5)
        self.assertEqual([v.code for v in violations], ["statement_too_large"])

    def test_clean_script_has_no_violations(self) -> None:
        statements = split_statements(
            "CREATE TABLE a (x INTEGER);\n"
            "CREATE INDEX i ON a (x);\n"
            "INSERT INTO a VALUES (1);\n"
            "PRAGMA optimize;"
        )
        self.assertEqual(check_d1_compatibility(statements), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
