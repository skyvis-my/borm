"""File layer: ordering, checksumming, directive parsing and statement splitting."""

from __future__ import annotations

import unittest

import migrate
from migrate import _files, _sqlsplit
from migrate.errors import AmbiguousOrderError, SourceError

from ._sandbox import migration_dir, remove_file, write_file


class SplitStatements(unittest.TestCase):
    def split(self, sql: str) -> list[str]:
        return [s.text for s in _sqlsplit.split_statements(sql)]

    def test_plain_semicolons(self):
        self.assertEqual(self.split("SELECT 1; SELECT 2;"), ["SELECT 1", "SELECT 2"])

    def test_final_statement_without_semicolon(self):
        self.assertEqual(self.split("SELECT 1;\nSELECT 2"), ["SELECT 1", "SELECT 2"])

    def test_semicolon_inside_string(self):
        self.assertEqual(
            self.split("INSERT INTO t VALUES ('a;b'); SELECT 1;"),
            ["INSERT INTO t VALUES ('a;b')", "SELECT 1"],
        )

    def test_semicolon_inside_doubled_quote(self):
        self.assertEqual(self.split("SELECT 'it''s; fine';"), ["SELECT 'it''s; fine'"])

    def test_semicolon_inside_quoted_identifier(self):
        self.assertEqual(self.split('SELECT "a;b" FROM t;'), ['SELECT "a;b" FROM t'])

    def test_semicolon_in_line_and_block_comment(self):
        self.assertEqual(
            self.split("SELECT 1; -- trailing ; here\n/* and ; here */ SELECT 2;"),
            ["SELECT 1", "-- trailing ; here\n/* and ; here */ SELECT 2"],
        )

    def test_dollar_quoted_function_body(self):
        body = "CREATE FUNCTION f() RETURNS int AS $$ BEGIN; RETURN 1; END; $$ LANGUAGE plpgsql"
        self.assertEqual(self.split(body + "; SELECT 1;"), [body, "SELECT 1"])

    def test_nested_block_comment(self):
        self.assertEqual(self.split("SELECT /* a /* b; */ c */ 1;"), ["SELECT /* a /* b; */ c */ 1"])

    def test_comment_only_file_yields_nothing(self):
        self.assertEqual(self.split("-- just a note\n\n/* nope */"), [])

    def test_line_numbers_point_at_code_not_leading_comments(self):
        sql = "-- header\n\nSELECT 1;\n/* multi\nline */ SELECT 2;\nSELECT 'a\nb';\n"
        got = _sqlsplit.split_statements(sql)
        self.assertEqual([s.line for s in got], [3, 5, 6])

    def test_unterminated_string_is_reported(self):
        with self.assertRaises(SourceError) as ctx:
            self.split("SELECT 'oops; SELECT 1")
        self.assertIn("unterminated", str(ctx.exception))

    def test_unterminated_block_comment_is_reported(self):
        with self.assertRaises(SourceError):
            self.split("SELECT 1; /* open")

    def test_backslash_is_literal_in_plain_strings(self):
        self.assertEqual(self.split(r"SELECT 'a\'; SELECT 'b'"), ["SELECT 'a\\'", "SELECT 'b'"])

    def test_postgres_escape_string_hides_semicolon(self):
        self.assertEqual(self.split(r"SELECT E'a\;b'; SELECT 1"), ["SELECT E'a\\;b'", "SELECT 1"])


class NamedPlaceholders(unittest.TestCase):
    def test_rewrites_only_known_names(self):
        sql = "SELECT :cursor, :migration_id, :other, a::int FROM t WHERE x = ':cursor'"
        got = _sqlsplit.rewrite_named_placeholders(sql, {"cursor", "migration_id"})
        self.assertEqual(got, "SELECT %(cursor)s, %(migration_id)s, :other, a::int FROM t WHERE x = ':cursor'")

    def test_no_replacement_leaves_text_identical(self):
        sql = "SELECT 1"
        self.assertIs(_sqlsplit.rewrite_named_placeholders(sql, {"cursor"}), sql)

    def test_cast_operator_is_untouched(self):
        sql = "SELECT x::text FROM t"
        self.assertEqual(_sqlsplit.rewrite_named_placeholders(sql, {"text"}), sql)


