"""`bloodflow status` and `bloodflow baseline` - history reporting and repair."""

from __future__ import annotations

import unittest
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class StatusTests(ProjectTestCase):
    def two_steps(self):
        self.generate("core")
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("phone", "text"))
        self.set_schema(schema)
        self.generate("phone")

    def test_a_missing_database_reports_everything_pending(self):
        self.two_steps()
        payload = self.assert_ok(self.run_cli("status"))
        self.assertEqual({"files": 2, "applied": 0, "pending": 2, "orphans": 0}, payload["counts"])
        self.assertFalse(payload["connection"]["exists"])
        self.assertTrue(payload["connection"]["readOnly"])
        self.assertEqual(["pending", "pending"], [row["state"] for row in payload["migrations"]])
        self.assertIn("does not exist yet", payload["notes"][0])

    def test_applied_state_after_a_migration(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("status"))
        self.assertEqual({"files": 2, "applied": 2, "pending": 0, "orphans": 0}, payload["counts"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], [row["name"] for row in payload["migrations"]])
        self.assertEqual(["appliedAt", "checksum", "localChecksum", "name", "state", "statements"],
                         sorted(payload["migrations"][0]))
        self.assertTrue(payload["migrations"][0]["checksum"])
        self.assertEqual(payload["migrations"][0]["checksum"], payload["migrations"][0]["localChecksum"])
        self.assertIsNone(payload["migrations"][0]["appliedAt"])

    def test_exit_code_flag_maps_pending_work(self):
        self.two_steps()
        self.assertEqual(4, self.run_cli("status", "--exit-code").code)
        self.assert_ok(self.run_cli("migrate"))
        self.assertEqual(0, self.run_cli("status", "--exit-code").code)

    def test_history_without_files_and_files_without_history(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        self.path("migrations/0001_phone.sql").unlink()
        payload = self.assert_ok(self.run_cli("status"))
        self.assertEqual(["0001_phone.sql"], payload["orphans"])
        self.assertEqual(1, payload["counts"]["files"])
        self.assertEqual(1, payload["counts"]["orphans"])
        self.assertIn("orphaned history entries: 0001_phone.sql", self.run_text("status").stdout)

    def test_journal_summary_and_integrity_are_reported(self):
        self.two_steps()
        payload = self.assert_ok(self.run_cli("status"))
        journal = payload["journal"]
        self.assertEqual({"directory", "files", "journalEntries", "journalTags", "latestTag", "snapshots",
                          "checksums", "journalExists"}, set(journal))
        self.assertEqual(["0000_core", "0001_phone"], journal["journalTags"])
        self.assertEqual("0001_phone", journal["latestTag"])
        self.assertEqual(2, journal["snapshots"])
        self.assertEqual({"errors": 0, "warnings": 0}, payload["integrity"])
        self.assertEqual([], payload["issues"])

    def test_edited_applied_file_shows_a_checksum_mismatch(self):
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))
        self.write("migrations/0000_core.sql", self.read("migrations/0000_core.sql") + "\n-- edited\n")
        payload = self.assert_ok(self.run_cli("status"))
        row = payload["migrations"][0]
        self.assertNotEqual(row["checksum"], row["localChecksum"])
        self.assertTrue(payload["integrity"]["errors"] >= 1)
        self.assertIn("checksum", " ".join(issue["message"] for issue in payload["issues"]))

    def test_directory_override(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("status", "--directory", "elsewhere"))
        self.assertEqual(str(self.path("elsewhere")), payload["directory"])
        self.assertEqual(0, payload["counts"]["files"])
        self.assertFalse(payload["journal"]["journalExists"])

    def test_db_url_override(self):
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))
        payload = self.assert_ok(self.run_cli("status", "--db-url", str(self.path("other.db"))))
        self.assertEqual(str(self.path("other.db")), payload["connection"]["target"])
        self.assertEqual(1, payload["counts"]["pending"])

    def test_missing_migrate_module_is_an_error(self):
        self.generate("core")
        self.assert_ok(self.run_cli("migrate"))  # the read-only shortcut needs no sibling at all
        modules = dict(self.modules)
        modules.pop("migrate")
        result = self.run_cli("status", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("migrate is not available", result.payload["error"])
        self.assertIn("scope 14", result.payload["hint"])

    def test_siblings_report_is_included(self):
        modules = dict(self.modules)
        modules.pop("diff")
        payload = self.assert_ok(self.run_cli("status", modules=modules))
        self.assertFalse(payload["siblings"]["diff"]["available"])
        self.assertTrue(payload["siblings"]["migrate"]["available"])

    def test_text_output(self):
        self.two_steps()
        self.assert_ok(self.run_cli("migrate"))
        result = self.run_text("status")
        text = result.stdout
        self.assertIn("status %s" % self.db_path, text)
        self.assertIn("2 file(s): 2 applied, 0 pending, 0 recorded but missing on disk", text)
        self.assertIn("  migration      state", text)
        self.assertIn("  0000_core.sql  applied", text)
        self.assertNotIn("integrity:", text)
        self.assertNotIn("unavailable sibling modules", text)

    def test_quiet_summary_skips_the_table(self):
        self.two_steps()
        result = self.run_text("status", "--quiet-summary")
        self.assertIn("2 file(s): 0 applied, 2 pending", result.stdout)
        self.assertNotIn("local        recorded", result.stdout)


class BaselineTests(ProjectTestCase):
    def two_steps(self):
        self.generate("core")
        schema = core_schema("sqlite")
        schema["tables"][0]["columns"].append(mocks.column("phone", "text"))
        self.set_schema(schema)
        self.generate("phone")

    def seed_existing_database(self):
        self.seed_db('create table "legacy" ("id" text primary key)')

    def test_nothing_to_baseline(self):
        result = self.run_cli("baseline", "--yes")
        self.assertEqual(1, result.code)
        self.assertIn("no migration files to baseline", result.payload["error"])
        self.assertIn("generate", result.payload["hint"])

    def test_needs_confirmation(self):
        self.two_steps()
        self.seed_existing_database()
        result = self.run_cli("baseline")
        self.assertEqual(5, result.code)
        self.assertIn("baseline will write history for 2 migration(s)", result.payload["error"])
        self.assertIn("--yes", result.payload["hint"])
        self.assertEqual([], self.history_names())
        self.assertIn("legacy", self.table_names())

    def test_dry_run_writes_nothing(self):
        self.two_steps()
        self.seed_existing_database()
        payload = self.assert_ok(self.run_cli("baseline", "--dry-run"))
        self.assertTrue(payload["dryRun"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], payload["selected"])
        self.assertEqual([], payload["alreadyApplied"])
        self.assertEqual(1, payload["existingTables"])
        self.assertIsNone(payload["result"])
        self.assertEqual([], self.history_names())

    def test_dry_run_without_introspect_has_no_table_count(self):
        self.two_steps()
        self.seed_existing_database()
        modules = dict(self.modules)
        modules.pop("introspect")
        payload = self.assert_ok(self.run_cli("baseline", "--dry-run", modules=modules))
        self.assertIsNone(payload["existingTables"])

    def test_baseline_records_history_without_executing_sql(self):
        self.two_steps()
        self.seed_existing_database()
        payload = self.assert_ok(self.run_cli("baseline", "--yes"))
        impl = mocks.impl(self.modules, "migrate")
        self.assertEqual([{"directory": str(self.path("migrations")), "to": "0001_phone.sql"}], impl.baseline_calls)
        self.assertEqual([], impl.apply_calls)
        self.assertEqual(2, payload["result"]["count"])
        self.assertEqual([], payload["remainingPending"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], self.history_names())
        self.assertNotIn("users", self.table_names())
        self.assertEqual("0001", payload["journalLatest"])

    def test_a_baselined_database_needs_no_migrations(self):
        self.two_steps()
        self.seed_existing_database()
        self.assert_ok(self.run_cli("baseline", "--yes"))
        payload = self.assert_ok(self.run_cli("status"))
        self.assertEqual(2, payload["counts"]["applied"])
        self.assertEqual(0, payload["counts"]["pending"])
        migrate = self.assert_ok(self.run_cli("migrate"))
        self.assertEqual([], migrate["pending"])
        self.assertEqual(0, migrate["result"]["count"])
        self.assertNotIn("users", self.table_names())

    def test_to_selects_a_prefix_of_the_history(self):
        self.two_steps()
        self.seed_existing_database()
        for target in ("0000_core", "0000_core.sql", "0000"):
            self.path("dev.db").unlink()
            self.seed_existing_database()
            with self.subTest(to=target):
                payload = self.assert_ok(self.run_cli("baseline", "--yes", "--to", target))
                self.assertEqual(["0000_core.sql"], payload["selected"])
                self.assertEqual(["0001_phone.sql"], payload["remainingPending"])
                self.assertEqual(["0000_core.sql"], self.history_names())

    def test_unknown_to_tag(self):
        self.two_steps()
        self.seed_existing_database()
        result = self.run_cli("baseline", "--yes", "--to", "9999_nope")
        self.assertEqual(1, result.code)
        self.assertIn("no migration matches", result.payload["error"])
        self.assertIn("0000_core.sql", result.payload["hint"])

    def test_existing_history_needs_force(self):
        self.two_steps()
        self.seed_existing_database()
        self.assert_ok(self.run_cli("baseline", "--yes", "--to", "0000"))
        result = self.run_cli("baseline", "--yes")
        self.assertEqual(5, result.code)
        self.assertIn("database already records 1 migration", result.payload["error"])
        self.assertIn("--force", result.payload["hint"])
        self.assertEqual(["0000_core.sql"], self.history_names())
        payload = self.assert_ok(self.run_cli("baseline", "--yes", "--force"))
        self.assertEqual(["0000_core.sql"], payload["alreadyApplied"])
        self.assertEqual(["0001_phone.sql"], payload["result"]["names"])
        self.assertEqual([], payload["remainingPending"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], self.history_names())

    def test_baseline_without_to_support_is_noted(self):
        self.two_steps()
        self.seed_existing_database()
        impl = mocks.impl(self.modules, "migrate")
        self.modules["migrate"].baseline = lambda conn, directory: impl.baseline(conn, directory)
        result = self.run_cli("baseline", "--yes", "--to", "0000")
        self.assertEqual(0, result.code, result.error())
        self.assertIn("does not accept --to", result.payload["notes"][0])
        self.assertEqual(["0000_core.sql"], result.payload["selected"])
        self.assertEqual(["0000_core.sql", "0001_phone.sql"], self.history_names())

    def test_text_output(self):
        self.two_steps()
        self.seed_existing_database()
        text = self.run_text("baseline", "--dry-run").stdout
        self.assertIn("baseline %s" % self.db_path, text)
        self.assertIn("would mark 2 migration(s) as applied without executing them:", text)
        self.assertIn("    0000_core.sql", text)
        self.assertIn("tables in database now: 1", text)
        self.assertIn("dry run: nothing written", text)
        self.assertIn("history rows are owned by the migrate scope", text)

    def test_missing_migrate_module(self):
        self.two_steps()
        self.seed_existing_database()
        modules = dict(self.modules)
        modules.pop("migrate")
        result = self.run_cli("baseline", "--yes", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("migrate is not available", result.payload["error"])


if __name__ == "__main__":
    unittest.main()
