"""`bloodflow explain` - plan, migration-file and query explanations."""

from __future__ import annotations

import io
import sqlite3
from unittest import mock

import unittest
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class ExplainPlanTests(ProjectTestCase):
    def test_a_fresh_project_explains_the_whole_schema(self):
        payload = self.assert_ok(self.run_cli("explain"))
        self.assertEqual("plan", payload["mode"])
        self.assertEqual("empty schema", payload["from"])
        self.assertEqual("schema", payload["to"])
        self.assertTrue(payload["changed"])
        self.assertEqual(4, payload["summary"]["steps"])
        self.assertEqual(0, payload["summary"]["destructive"])
        first = payload["steps"][0]
        self.assertEqual({"index", "sql", "reason", "destructive", "kind", "table", "risks"}, set(first))
        self.assertIn("create-table", [step["kind"] for step in payload["steps"]])
        self.assertTrue(all(step["reason"] for step in payload["steps"]))

    def test_an_in_sync_project_has_nothing_to_explain(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("explain"))
        self.assertFalse(payload["changed"])
        self.assertEqual([], payload["steps"])
        self.assertIn("no pending changes", self.run_text("explain").stdout)

    def test_destructive_steps_are_flagged(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))
        payload = self.assert_ok(self.run_cli("explain"))
        self.assertEqual(1, payload["summary"]["destructive"])  # diff.plan() marks only the drop table
        self.assertTrue(payload["steps"][0]["destructive"])
        self.assertIn("drop table", payload["steps"][0]["sql"])
        text = self.run_text("explain").stdout
        self.assertIn("[DESTRUCTIVE]", text)
        self.assertIn("apply with `bloodflow migrate`", text)
        self.assertIn("destructive steps need --allow-destructive", text)

    def test_explicit_sources(self):
        self.write("a.json", core_schema("sqlite", [mocks.users_table()]))
        self.write("b.json", core_schema("sqlite", [mocks.orders_table()]))
        payload = self.assert_ok(self.run_cli("explain", "--from", "a.json", "--to", "b.json"))
        self.assertEqual("a.json", payload["from"])
        self.assertEqual("b.json", payload["to"])
        self.assertIn("drop-table", [step["kind"] for step in payload["steps"]])


class ExplainMigrationTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.generate("core")
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("phone", "text"))
        self.set_schema(schema)
        self.generate("phone")

    def test_a_migration_file_is_explained_from_disk(self):
        payload = self.assert_ok(self.run_cli("explain", "--migration", "0000_core"))
        self.assertEqual("migration", payload["mode"])
        self.assertEqual(str(self.path("migrations", "0000_core.sql")), payload["file"])
        self.assertEqual(64, len(payload["checksum"]))
        self.assertTrue(payload["bytes"] > 0)
        self.assertEqual(4, payload["summary"]["steps"])
        self.assertEqual([False, False, False, False], [step["destructive"] for step in payload["steps"]])
        self.assertEqual(0, payload["journal"]["idx"])
        self.assertTrue(payload["journal"]["breakpoints"])
        self.assertIsNone(payload["applied"])

    def test_name_stem_and_tag_all_match(self):
        for wanted in ("0000_core", "0000_core.sql"):
            with self.subTest(migration=wanted):
                self.assertEqual(str(self.path("migrations", "0000_core.sql")),
                                 self.assert_ok(self.run_cli("explain", "--migration", wanted))["file"])
        self.assertEqual(str(self.path("migrations", "0001_phone.sql")),
                         self.assert_ok(self.run_cli("explain", "--migration", "1"))["file"])

    def test_unknown_migration_lists_what_exists(self):
        result = self.run_cli("explain", "--migration", "9999_nope")
        self.assertEqual(1, result.code)
        self.assertIn("no migration '9999_nope'", result.payload["error"])
        self.assertIn("0000_core.sql, 0001_phone.sql", result.payload["hint"])

    def test_history_state_is_included_when_the_database_exists(self):
        self.assert_ok(self.run_cli("migrate", "--db-url", str(self.path("elsewhere.db"))))
        for tag in ("0000_core", "0001_phone"):
            payload = self.assert_ok(self.run_cli("explain", "--migration", tag,
                                                "--db-url", str(self.path("elsewhere.db"))))
            self.assertEqual("applied", payload["applied"])
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("nickname", "text"))
        self.set_schema(schema)
        self.generate("nickname")
        payload = self.assert_ok(self.run_cli("explain", "--migration", "0002_nickname",
                                             "--db-url", str(self.path("elsewhere.db"))))
        self.assertEqual("pending", payload["applied"])

    def test_a_single_statement_file_needs_no_breakpoints(self):
        payload = self.assert_ok(self.run_cli("explain", "--migration", "0001_phone"))
        self.assertEqual([{'sql': 'alter table "users" add column "phone" text'}],
                         [{"sql": step["sql"]} for step in payload["steps"]])

    def test_destructive_migration(self):
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))
        self.generate("drop_orders")
        payload = self.assert_ok(self.run_cli("explain", "--migration", "0002_drop_orders"))
        self.assertEqual(2, payload["summary"]["destructive"])  # drop index, then drop table
        self.assertEqual("", payload["steps"][0]["reason"])  # reasons live in diff.plan(), not in the .sql file
        self.assertTrue(any(risk["severity"] == "destructive" for risk in payload["steps"][0]["risks"]))
        text = self.run_text("explain", "--migration", "0002_drop_orders").stdout
        self.assertIn("checksum ", text)
        self.assertIn("[DESTRUCTIVE]", text)
        self.assertIn("journal idx 2,", text)

    def test_text_output(self):
        text = self.run_text("explain", "--migration", "0000_core").stdout
        self.assertIn("explain %s" % self.path("migrations", "0000_core.sql"), text)
        self.assertIn("4 statement(s)", text)
        self.assertIn("create table \"users\"", text)
        self.assertNotIn("database history", text)


