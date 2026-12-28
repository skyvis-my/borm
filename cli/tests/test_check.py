"""`bloodflow check` - the offline validator."""

from __future__ import annotations

import unittest
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


class CheckTests(ProjectTestCase):
    def test_a_clean_project_passes(self):
        self.generate("core")
        payload = self.assert_ok(self.run_cli("check"))
        self.assertEqual("check", payload["command"])
        self.assertTrue(payload["ok"])
        self.assertEqual({"errors": 0, "warnings": 0}, payload["counts"])
        self.assertEqual([], payload["findings"])
        self.assertEqual(str(self.config_path), payload["config"])
        self.assertEqual(str(self.root), payload["root"])
        self.assertEqual("sqlite", payload["dialect"])
        self.assertEqual({"dialect": "sqlite", "tables": 2, "columns": 6, "indexes": 2, "foreignKeys": 1,
                          "primaryKeys": 2}, {key: payload["schema"][key] for key in
                                              ("dialect", "tables", "columns", "indexes", "foreignKeys",
                                               "primaryKeys")})
        self.assertEqual(64, len(payload["schema"]["fingerprint"]))
        self.assertEqual({"files": 1, "journalEntries": 1, "snapshots": 1}, {key: payload["migrations"][key]
                                                                           for key in ("files", "journalEntries",
                                                                                       "snapshots")})
        self.assertFalse(payload["pendingChanges"]["changed"])
        self.assertEqual(str(self.path("migrations", "meta", "0000_snapshot.json")),
                         payload["pendingChanges"]["snapshot"])

    def test_a_project_without_migrations_is_still_valid(self):
        payload = self.assert_ok(self.run_cli("check"))
        self.assertEqual({"errors": 0, "warnings": 0}, payload["counts"])
        self.assertTrue(payload["pendingChanges"]["changed"])
        self.assertIn("no snapshot yet", payload["pendingChanges"]["detail"])
        self.assertIsNone(payload["pendingChanges"]["snapshot"])

    def test_empty_schema_directory_is_reported(self):
        self.path("schema", "0001_core.json").unlink()
        result = self.run_cli("check")
        self.assertEqual(3, result.code)
        self.assertIn("no JSON schema files found",
                      " ".join(item["message"] for item in result.payload["findings"]))
        self.assertIsNone(result.payload["pendingChanges"])

    def test_broken_schema_file_is_an_error(self):
        self.write("schema/0002_broken.json", "{ nope")
        result = self.run_cli("check")
        self.assertEqual(3, result.code)
        self.assertFalse(result.payload["ok"])
        self.assertIsNone(result.payload["schema"])
        findings = result.payload["findings"]
        self.assertEqual(2, result.payload["counts"]["errors"])
        self.assertTrue(findings[0]["message"].startswith("invalid JSON"), findings[0]["message"])
        self.assertEqual(str(self.path("schema", "0002_broken.json")), findings[0]["path"])
        self.assertIn("schema merge failed", findings[1]["message"])

    def test_schema_shape_problems_are_found(self):
        self.write("schema/0002_bad.json", core_schema("sqlite", [{"name": "logs"}]))
        payload = self.assert_ok(self.run_cli("check"))
        self.assertEqual({"errors": 0, "warnings": 1}, payload["counts"])
        self.assertEqual("warning", payload["findings"][0]["severity"])
        self.assertIn("table has no columns", payload["findings"][0]["message"])
        self.assertEqual(3, payload["schema"]["tables"])
        self.assertEqual(3, self.run_cli("check", "--strict").code)

    def test_part_dialect_conflicts_with_the_config(self):
        schema = core_schema("postgresql")
        self.write("schema/0002_other.json", schema)
        result = self.run_cli("check")
        self.assertEqual(3, result.code)
        self.assertIn("dialect 'postgresql' != config dialect 'sqlite'",
                      " ".join(item["message"] for item in result.payload["findings"]))

    def test_missing_config_is_a_finding_not_a_crash(self):
        result = self.run_cli("check", "--config", str(self.path("nowhere.json")))
        self.assertEqual(3, result.code)
        payload = result.payload
        self.assertEqual(1, payload["counts"]["errors"])
        self.assertIn("config file not found", payload["findings"][0]["message"])

    def test_edited_migration_breaks_integrity(self):
        self.generate("core")
        self.write("migrations/0000_core.sql", self.read("migrations/0000_core.sql").replace("users", "clients"))
        result = self.run_cli("check")
        self.assertEqual(3, result.code)
        self.assertIn("content changed after generation",
                      " ".join(item["message"] for item in result.payload["findings"]))

    def test_missing_snapshot_is_reported(self):
        self.generate("core")
        self.path("migrations", "meta", "0000_snapshot.json").unlink()
        payload = self.assert_ok(self.run_cli("check"))
        self.assertEqual({"errors": 0, "warnings": 1}, payload["counts"])
        self.assertIn("no snapshot recorded", payload["findings"][0]["message"])
        self.assertEqual(1, payload["migrations"]["files"])
        self.assertEqual(0, payload["migrations"]["snapshots"])
        self.assertEqual(3, self.run_cli("check", "--strict").code)

    def test_unavailable_siblings_are_warnings(self):
        modules = dict(self.modules)
        modules.pop("diff")
        modules.pop("introspect")
        payload = self.assert_ok(self.run_cli("check", modules=modules))
        self.assertEqual(0, payload["counts"]["errors"])
        self.assertEqual(2, payload["counts"]["warnings"])
        names = sorted(item["path"] for item in payload["findings"])
        self.assertEqual(["diff", "introspect"], names)
        self.assertIn("unavailable", payload["findings"][0]["message"])

    def test_strict_turns_warnings_into_failure(self):
        modules = dict(self.modules)
        modules.pop("diff")
        self.assertEqual(0, self.run_cli("check").code)
        result = self.run_cli("check", "--strict", modules=modules)
        self.assertEqual(3, result.code)
        self.assertTrue(result.payload["strict"])
        self.assertFalse(result.payload["ok"])

    def test_pending_gate(self):
        self.generate("core")
        self.set_schema(core_schema("sqlite", [mocks.make_table("logs", columns=[mocks.column("id")],
                                                               primary_key=["id"])]))
        payload = self.assert_ok(self.run_cli("check"))
        self.assertTrue(payload["pendingChanges"]["changed"])
        self.assertTrue(payload["pendingChanges"]["steps"] >= 1)
        self.assertEqual(0, self.run_cli("check").code)
        result = self.run_cli("check", "--pending")
        self.assertEqual(3, result.code)
        self.assertFalse(result.payload["ok"])
        self.assertNotIn("hint", result.payload)

    def test_pending_gate_needs_no_diff_module(self):
        self.generate("core")
        modules = dict(self.modules)
        modules.pop("diff")
        payload = self.assert_ok(self.run_cli("check", modules=modules))
        self.assertFalse(payload["pendingChanges"]["changed"])
        self.assertIn("fingerprints", payload["pendingChanges"]["detail"])

    def test_schema_override(self):
        self.write("alt/only.json", core_schema("sqlite", [mocks.make_table("logs", columns=[mocks.column("id")],
                                                                          primary_key=["id"])]))
        payload = self.assert_ok(self.run_cli("check", "--schema", "alt/only.json"))
        self.assertEqual({"dialect": "sqlite", "tables": 1, "columns": 1, "indexes": 0, "foreignKeys": 0,
                          "primaryKeys": 1}, {key: payload["schema"][key] for key in
                                              ("dialect", "tables", "columns", "indexes", "foreignKeys",
                                               "primaryKeys")})

    def test_no_database_is_touched(self):
        self.generate("core")
        self.assert_ok(self.run_cli("check"))
        self.assertFalse(self.db_path.exists())
        self.assertEqual([], mocks.impl(self.modules, "migrate").status_calls)

    def test_text_output(self):
        self.generate("core")
        text = self.run_text("check").stdout
        self.assertIn("check %s" % self.config_path, text)
        self.assertIn("  schema: 2 table(s), 6 column(s), 2 index(es), 1 fk(s) [sqlite]", text)
        self.assertIn("  migrations: 1 file(s), 1 journal entries, 1 snapshot(s)", text)
        self.assertIn("  siblings: all available", text)
        self.assertIn("  schema vs latest snapshot: in sync", text)
        self.assertIn("  findings: 0 error(s), 0 warning(s)", text)
        self.assertIn("  ok", text)

    def test_text_output_lists_findings(self):
        self.write("schema/0002_broken.json", "{ nope")
        result = self.run_text("check")
        self.assertEqual(3, result.code)
        self.assertIn("[error]", result.stdout)
        self.assertIn("invalid JSON", result.stdout)
        self.assertIn("FAILED", result.stdout)
        self.assertIn("siblings: all available", result.stdout)
        self.assertEqual(2, result.stdout.count("[error]"))


if __name__ == "__main__":
    unittest.main()
