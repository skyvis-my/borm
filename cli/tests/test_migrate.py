"""`bloodflow migrate` - applying files through the migrate scope, with gates."""

from __future__ import annotations

import sqlite3

import unittest
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class MigrateTestCase(ProjectTestCase):
    def two_steps(self):
        """0000_core (users + orders) then 0001_phone (one added column)."""
        self.generate("core")
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("phone", "text"))
        self.set_schema(schema)
        self.generate("phone")
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], self.migration_files())

    def tables_in(self, db_path=None):
        return self.table_names(db_path)

    def applied_names(self, db_path=None):
        return self.history_names(db_path)


class MigrateTests(MigrateTestCase):
    def test_empty_directory_is_a_no_op(self):
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual(0, payload["files"])
        self.assertEqual("no migration files found", payload["message"])
        self.assertFalse(self.db_path.exists())

    def test_error_document_keeps_the_run_report(self):
        self.two_steps()
        self.modules["migrate"].apply = lambda conn, directory: {"error": "deadlock detected"}
        result = self.run_cli("migrate")
        self.assertEqual(1, result.code)
        payload = result.payload
        self.assertFalse(payload["ok"])
        self.assertEqual("migrate", payload["command"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["pending"])
        self.assertEqual(2, payload["files"])
        self.assertIn("baseline", payload["hint"])

    def test_apply_creates_the_schema_and_the_history_is_consulted(self):
        self.two_steps()
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["pending"])
        self.assertEqual([str(self.path("migrations"))], mocks.impl(self.modules, "migrate").apply_calls)
        self.assertEqual(2, payload["result"]["count"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["result"]["names"])
        self.assertEqual([], payload["remaining"])
        self.assertTrue(payload["ok"])
        self.assertIn("users", self.tables_in())
        self.assertIn("phone", [name for name, _type in self.columns("users")])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], self.applied_names())
        self.assertEqual(2, len(mocks.impl(self.modules, "migrate").status_calls))

    def test_second_run_applies_nothing(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual([], payload["pending"])
        self.assertEqual(0, payload["result"]["count"])
        self.assertEqual(2, len(self.applied_names()))

    def test_dry_run_does_not_touch_the_database(self):
        self.two_steps()
        payload = self.assert_ok(self.run_cli("migrate", "--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["pending"])
        self.assertFalse(self.db_path.exists())
        self.assertEqual([], mocks.impl(self.modules, "migrate").apply_calls)
        self.assertIn("does not exist yet", payload["notes"][0])
        self.assertEqual({"target", "driver", "dialect", "exists", "readOnly", "server"}, set(payload["connection"]))
        self.assertIsNone(payload["connection"]["server"])

    def test_dry_run_on_an_existing_database_uses_the_history(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("migrate", "--dry-run"))
        self.assertEqual([], payload["pending"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["applied"])
        self.assertTrue(payload["connection"]["readOnly"])
        self.assertFalse(payload["connection"].get("exists", True) is False)

    def test_db_url_override(self):
        self.two_steps()
        other = self.path("elsewhere.db")
        payload = self.assert_ok(self.run_cli("migrate", "--db-url", str(other)))
        self.assertEqual(2, payload["result"]["count"])
        self.assertIn("users", self.tables_in(other))
        self.assertEqual([], self.tables_in())

    def test_directory_override(self):
        self.generate("core", "--directory", "other")
        payload = self.assert_ok(self.run_cli("migrate", "--directory", "other"))
        self.assertEqual(["0000_core.sql"], payload["pending"])
        self.assertEqual(["0000_core.sql"], payload["result"]["names"])
        self.assertEqual([], payload["remaining"])
        self.assertIn("orders", self.tables_in())

    def test_memory_database(self):
        self.two_steps()
        payload = self.assert_ok(self.run_cli("migrate", "--db-url", ":memory:"))
        self.assertEqual(2, payload["result"]["count"])
        self.assertFalse(self.db_path.exists())

    def test_missing_migrate_module(self):
        self.two_steps()
        modules = dict(self.modules)
        modules.pop("migrate")
        result = self.run_cli("migrate", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("migrate is not available", result.payload["error"])
        self.assertIn("scope 14", result.payload["hint"])

    def test_apply_failure_is_reported(self):
        self.two_steps()
        self.modules["migrate"].apply = lambda conn, directory: {"error": "no such table: main.users"}
        result = self.run_cli("migrate")
        self.assertEqual(1, result.code)
        self.assertIn("migrate.apply() failed: no such table: main.users", result.payload["error"])
        self.assertIn("baseline", result.payload["hint"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], result.payload["pending"])

    def test_apply_exception_is_wrapped(self):
        self.two_steps()
        self.modules["migrate"].apply = lambda conn, directory: (_ for _ in ()).throw(RuntimeError("disk on fire"))
        result = self.run_cli("migrate")
        self.assertEqual(1, result.code)
        self.assertIn("disk on fire", result.payload["error"])

    def test_still_pending_after_apply_is_an_error(self):
        self.two_steps()
        # A migrate scope that executes but forgets to record history leaves work behind.
        self.modules["migrate"] = mocks.module("migrate", **self._silent_migrate())
        result = self.run_cli("migrate")
        self.assertEqual(1, result.code)
        self.assertIn("still pending after apply", result.payload["error"])
        self.assertFalse(result.payload["ok"])

    def _silent_migrate(self):
        silent = mocks.FakeMigrate(record=False)
        return {"apply": silent.apply, "status": silent.status, "baseline": silent.baseline, "impl": silent}

    def d1_project(self):
        self.dialect = "d1"
        self.write("bloodflow.json", {"dialect": "d1", "schema": ["schema"], "out": "migrations",
                                      "db": str(self.db_path), "studio": {"host": "127.0.0.1", "port": 0}})
        self.write("schema/0001_core.json", core_schema("d1"))
        self.generate("core")

    def test_d1_only_ever_applies_to_a_local_sqlite_stand_in(self):
        self.d1_project()
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual("sqlite", payload["connection"]["dialect"])
        self.assertTrue(any("never connects to live D1" in note for note in payload["notes"]), payload["notes"])
        self.assertIn("users", self.tables_in())

    def test_d1_with_a_url_that_is_not_a_local_file_is_refused(self):
        self.d1_project()
        result = self.run_cli("migrate", "--db-url", "postgresql://nowhere.invalid:1/db")
        self.assertEqual(1, result.code)
        self.assertIn("D1 has no local CLI connection", result.payload["error"])
        self.assertIn("scopes 10", result.payload["hint"])

    def test_url_that_disagrees_with_the_project_dialect_is_refused(self):
        self.two_steps()
        result = self.run_cli("migrate", "--db-url", "postgresql://nowhere.invalid:1/db")
        self.assertEqual(1, result.code)
        self.assertIn("project dialect", result.payload["error"])


class MigrateRiskTests(MigrateTestCase):
    def destructive_project(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))
        self.generate("drop_orders")
        self.assertIn('drop table "orders"', self.read("migrations/0001_drop_orders.sql"))

    def test_destructive_pending_sql_is_blocked(self):
        self.destructive_project()
        result = self.run_cli("migrate")
        self.assertEqual(5, result.code)
        self.assertIn("destructive statements", result.payload["error"])
        self.assertIn("--allow-destructive", result.payload["hint"])
        self.assertEqual([], mocks.impl(self.modules, "migrate").apply_calls)
        # Connecting creates the SQLite file, but no migration statement is executed.
        self.assertNotIn("users", self.tables_in())
        self.assertNotIn("orders", self.tables_in())

    def test_risk_scan_details_name_the_file_and_statement(self):
        self.destructive_project()
        result = self.run_cli("migrate")
        hits = result.payload["risks"]["destructive"]
        self.assertEqual(1, result.payload["risks"]["count"])
        self.assertEqual("0001_drop_orders.sql", hits[0]["file"])
        self.assertEqual("drop-table", hits[0]["kind"])
        self.assertIn("drop table", hits[0]["statement"])

    def test_allow_destructive_applies(self):
        self.destructive_project()
        payload = self.assert_ok(self.run_cli("migrate", "--allow-destructive"))
        self.assertEqual(2, payload["result"]["count"])
        self.assertNotIn("orders", self.tables_in())

    def test_config_opt_in_is_enough(self):
        self.destructive_project()
        config = self.read_json("bloodflow.json")
        config["allowDestructive"] = True
        self.write("bloodflow.json", config)
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual(2, payload["result"]["count"])

    def test_skip_risk_check_applies(self):
        self.destructive_project()
        self.assertEqual(0, self.run_cli("migrate", "--skip-risk-check").code)

    def test_applied_files_are_not_rescanned(self):
        self.destructive_project()
        self.assert_ok(self.run_cli("migrate", "--allow-destructive"))
        # Nothing pending now, so the destructive file no longer blocks the run.
        self.assertEqual(0, self.run_cli("migrate").code)

    def test_dry_run_reports_risks_without_applying(self):
        self.destructive_project()
        payload = self.assert_ok(self.run_cli("migrate", "--dry-run"))
        self.assertEqual(1, payload["risks"]["count"])
        self.assertEqual([], mocks.impl(self.modules, "migrate").apply_calls)


class MigrateTextTests(MigrateTestCase):
    def test_text_output(self):
        self.two_steps()
        result = self.run_text("migrate")
        self.assertEqual(0, result.code, result.error())
        text = result.stdout
        self.assertIn("migrate %s" % self.path("migrations"), text)
        self.assertIn("files: 2, applied: 0, pending: 2", text)
        self.assertIn("  pending 0000_core.sql", text)
        self.assertIn("applied: 2", text)

    def test_blocked_text_output_names_the_offending_file(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [mocks.users_table()]))
        self.generate("drop")
        result = self.run_text("migrate")
        self.assertEqual(5, result.code)
        self.assertIn("contain destructive statements", result.error())
        self.assertIn("0001_drop.sql: drop-table", result.error())
        self.assertEqual("", result.stdout)


class HistoryShapeTests(MigrateTestCase):
    def test_partial_history_is_still_reported(self):
        self.two_steps()
        self.exec_history_only("0000_core.sql")
        payload = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual(["0000_core.sql"], payload["applied"])
        self.assertEqual(["0001_phone.sql"], payload["pending"])
        self.assertEqual(1, payload["result"]["count"])

    def test_orphans_are_listed(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        self.path("migrations", "0001_phone.sql").unlink()
        payload = self.assert_ok(self.run_cli("status"))
        self.assertEqual(["0001_phone.sql"], payload["orphans"])

    def exec_history_only(self, name):
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("create table if not exists bloodflow_migrations (name text primary key, checksum text,"
                         " applied_at text default current_timestamp)")
            row = next(item for item in __import__("cli.sqltext", fromlist=["x"]).read_sql_files(self.path("migrations"))
                       if item["name"] == name)
            conn.execute("insert into bloodflow_migrations (name, checksum) values (?, ?)", (name, row["checksum"]))
            for statement in row["statements"]:
                conn.execute(statement)
            conn.commit()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