class ExplainQueryTests(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))
        self.exec_sql('insert into users (id, email, name) values (\'u1\', \'a@b.c\', \'Ada\')',
                      'insert into users (id, email, name) values (\'u2\', \'d@e.f\', \'Grace\')')

    def test_a_query_plan_comes_from_the_server(self):
        payload = self.assert_ok(self.run_cli("explain", "--sql", "select id from users"))
        self.assertEqual("query", payload["mode"])
        self.assertTrue(payload["ok"])
        entry = payload["results"][0]
        self.assertEqual("select id from users", entry["sql"])
        self.assertIsNone(entry["error"])
        self.assertIn("SCAN", " ".join(str(cell) for row in entry["plan"]["rows"] for cell in row))
        self.assertTrue(entry["plan"]["elapsedMs"] >= 0)
        self.assertTrue(payload["connection"]["readOnly"])

    def test_notes_point_at_the_usual_suspects(self):
        payload = self.assert_ok(self.run_cli("explain", "--sql", "select * from users order by name"))
        notes = payload["results"][0]["notes"]
        self.assertIn("full table scan: no index used for this plan", notes)
        self.assertIn("temporary B-tree: ORDER BY or GROUP BY is not index supported", notes)
        text = self.run_text("explain", "--sql", "select * from users order by name").stdout
        self.assertIn("note: full table scan", text)

    def test_an_indexed_lookup_does_not_warn(self):
        payload = self.assert_ok(self.run_cli("explain", "--sql", "select id from users where email = 'a@b.c'"))
        self.assertEqual([], payload["results"][0]["notes"])

    def test_a_bad_statement_is_reported_per_statement(self):
        result = self.run_cli("explain", "--sql", "select * from nope")
        self.assertEqual(1, result.code)
        payload = result.payload
        self.assertFalse(payload["ok"])
        self.assertIn("no such table", payload["results"][0]["error"])
        self.assertIsNone(payload["results"][0]["plan"])
        self.assertIn("error: OperationalError: no such table",
                      self.run_text("explain", "--sql", "select * from nope").stdout)

    def test_every_statement_in_a_script_is_explained(self):
        payload = self.assert_ok(self.run_cli("explain", "--sql",
                                             "select id from users; select total from orders where 0"))
        self.assertEqual(2, len(payload["results"]))
        self.assertTrue(all(entry["error"] is None for entry in payload["results"]))

    def test_file_input(self):
        self.write("q.sql", "select id from users;\n")
        payload = self.assert_ok(self.run_cli("explain", "-f", "q.sql"))
        self.assertEqual(1, len(payload["results"]))
        missing = self.run_cli("explain", "-f", "nope.sql")
        self.assertEqual(1, missing.code)
        self.assertIn("nope.sql not found", missing.payload["error"])

    def test_stdin_input(self):
        with mock.patch("sys.stdin", io.StringIO("select id from users\n")):
            payload = self.assert_ok(self.run_cli("explain"))
        self.assertEqual("query", payload["mode"])
        self.assertEqual(1, len(payload["results"]))

    def test_usage_errors(self):
        self.write("q.sql", "select 1")
        result = self.run_cli("explain", "--sql", "select 1", "-f", "q.sql")
        self.assertEqual(2, result.code)
        self.assertIn("cannot be combined", result.payload["error"])
        result = self.run_cli("explain", "--sql", "-- only a comment")
        self.assertEqual(2, result.code)
        self.assertIn("no statement to explain", result.payload["error"])

    def test_a_missing_database_is_an_error(self):
        self.path("dev.db").unlink()
        result = self.run_cli("explain", "--sql", "select 1")
        self.assertEqual(1, result.code)
        self.assertIn("database file not found", result.payload["error"])

    def test_dialect_mismatch_is_refused(self):
        result = self.run_cli("explain", "--sql", "select 1", "--db-url", "postgresql://user@host/db")
        self.assertEqual(1, result.code)
        self.assertIn("project dialect", result.payload["error"])
        conn = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(2, len(conn.execute("select id, email, name from users").fetchall()))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
