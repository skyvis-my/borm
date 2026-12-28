"""Connections (stdlib sqlite3, optional psycopg3) and sibling resolution."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import db
from cli import text as text_module
from cli.errors import CliError
from cli.siblings import Siblings, accepts_keyword, call
from cli.tests import mocks


class UrlTests(unittest.TestCase):
    def test_dialect_from_url(self):
        self.assertEqual("postgresql", db.dialect_from_url("postgresql://u@h/db"))
        self.assertEqual("postgresql", db.dialect_from_url("postgres://h/db"))
        self.assertEqual("postgresql", db.dialect_from_url("postgresql+psycopg://h/db"))
        self.assertEqual("sqlite", db.dialect_from_url("file:./dev.db"))
        self.assertEqual("sqlite", db.dialect_from_url("sqlite:///dev.db"))
        self.assertEqual("sqlite", db.dialect_from_url("dev.db"))
        self.assertEqual("", db.dialect_from_url(""))

    def test_dialect_from_url_rejects_other_engines(self):
        with self.assertRaises(CliError):
            db.dialect_from_url("mysql://h/db")

    def test_parse_url_sqlite_variants(self):
        for value in ("dev.db", "./dev.db", "file:dev.db", "sqlite:///dev.db", "sqlite://dev.db"):
            parsed = db.parse_url(value)
            self.assertEqual("sqlite", parsed["driver"], value)
            self.assertIn("dev.db", parsed["path"], value)

    def test_parse_url_memory(self):
        self.assertEqual(":memory:", db.parse_url(":memory:")["path"])
        self.assertTrue(db.parse_url("file::memory:?cache=shared")["memory"])

    def test_parse_url_postgres_normalizes_and_redacts(self):
        parsed = db.parse_url("postgresql+psycopg://user:secret@db.internal:5432/app")
        self.assertEqual("psycopg", parsed["driver"])
        self.assertTrue(parsed["url"].startswith("postgresql://"))
        self.assertNotIn("secret", parsed["display"])
        self.assertIn("db.internal", parsed["display"])

    def test_parse_url_rejects_unknown_schemes_and_blanks(self):
        with self.assertRaises(CliError):
            db.parse_url("mongodb://h/x")
        with self.assertRaises(CliError):
            db.parse_url("")

    def test_redaction_never_leaks_into_describe(self):
        with mock.patch.object(db, "_open_psycopg", side_effect=db.DatabaseError("cannot connect (no host)")):
            with self.assertRaises(db.DatabaseError) as caught:
                db.open_database(dialect="postgresql", url="postgresql://u:p@h:5432/db")
        self.assertNotIn("u:p", str(caught.exception))


class SqliteTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="bloodflow-db-")
        self.root = Path(holder.name)
        self.addCleanup(holder.cleanup)

    def test_open_file_and_execute(self):
        target = self.root / "nested" / "dev.db"
        database = db.open_database(dialect="sqlite", url=str(target), root=str(self.root))
        self.addCleanup(database.close)
        self.assertEqual("sqlite", database.dialect)
        database.execute("create table t (id text not null)").close()
        database.execute("insert into t values ('a')").close()
        rows = database.query("select id from t")
        self.assertEqual(["id"], rows["columns"])
        self.assertEqual([["a"]], rows["rows"])
        self.assertEqual(1, rows["rowCount"])
        self.assertTrue(database.is_sqlite)
        self.assertIn("sqlite 3", database.server_version())
        describe = database.describe()
        self.assertEqual(str(target), describe["target"])
        self.assertFalse(describe["readOnly"])
        self.assertTrue(target.exists())

    def test_relative_urls_resolve_against_root(self):
        database = db.open_database(dialect="sqlite", url="rel.db", root=str(self.root))
        self.addCleanup(database.close)
        database.execute("create table x (a text)").close()
        self.assertTrue((self.root / "rel.db").exists())

    def test_memory_database(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        database.execute("create table t (a text)").close()
        self.assertEqual(1, len(database.query("select name from sqlite_master where type='table'")["rows"]))

    def test_read_only_connection_cannot_write(self):
        target = self.root / "ro.db"
        seed = sqlite3.connect(str(target))
        seed.execute("create table t (a text)")
        seed.execute("insert into t values ('row')")
        seed.commit()
        seed.close()
        database = db.open_database(dialect="sqlite", url=str(target), read_only=True)
        self.addCleanup(database.close)
        self.assertTrue(database.read_only)
        self.assertEqual([["row"]], database.query("select a from t")["rows"])
        with self.assertRaises(sqlite3.OperationalError):
            database.execute("insert into t values ('x')")

    def test_read_only_missing_file_is_a_friendly_error(self):
        with self.assertRaises(db.DatabaseError) as caught:
            db.open_database(dialect="sqlite", url=str(self.root / "ghost.db"), read_only=True)
        self.assertIn("database file not found", str(caught.exception))
        self.assertIn("migrate", str(caught.exception.hint))

    def test_dialect_mismatch_is_refused(self):
        with self.assertRaises(db.DatabaseError) as caught:
            db.open_database(dialect="postgresql", url=str(self.root / "x.db"))
        self.assertIn("project dialect", str(caught.exception))

    def test_d1_is_refused_without_local_override(self):
        with self.assertRaises(db.DatabaseError) as caught:
            db.open_database(dialect="d1", url=str(self.root / "local.db"))
        self.assertIn("D1 has no local CLI connection", str(caught.exception))
        self.assertIn("scopes 10", caught.exception.hint)
        database = db.open_database(dialect="d1", url=str(self.root / "local.db"), allow_d1=True)
        self.addCleanup(database.close)
        self.assertEqual("sqlite", database.dialect)

    def test_execute_statements_success(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        result = database.execute_statements(["create table t (a text)", "insert into t values (1)"])
        self.assertEqual(2, result["executed"])
        self.assertIsNone(result["failed"])
        self.assertTrue(result["transactional"])
        self.assertFalse(result["rolledBack"])
        self.assertEqual([["1"]], database.query("select a from t")["rows"])

    def test_execute_statements_rolls_back_the_transaction(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        result = database.execute_statements(["create table t (a text)", "insert into t values (1)",
                                              "select * from nope"])
        self.assertIsNotNone(result["failed"])
        self.assertEqual(2, result["failed"]["index"])
        self.assertIn("no such table", result["failed"]["error"])
        self.assertEqual(0, result["executed"])
        self.assertTrue(result["rolledBack"])
        self.assertEqual([], database.query("select name from sqlite_master where type='table'")["rows"])

    def test_failed_index_points_at_the_broken_statement(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        result = database.execute_statements(["select 1", "select bogus()", "select 3"])
        self.assertEqual(1, result["failed"]["index"])
        self.assertEqual("select bogus()", result["failed"]["sql"])
        self.assertEqual(0, result["executed"])

    def test_execute_statements_without_transaction(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        result = database.execute_statements(["create table t (a text)"], use_transaction=False)
        self.assertEqual(1, result["executed"])
        self.assertFalse(result["transactional"])
        self.assertEqual(1, len(database.query("select name from sqlite_master")["rows"]))

    def test_empty_statement_list(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        self.assertEqual({"executed": 0, "failed": None, "transactional": False, "elapsedMs": 0.0},
                         database.execute_statements([]))

    def test_transaction_helpers(self):
        database = db.open_database(dialect="sqlite", url=":memory:")
        self.addCleanup(database.close)
        self.assertFalse(database.in_transaction)
        database.begin()
        self.assertTrue(database.in_transaction)
        database.execute("create table t (a text)").close()
        database.rollback()
        self.assertFalse(database.in_transaction)
        self.assertEqual([], database.query("select name from sqlite_master where type='table'")["rows"])

    def test_close_is_idempotent_and_usable_as_context_manager(self):
        with db.temp_sqlite() as database:
            database.execute("select 1").close()
        database.close()
        self.assertTrue(database.closed)

    def test_psycopg_missing_or_rejected(self):
        parsed = db.parse_url("postgresql://h/db")
        with mock.patch.dict("sys.modules", {"psycopg": None}):
            with self.assertRaises(db.DatabaseError) as caught:
                db._open_psycopg(parsed)
            self.assertIn("psycopg", str(caught.exception).lower())
        fake = mock.Mock(__version__="2.9.9", __name__="psycopg")
        with mock.patch.dict("sys.modules", {"psycopg": fake}):
            with self.assertRaises(db.DatabaseError) as caught:
                db._open_psycopg(parsed)
        self.assertIn("psycopg2 is not supported", str(caught.exception))

    def test_connection_failure_is_wrapped(self):
        fake = mock.Mock(__version__="3.1.0", connect=mock.Mock(side_effect=RuntimeError("could not connect")))
        with mock.patch.dict("sys.modules", {"psycopg": fake}):
            with self.assertRaises(db.DatabaseError) as caught:
                db._open_psycopg(db.parse_url("postgresql://h/db"))
        self.assertIn("cannot connect to PostgreSQL", str(caught.exception))


class SiblingTests(unittest.TestCase):
    def test_injected_modules_win(self):
        modules = mocks.default_modules()
        siblings = Siblings(modules=modules)
        self.assertIs(modules["diff"], siblings.diff)
        self.assertEqual("injected", siblings.resolve("diff").origin)
        self.assertTrue(siblings.has("migrate"))

    def test_sys_modules_resolution(self):
        modules = mocks.default_modules()
        with mock.patch.dict("sys.modules", modules):
            siblings = Siblings()
            self.assertEqual("sys.modules", siblings.resolve("snapshots").origin)

    @mock.patch.dict("sys.modules", {"snapshots": None, "diff": None})
    def test_unavailable_module_message(self):
        siblings = Siblings()
        with self.assertRaises(CliError) as caught:
            siblings.snapshots
        self.assertEqual(1, caught.exception.exit_code)
        self.assertIn("snapshots is not available", str(caught.exception))
        self.assertIn("scope 12", caught.exception.hint)
        self.assertFalse(siblings.has("diff"))

    def test_partial_module_is_reported(self):
        stub = mocks.module("diff", plan=lambda *a, **k: [])
        siblings = Siblings(modules={"migrate": stub})
        with self.assertRaises(CliError) as caught:
            siblings.migrate
        self.assertIn("does not expose apply, status, baseline", str(caught.exception))

    def test_probe_report(self):
        modules = mocks.default_modules()
        modules["introspect"] = mocks.module("introspect", fetch=lambda conn: None)
        siblings = Siblings(modules=modules)
        report = siblings.report()
        self.assertEqual({"snapshots", "introspect", "diff", "migrate"}, set(report))
        self.assertTrue(report["diff"]["available"])
        self.assertEqual(["plan"], report["diff"]["interface"])
        self.assertEqual("scope 13 (diff)", report["diff"]["scope"])
        self.assertFalse(report["introspect"]["available"])
        self.assertIn("does not expose pull", report["introspect"]["error"])

    def test_resolution_cache(self):
        siblings = Siblings(modules=mocks.default_modules())
        self.assertIs(siblings.resolve("diff"), siblings.resolve("diff"))

    def test_accepts_keyword(self):
        def plan(before, after, renames=None):
            return []

        def strict(before, after):
            return []

        def star(*args, **kwargs):
            return []

        self.assertTrue(accepts_keyword(plan, "renames"))
        self.assertFalse(accepts_keyword(strict, "renames"))
        self.assertTrue(accepts_keyword(star, "anything"))

    def test_call_drops_unsupported_keywords_only_when_set(self):
        def strict(before, after):
            return [before, after]

        for value in (None, {"sources": []}):
            result, dropped = call(strict, 1, 2, renames=value)
            self.assertEqual([1, 2], result, value)
            self.assertEqual(["renames"], dropped, value)

        def flexible(before, after, renames=None, transaction=None):
            return renames, transaction

        result, dropped = call(flexible, {}, {}, renames={"a": 1}, transaction=False)
        self.assertEqual([], dropped)
        self.assertEqual(({"a": 1}, False), result)


class TextTests(unittest.TestCase):
    def test_table_alignment(self):
        lines = text_module.table([["a", "applied"], ["bb", None]], ["migration", "state"])
        self.assertEqual(4, len(lines))
        self.assertEqual(["migration", "state"], lines[0].split())
        self.assertTrue(lines[1].startswith("---"))
        self.assertEqual(["a", "applied"], lines[2].split())
        self.assertEqual(["bb", "-"], lines[3].split())
        self.assertEqual(10, lines[2].index("applied"))
        self.assertEqual(10, lines[3].index("-"))

    def test_table_flattens_multiline_cells(self):
        lines = text_module.table([["a\n  b", "1"], ["c", "2"]], ["k", "v"])
        self.assertEqual(4, len(lines))
        self.assertEqual(["a", "b", "1"], lines[2].split())
        # The flattened "a b" cell widens column 1, so both rows align on the same offset.
        self.assertEqual(4, lines[2].index("1"))
        self.assertEqual(4, lines[3].index("2"))

    def test_table_extra_cells_are_dropped(self):
        self.assertEqual(["x"], text_module.table([["x", "y"]], ["k"])[2].split())

    def test_human_bytes_and_plural(self):
        self.assertEqual("0B", text_module.human_bytes(0))
        self.assertEqual("512B", text_module.human_bytes(512))
        self.assertEqual("1.0KB", text_module.human_bytes(1024))
        self.assertEqual("1.5MB", text_module.human_bytes(1536 * 1024))
        self.assertEqual("1.0GB", text_module.human_bytes(1024 ** 3))
        self.assertEqual("1 migration", text_module.plural(1, "migration"))
        self.assertEqual("2 migrations", text_module.plural(2, "migration"))
        self.assertEqual("2 indices", text_module.plural(2, "index", "indices"))

    def test_bullets_and_short_sha_and_ms(self):
        self.assertEqual(["  - one", "  - two"], text_module.bullets(["one", "two"]))
        self.assertEqual(["-> - one"], text_module.bullets(["one"], indent="-> "))
        self.assertEqual("abcdef123456", text_module.short_sha("abcdef1234567890"))
        self.assertEqual("", text_module.short_sha(""))
        self.assertEqual("abc", text_module.short_sha("abcdef", 3))
        self.assertEqual("12.300ms", text_module.format_ms(12.3))
        self.assertEqual("0.000ms", text_module.format_ms(None))


if __name__ == "__main__":
    unittest.main()
