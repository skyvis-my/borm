"""`bloodflow diff` - two documents in, statements out."""

from __future__ import annotations

import json

import unittest
from cli import schema
from cli.tests import mocks
from cli.tests.helpers import ProjectTestCase, core_schema


def users(dialect="sqlite"):
    return core_schema(dialect, [mocks.users_table()])


def orders(dialect="sqlite"):
    return core_schema(dialect, [mocks.orders_table()])


def add_column(table, name, type="text", **kwargs):
    clone = json.loads(json.dumps(table))
    clone["columns"].append(mocks.column(name, type, **kwargs))
    return clone


class DiffTests(ProjectTestCase):
    def test_positional_form(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json"))
        self.assertEqual("diff", payload["command"])
        self.assertTrue(payload["changed"])
        self.assertEqual(str(self.path("a.json")), payload["before"]["path"])
        self.assertEqual("snapshots.load", payload["before"]["origin"])
        self.assertEqual(1, payload["before"]["summary"]["tables"])
        self.assertEqual(1, payload["after"]["summary"]["tables"])
        self.assertEqual("sqlite", payload["after"]["summary"]["dialect"])
        self.assertEqual(3, len(payload["steps"]))

    def test_structural_summary_names_the_changes(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        structural = self.assert_ok(self.run_cli("diff", "a.json", "b.json"))["structural"]
        self.assertEqual(["orders"], structural["tables"]["added"])
        self.assertEqual(["users"], structural["tables"]["removed"])
        self.assertEqual([], structural["tables"]["changed"])
        self.assertFalse(structural["dialect"]["changed"])
        self.assertTrue(schema.has_changes(structural))

    def test_flags_form(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        payload = self.assert_ok(self.run_cli("diff", "--from", "a.json", "--to", "b.json"))
        self.assertEqual(3, payload["summary"]["steps"])  # add orders + its index, drop users
        self.assertEqual(["create-table", "create-index", "drop-table"],
                         [step["kind"] for step in payload["steps"]])

    def test_identical_documents_report_no_change(self):
        self.write("a.json", users())
        self.write("b.json", users())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json"))
        self.assertFalse(payload["changed"])
        self.assertEqual([], payload["steps"])
        self.assertEqual("", payload["sql"])

    def test_column_level_change(self):
        self.write("a.json", users())
        changed = core_schema("sqlite", [add_column(mocks.users_table(), "phone")])
        self.write("b.json", changed)
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json"))
        self.assertTrue(payload["changed"])
        changed = payload["structural"]["tables"]["changed"]
        self.assertEqual(["users"], [entry["table"] for entry in changed])
        self.assertEqual(["phone"], changed[0]["columns"]["added"])
        self.assertEqual('alter table "users" add column "phone" text', payload["steps"][0]["sql"])

    def test_snapshot_envelopes_are_accepted_as_inputs(self):
        self.generate("core")
        self.write("copy.json", self.read_json("migrations/meta/0000_snapshot.json"))
        payload = self.assert_ok(self.run_cli("diff", "migrations/meta/0000_snapshot.json", "copy.json"))
        self.assertFalse(payload["changed"])
        self.assertEqual("snapshots.load", payload["before"]["origin"])

    def test_plain_schema_files_use_the_json_reader(self):
        modules = dict(self.modules)
        modules.pop("snapshots")
        self.write("a.json", users())
        self.write("b.json", orders())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json", modules=modules))
        self.assertEqual("json", payload["before"]["origin"])

    def test_missing_diff_module_still_reports_the_name_level_diff(self):
        modules = dict(self.modules)
        modules.pop("diff")
        self.write("a.json", users())
        self.write("b.json", orders())
        result = self.run_cli("diff", "a.json", "b.json", modules=modules)
        self.assertEqual(1, result.code)
        self.assertIn("cannot diff schema changes", result.payload["error"])
        self.assertIn("scope 13", result.payload["hint"])

    def test_output_file(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json", "-o", "diff.sql"))
        self.assertEqual(str(self.path("diff.sql")), payload["output"])
        self.assertIn("--> statement-breakpoint", self.read("diff.sql"))

    def test_bad_documents(self):
        self.write("a.json", users())
        self.write("broken.json", "[]")
        result = self.run_cli("diff", "a.json", "broken.json")
        self.assertEqual(3, result.code)
        self.assertIn("broken.json", result.payload["error"])

    def test_missing_file(self):
        self.write("a.json", users())
        result = self.run_cli("diff", "a.json", "ghost.json")
        self.assertEqual(3, result.code)
        self.assertIn("ghost.json", result.payload["error"])


class DiffUsageTests(ProjectTestCase):
    def test_two_documents_are_required(self):
        self.write("a.json", users())
        for argv in (["diff"], ["diff", "a.json"]):
            with self.subTest(argv=argv):
                result = self.run_cli(*argv)
                self.assertEqual(2, result.code)
                self.assertIn("diff needs two documents", result.payload["error"])
                self.assertIn("before.json after.json", result.payload["hint"])

    def test_fail_on_change(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        result = self.run_cli("diff", "a.json", "b.json", "--fail-on-change")
        self.assertEqual(3, result.code)
        self.assertIn("documents differ: b.json", result.payload["error"])
        self.assertIn("+ table orders", result.payload["error"])
        self.assertIn("--fail-on-change", result.payload["hint"])

    def test_fail_on_change_passes_when_equal(self):
        self.write("a.json", users())
        self.write("b.json", users())
        self.assertEqual(0, self.run_cli("diff", "a.json", "b.json", "--fail-on-change").code)


class DiffTextTests(ProjectTestCase):
    def test_default_renderer(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        result = self.run_text("diff", "a.json", "b.json")
        text = result.stdout
        self.assertIn("diff a.json -> b.json", text)
        self.assertIn("changes:", text)
        self.assertIn("+ table orders", text)
        self.assertIn("- table users", text)
        self.assertIn("plan: 3 step(s), 3 statement(s), 1 destructive", text)
        self.assertIn("#2 drop-table [DESTRUCTIVE]", text)
        self.assertIn("note: removes the table and every row in it", text)
        self.assertIn("drop table", text)

    def test_summary_only_skips_the_sql(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        text = self.run_text("diff", "a.json", "b.json", "--summary-only").stdout
        self.assertIn("changes:", text)
        self.assertNotIn("drop table", text)

    def test_sql_only(self):
        self.write("a.json", users())
        self.write("b.json", orders())
        lines = self.run_text("diff", "a.json", "b.json", "--sql-only").stdout.splitlines()
        self.assertEqual('create table "orders" (', lines[0])
        self.assertIn('drop table "users";', lines)
        self.assertNotIn("changes:", "\n".join(lines))

    def test_equal_documents(self):
        self.write("a.json", users())
        self.write("b.json", users())
        self.assertIn("changes: none at name level", self.run_text("diff", "a.json", "b.json").stdout)


class DiffRenameTests(ProjectTestCase):
    def test_declared_rename_produces_an_alter_statement(self):
        self.write("a.json", core_schema("sqlite", [
            mocks.make_table("clients", columns=[mocks.column("id", "text", False)], primary_key=["id"])]))
        self.write("b.json", users())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json", "--rename", "clients:users"))
        self.assertEqual([{"sql": 'alter table "clients" rename to "users"', "destructive": True}],
                         [{"sql": step["sql"], "destructive": step["destructive"]} for step in payload["steps"]])
        self.assertTrue(payload["changed"])

    def test_rename_without_the_pairs_drops_and_creates(self):
        self.write("a.json", core_schema("sqlite", [
            mocks.make_table("clients", columns=[mocks.column("id", "text", False)], primary_key=["id"])]))
        self.write("b.json", users())
        payload = self.assert_ok(self.run_cli("diff", "a.json", "b.json"))
        self.assertEqual({"create-table", "create-index", "drop-table"},
                         {step["kind"] for step in payload["steps"]})


if __name__ == "__main__":
    unittest.main()