class StatementCode(unittest.TestCase):
    def test_leading_comments_are_not_part_of_the_code(self):
        got = _sqlsplit.split_statements(
            "-- bloodflow: concurrent_index\n\n/* note */\nCREATE UNIQUE INDEX CONCURRENTLY "
            "i ON t (x);\n"
        )
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].code, "CREATE UNIQUE INDEX CONCURRENTLY i ON t (x)")

    def test_trailing_comment_stays_with_the_statement(self):
        got = _sqlsplit.split_statements("SELECT 1; -- one\nSELECT 2;\n")
        self.assertEqual([s.text for s in got], ["SELECT 1", "-- one\nSELECT 2"])

    def test_index_names_are_found_past_the_directive(self):
        root = migration_dir(
            {
                "0001_i.sql": "-- bloodflow: concurrent_index\n"
                "CREATE UNIQUE INDEX CONCURRENTLY people_email_key ON people (email);\n"
            }
        )
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        mig = _files.discover(root)[0]
        self.assertTrue(mig.concurrent_index)
        self.assertEqual(mig.statements[0].code.split()[0], "CREATE")


class Discover(unittest.TestCase):
    def test_orders_by_numeric_sequence(self):
        root = migration_dir(
            {
                "0010_late.sql": "SELECT 1;",
                "0002_second.sql": "SELECT 2;",
                "0001_first.sql": "SELECT 3;",
                "z_ignore.md": "not sql",
            }
        )
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        found = _files.discover(root)
        self.assertEqual([m.sequence for m in found], [1, 2, 10])
        self.assertEqual([m.filename for m in found], ["0001_first.sql", "0002_second.sql", "0010_late.sql"])
        self.assertEqual([m.migration_id for m in found], ["0001_first", "0002_second", "0010_late"])

    def test_sequence_is_numeric_not_lexicographic(self):
        root = migration_dir({"2_x.sql": "SELECT 1;", "10_x.sql": "SELECT 2;", "1_x.sql": "SELECT 3;"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        self.assertEqual([m.sequence for m in _files.discover(root)], [1, 2, 10])

    def test_duplicate_sequence_is_rejected(self):
        root = migration_dir({"0001_a.sql": "SELECT 1;", "0001_b.sql": "SELECT 2;"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with self.assertRaises(AmbiguousOrderError) as ctx:
            _files.discover(root)
        self.assertEqual(ctx.exception.sequence, 1)
        self.assertIn("0001_a.sql", ctx.exception.names)

    def test_missing_sequence_is_rejected(self):
        root = migration_dir({"init.sql": "SELECT 1;"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with self.assertRaises(SourceError) as ctx:
            _files.discover(root)
        self.assertIn("sequence number", str(ctx.exception))

    def test_empty_and_missing_directories(self):
        root = migration_dir({})
        self.assertEqual(_files.discover(root), [])
        with self.assertRaises(SourceError):
            _files.discover(__import__("os").path.join(root, "nope"))

    def test_comment_only_file_is_rejected(self):
        root = migration_dir({"0001_note.sql": "-- nothing to run\n"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with self.assertRaises(SourceError) as ctx:
            _files.discover(root)
        self.assertIn("no executable statements", str(ctx.exception))

    def test_hidden_files_are_ignored(self):
        root = migration_dir({"0001_a.sql": "SELECT 1;", ".0002_b.sql": "SELECT 2;"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        self.assertEqual([m.migration_id for m in _files.discover(root)], ["0001_a"])


class Checksum(unittest.TestCase):
    def test_stable_across_line_endings_and_trailing_space(self):
        a = _files.checksum("SELECT 1;\r\n  \r\nSELECT 2;\r\n")
        b = _files.checksum("SELECT 1;\n\nSELECT 2;\n")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 64)

    def test_space_in_multiline_value_is_data(self):
        for quote in ("'", "$body$"):
            with self.subTest(quote=quote):
                a = _files.checksum(f"SELECT {quote}one \ntwo{quote};")
                b = _files.checksum(f"SELECT {quote}one\ntwo{quote};")
                self.assertNotEqual(a, b)

    def test_content_change_is_detected(self):
        self.assertNotEqual(_files.checksum("SELECT 1;"), _files.checksum("SELECT 2;"))

    def test_whitespace_only_change_is_not_a_content_change(self):
        self.assertEqual(
            _files.checksum("SELECT 1;\n"), _files.checksum("SELECT 1;\n\n\n")
        )

    def test_normalize_collapses_carriage_returns(self):
        self.assertEqual(migrate.normalize("a\r\nb  \nc"), "a\nb\nc\n")


class Directives(unittest.TestCase):
    def parse(self, body: str) -> _files.Directives:
        return _files.parse_directives(body, origin="0001_x.sql")

    def test_defaults(self):
        d = self.parse("SELECT 1;")
        self.assertTrue(d.transactional)
        self.assertFalse(d.concurrent_index)
        self.assertFalse(d.resumable)
        self.assertIsNone(d.timeout)
        self.assertEqual(d.initial_cursor, "")

    def test_non_transactional(self):
        self.assertFalse(self.parse("-- bloodflow: transactional=false\nSELECT 1;").transactional)
        self.assertFalse(self.parse("-- bloodflow: non_transactional\nSELECT 1;").transactional)

    def test_concurrent_index_implies_non_transactional(self):
        d = self.parse("-- bloodflow: concurrent_index\nCREATE INDEX CONCURRENTLY i ON t(x);")
        self.assertTrue(d.concurrent_index)
        self.assertFalse(d.transactional)

    def test_concurrent_index_conflict_is_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.parse("-- bloodflow: concurrent_index\n-- bloodflow: transactional=true\nSELECT 1;")
        self.assertIn("conflicts", str(ctx.exception))

    def test_durations(self):
        d = self.parse("-- bloodflow: timeout=250ms\n-- bloodflow: lock_timeout=5s\nSELECT 1;")
        self.assertAlmostEqual(d.timeout, 0.25)
        self.assertAlmostEqual(d.lock_timeout, 5.0)
        self.assertAlmostEqual(self.parse("-- bloodflow: timeout=2m\nSELECT 1;").timeout, 120.0)

    def test_bad_duration(self):
        with self.assertRaises(SourceError):
            self.parse("-- bloodflow: timeout=soon\nSELECT 1;")

    def test_resumable_with_cursor(self):
        d = self.parse("-- bloodflow: resumable\n-- bloodflow: cursor=100\nSELECT 1;")
        self.assertTrue(d.resumable)
        self.assertEqual(d.initial_cursor, "100")

    def test_max_passes(self):
        self.assertEqual(self.parse("-- bloodflow: max_passes=3\nSELECT 1;").max_passes, 3)

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.parse("-- bloodflow: trasactional=false\nSELECT 1;")
        self.assertIn("unknown directive", str(ctx.exception))

    def test_malformed_line_is_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.parse("-- bloodflow: resumable cursor=1\nSELECT 1;")
        self.assertIn("one key per line", str(ctx.exception))

    def test_dashed_keys_are_normalised(self):
        self.assertAlmostEqual(self.parse("-- bloodflow: lock-timeout=7s\nSELECT 1;").lock_timeout, 7.0)

    def test_directives_in_quoted_data_and_block_comments_are_ignored(self):
        for opening, closing in [("'", "'"), ('"', '"'), ("$fn$", "$fn$"), ("/*", "*/")]:
            with self.subTest(opening=opening):
                d = self.parse(f"SELECT {opening}x\n-- bloodflow: non_transactional\n{closing};")
                self.assertTrue(d.transactional)

    def test_directive_between_statements_applies_to_file(self):
        d = self.parse("INSERT INTO t VALUES ('x');\n-- bloodflow: resumable\nSELECT 1;")
        self.assertTrue(d.resumable)


class MigrationShape(unittest.TestCase):
    def test_statements_and_line_offsets(self):
        root = migration_dir({"0001_a.sql": "SELECT 1;\n\nSELECT 2;\n-- tail\n"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        mig = _files.discover(root)[0]
        self.assertEqual([s.text for s in mig.statements], ["SELECT 1", "SELECT 2"])
        self.assertEqual([s.line for s in mig.statements], [1, 3])

    def test_discover_reads_edited_file(self):
        root = migration_dir({"0001_a.sql": "SELECT 1;"})
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        before = _files.discover(root)[0].checksum
        write_file(root, "0001_a.sql", "SELECT 2;")
        after = _files.discover(root)[0].checksum
        self.assertNotEqual(before, after)
        remove_file(root, "0001_a.sql")
        self.assertEqual(_files.discover(root), [])


if __name__ == "__main__":
    unittest.main()
